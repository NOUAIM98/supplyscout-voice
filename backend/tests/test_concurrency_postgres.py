"""Real concurrency on local Postgres (row locks and unique keys are no-ops on SQLite).

Both tests run only with TEST_DATABASE_URL (backend/.env) pointing at a local *_test DB.
"""
import json
import threading
import time

from sqlalchemy import func, select

from backend.app.api import routes, webhooks
from backend.app.db.models import (
    AuditEvent, CallAttempt, Lead, QualificationResult, WebhookReceipt,
)
from backend.app.providers.calls.base import QualificationOutcome
from backend.tests.helpers import HOT, make_lead
from backend.tests.postgres import pg_session_factory, requires_postgres  # noqa: F401
from backend.tests.vapi_helpers import enable_vapi, pending_lead, report


def _count(factory, model) -> int:
    with factory() as session:
        return session.scalar(select(func.count()).select_from(model))


def _assert_audit_contiguous(factory, lead_id: str) -> None:
    """Spec AC-5: per lead, audit sequences are 1..n with no gaps or duplicates."""
    with factory() as session:
        sequences = list(session.scalars(
            select(AuditEvent.sequence).where(AuditEvent.lead_id == lead_id)
            .order_by(AuditEvent.sequence)))
    assert sequences == list(range(1, len(sequences) + 1)), sequences
    assert len(sequences) > 1


def _deliver(factory, raw: bytes, results: list, barrier: threading.Barrier | None = None,
             ready: threading.Event | None = None) -> None:
    if ready is not None:
        ready.wait(5)
    if barrier is not None:
        barrier.wait(5)
    with factory() as session:
        try:
            outcome = webhooks._process(session, raw)
            session.commit()
            results.append(outcome["status"])
        except Exception as exc:  # surface thread failures in the assertion below
            session.rollback()
            results.append(f"error:{type(exc).__name__}")


@requires_postgres
def test_concurrent_identical_reports_apply_once(pg_session_factory, monkeypatch):
    enable_vapi(monkeypatch)
    lead_id = pending_lead(pg_session_factory, call_id="call_fixture_101")
    raw = report("end_of_call_hot", call_id="call_fixture_101")
    results: list[str] = []
    barrier = threading.Barrier(2)
    threads = [
        threading.Thread(target=_deliver, args=(pg_session_factory, raw, results, barrier))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(results) == ["duplicate", "processed"]
    assert _count(pg_session_factory, WebhookReceipt) == 1
    assert _count(pg_session_factory, QualificationResult) == 1
    with pg_session_factory() as session:
        assert session.get(Lead, lead_id).status == "completed"
    _assert_audit_contiguous(pg_session_factory, lead_id)


@requires_postgres
def test_concurrent_conflicting_reports_apply_one_and_audit_the_other(pg_session_factory, monkeypatch):
    enable_vapi(monkeypatch)
    lead_id = pending_lead(pg_session_factory, call_id="call_fixture_103")
    bodies = [report("end_of_call_hot", call_id="call_fixture_103"),
              report("end_of_call_opt_out", call_id="call_fixture_103")]
    results: list[str] = []
    barrier = threading.Barrier(2)
    threads = [threading.Thread(target=_deliver, args=(pg_session_factory, raw, results, barrier))
               for raw in bodies]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(results) == ["conflict", "processed"], results
    assert _count(pg_session_factory, WebhookReceipt) == 1
    assert _count(pg_session_factory, QualificationResult) == 1
    with pg_session_factory() as session:
        conflicts = session.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.event_type == "webhook_payload_conflict"))
    assert conflicts == 1
    _assert_audit_contiguous(pg_session_factory, lead_id)


@requires_postgres
def test_concurrent_dispatch_and_webhook_apply_once(pg_session_factory, monkeypatch):
    """The report arrives while start-qualification is still inside its transaction."""
    enable_vapi(monkeypatch)
    created = threading.Event()

    class SlowVapi:
        mode = "vapi"

        def start_qualification_call(self, lead, *, knowledge_context=""):
            created.set()  # Vapi has the call; our transaction is still open
            time.sleep(1.0)
            return QualificationOutcome(call_status="queued", provider_call_id="call_fixture_102")

    monkeypatch.setattr(routes, "provider", SlowVapi())
    with pg_session_factory() as session:
        lead_id = make_lead(session, phone=HOT).id
        session.commit()

    dispatch_result: list = []

    def dispatch() -> None:
        with pg_session_factory() as session:
            state = routes.start_qualification(lead_id=lead_id, agency_id=None, session=session)
            session.commit()
            dispatch_result.append(state["workflow_status"])

    results: list[str] = []
    raw = report("end_of_call_hot", call_id="call_fixture_102")
    threads = [
        threading.Thread(target=dispatch),
        threading.Thread(target=_deliver, args=(pg_session_factory, raw, results, None, created)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert dispatch_result == ["call_in_progress"]
    assert results == ["processed"], results
    with pg_session_factory() as session:
        assert session.get(Lead, lead_id).status == "completed"
        attempts = list(session.scalars(select(CallAttempt)))
        assert len(attempts) == 1 and attempts[0].status == "completed"
    assert _count(pg_session_factory, QualificationResult) == 1
    assert _count(pg_session_factory, WebhookReceipt) == 1
    _assert_audit_contiguous(pg_session_factory, lead_id)
