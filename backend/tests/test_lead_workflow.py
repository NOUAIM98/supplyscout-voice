import logging
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend.app.agent.graph import LeadAgent
from backend.app.agent.nodes import AgentDependencies
from backend.app.api import routes
from backend.app.db.models import CallAttempt, Lead, QualificationResult, SuppressionEntry, Viewing
from backend.app.db.repositories import AlreadyRecorded, QualificationRepository, ViewingRepository
from backend.app.providers.calls.base import QualificationOutcome
from backend.app.providers.calls.fake import FakeCallProvider
from backend.tests.helpers import (
    COLD, FAILED, HOT, NO_ANSWER, NO_DISCLOSURE, OPT_OUT, WARM, WRONG, create_demo_lead,
    make_lead, start,
)


def count(session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


def run(session, lead, provider=None):
    agent = LeadAgent(AgentDependencies(session, provider or FakeCallProvider()))
    return agent.run_with_transitions(agent.initial_state(lead.id))


@pytest.mark.parametrize("phone,transitions", [
    (HOT, ["call_queued", "call_in_progress", "qualified", "qualified",
           "viewing_requested", "completed"]),
    (WARM, ["call_queued", "call_in_progress", "qualified", "qualified", "completed"]),
    (COLD, ["call_queued", "call_in_progress", "qualified", "qualified", "completed"]),
    (NO_ANSWER, ["call_queued", "call_in_progress", "unreached", "unreached"]),
    (OPT_OUT, ["call_queued", "call_in_progress", "qualified", "opted_out"]),
    (WRONG, ["call_queued", "call_in_progress", "qualified", "qualified", "completed"]),
    (NO_DISCLOSURE, ["call_queued", "call_in_progress", "qualified", "qualified"]),
    (FAILED, ["call_queued", "call_failed"]),
], ids=["hot", "warm", "cold", "no_answer", "opt_out", "wrong_number", "no_disclosure", "failed"])
def test_scenario_transitions(db_session, phone, transitions):
    lead = make_lead(db_session, phone=phone)
    state, observed = run(db_session, lead)
    assert observed == transitions
    assert db_session.get(Lead, lead.id).status == transitions[-1]
    assert (ViewingRepository(db_session).for_lead(lead.id) is not None) == (phone == HOT)


def test_blocked_transition_stops_before_dispatch(db_session):
    lead = make_lead(db_session, consent_given=False)
    state, observed = run(db_session, lead)
    assert observed == ["blocked"]
    assert state["blocked_reason"] == "consent_missing"
    assert count(db_session, CallAttempt) == 0


def test_terminal_statuses_do_not_reenter(db_session):
    for status in ["blocked", "opted_out", "qualified", "unreached", "call_failed",
                   "call_in_progress", "viewing_requested", "completed"]:
        lead = make_lead(db_session, status=status)
        agent = LeadAgent(AgentDependencies(db_session, FakeCallProvider()))
        _, observed = agent.run_with_transitions({**agent.initial_state(lead.id), "workflow_status": status})
        assert observed == [], status
    assert count(db_session, CallAttempt) == 0


def test_start_twice_is_noop(client, session_factory):
    lead_id = create_demo_lead(client, HOT)
    first = start(client, lead_id)
    second = start(client, lead_id)
    assert first == second
    assert first["workflow_status"] == "completed"
    with session_factory() as session:
        attempts = list(session.scalars(select(CallAttempt)))
        assert len(attempts) == 1
        assert attempts[0].logical_idempotency_key == f"leadvoice:qualification:{lead_id}"
        assert attempts[0].attempt_number == 1
        assert attempts[0].provider_call_id.startswith("fake-")
        assert count(session, QualificationResult) == 1
        assert count(session, Viewing) == 1


def test_dispatch_executes_exactly_once(db_session):
    calls = []

    class Spy(FakeCallProvider):
        def start_qualification_call(self, lead, *, knowledge_context=""):
            calls.append(lead.id)
            return super().start_qualification_call(lead, knowledge_context=knowledge_context)

    lead = make_lead(db_session)
    run(db_session, lead, Spy())
    # Re-entering at call_queued (e.g. a crash after queueing) must not dispatch again.
    agent = LeadAgent(AgentDependencies(db_session, Spy()))
    agent.run({**agent.initial_state(lead.id), "workflow_status": "call_queued"})
    assert calls == [lead.id]
    assert count(db_session, CallAttempt) == 1


@pytest.mark.parametrize("garbage", [
    None, {"reached": "yes"}, QualificationOutcome(call_status="completed", reached="maybe"),
    QualificationOutcome(call_status="completed", timeline="soon"),
])
def test_garbage_provider_result_fails_without_guessed_values(db_session, garbage):
    class Garbage:
        mode = "fake"

        def start_qualification_call(self, lead, *, knowledge_context=""):
            return garbage

    lead = make_lead(db_session)
    state, observed = run(db_session, lead, Garbage())
    assert observed == ["call_queued", "call_failed"]
    assert count(db_session, QualificationResult) == 0
    attempt = db_session.scalar(select(CallAttempt))
    assert attempt.status == "failed"


def test_provider_exception_persisted_without_retry(db_session, caplog):
    calls = []

    class Exploding:
        mode = "fake"

        def start_qualification_call(self, lead, *, knowledge_context=""):
            calls.append(1)
            raise RuntimeError(f"timeout calling {lead.phone_e164} for {lead.full_name}")

    lead = make_lead(db_session)
    with caplog.at_level(logging.ERROR):
        _, observed = run(db_session, lead, Exploding())
    assert observed == ["call_queued", "call_failed"]
    assert calls == [1]
    assert db_session.scalar(select(CallAttempt)).status == "failed"
    assert "RuntimeError" in caplog.text
    assert HOT not in caplog.text and "Fictional Buyer" not in caplog.text
    # A later trigger does not retry in Phase 1.
    agent = LeadAgent(AgentDependencies(db_session, Exploding()))
    agent.run({**agent.initial_state(lead.id), "workflow_status": db_session.get(Lead, lead.id).status})
    assert calls == [1] and count(db_session, CallAttempt) == 1


def test_unknown_provider_status_stays_pending(db_session):
    class Pending:
        mode = "fake"

        def start_qualification_call(self, lead, *, knowledge_context=""):
            return QualificationOutcome(call_status="ringing", provider_call_id="p-1")

    lead = make_lead(db_session)
    _, observed = run(db_session, lead, Pending())
    assert observed == ["call_queued", "call_in_progress"]
    attempt = db_session.scalar(select(CallAttempt))
    assert attempt.status == "in_progress" and attempt.provider_call_id == "p-1"
    assert count(db_session, QualificationResult) == 0


def test_live_provider_blocked_when_live_disabled_creates_no_calls(db_session):
    calls = []

    class Live:
        mode = "live-test"

        def start_qualification_call(self, lead, *, knowledge_context=""):
            calls.append(1)

    lead = make_lead(db_session)
    state, observed = run(db_session, lead, Live())
    # conftest disables portfolio mode; settings still select the fake provider.
    assert observed == ["blocked"]
    assert state["blocked_reason"] == "live_provider_not_selected"
    assert calls == [] and count(db_session, CallAttempt) == 0


def test_live_provider_blocked_when_live_flag_off_creates_no_calls(db_session, monkeypatch):
    monkeypatch.setattr(routes.settings, "call_provider_mode", "live-test")
    monkeypatch.setattr(routes.settings, "live_calls_enabled", False)
    calls = []

    class Live:
        mode = "live-test"

        def start_qualification_call(self, lead, *, knowledge_context=""):
            calls.append(1)

    lead = make_lead(db_session)
    state, observed = run(db_session, lead, Live())
    assert observed == ["blocked"] and state["blocked_reason"] == "live_calls_disabled"
    assert calls == [] and count(db_session, CallAttempt) == 0


def test_opt_out_creates_one_suppression_and_blocks_next_lead(client, session_factory):
    # Manual (non-demo) leads in one agency: suppression is per agency.
    with session_factory() as session:
        first, second = make_lead(session, phone=OPT_OUT).id, make_lead(session, phone=OPT_OUT).id
        session.commit()
    assert start(client, first)["workflow_status"] == "opted_out"
    assert client.get(f"/api/v1/leads/{first}/viewing").status_code == 404
    state = start(client, second)
    assert state["workflow_status"] == "blocked" and state["blocked_reason"] == "suppressed"
    with session_factory() as session:
        entries = list(session.scalars(select(SuppressionEntry)))
        assert len(entries) == 1 and entries[0].reason == "opt_out_on_call"
        assert session.get(Lead, first).opted_out_at is not None
        assert count(session, CallAttempt) == 1


def test_ai_disclosure_missing_flags_and_creates_no_viewing(client, session_factory):
    lead_id = create_demo_lead(client, NO_DISCLOSURE)
    state = start(client, lead_id)
    assert state["workflow_status"] == "qualified"
    assert state["compliance_flags"] == ["ai_disclosure_missing"]
    assert state["score_band"] == "hot"
    assert client.get(f"/api/v1/leads/{lead_id}/viewing").status_code == 404
    events = [e["event_type"] for e in client.get(f"/api/v1/leads/{lead_id}/activity").json()]
    assert "compliance_flag_ai_disclosure_missing" in events
    assert "viewing_requested" not in events


def test_result_and_viewing_cannot_be_overwritten(client, session_factory):
    lead_id = create_demo_lead(client, HOT)
    start(client, lead_id)
    with session_factory() as session:
        with pytest.raises(AlreadyRecorded):
            QualificationRepository(session).add(QualificationResult(
                id=str(uuid4()), lead_id=lead_id, reached="no", budget_confirmed="no",
                areas=[], property_type="unknown", timeline="unknown", financing="unknown",
                purpose="unknown", is_decision_maker="no", viewing_requested="no",
                score_reasons=[],
            ))
        with pytest.raises(AlreadyRecorded):
            ViewingRepository(session).add(Viewing(id=str(uuid4()), lead_id=lead_id, status="cancelled"))
    original = client.get(f"/api/v1/leads/{lead_id}/qualification").json()
    start(client, lead_id)
    assert client.get(f"/api/v1/leads/{lead_id}/qualification").json() == original
    assert client.get(f"/api/v1/leads/{lead_id}/viewing").json()["status"] == "requested"
