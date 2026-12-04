from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.app.db.models import (
    Agency, AuditEvent, CallAttempt, Lead, QualificationResult, SuppressionEntry, Viewing,
)
from backend.tests.helpers import COLD, HOT, create_demo_lead, make_lead, start


def test_lead_and_agency_persist(client, session_factory):
    lead_id = create_demo_lead(client)
    with session_factory() as session:
        lead = session.get(Lead, lead_id)
        assert lead is not None and session.get(Agency, lead.agency_id) is not None
        assert lead.phone_e164 == HOT and lead.status == "lead_received"


def test_result_survives_new_session_and_keeps_unknowns(client, session_factory):
    lead_id = create_demo_lead(client, COLD)
    start(client, lead_id)
    with session_factory() as session:
        result = session.scalar(select(QualificationResult).where(QualificationResult.lead_id == lead_id))
        assert result.financing == "unknown"
        assert result.budget_confirmed == "unknown"
        assert result.is_decision_maker == "unknown"
        assert result.budget_min is None and result.budget_max is None
        assert result.areas == [] and result.bedrooms_min is None


def test_score_is_persisted_with_version(client, session_factory):
    lead_id = create_demo_lead(client, HOT)
    start(client, lead_id)
    with session_factory() as session:
        result = session.scalar(select(QualificationResult))
        assert (result.score, result.score_band, result.scoring_version) == (100, "hot", "v1")
        assert len(result.score_reasons) == 6
    assert client.get(f"/api/v1/leads/{lead_id}/qualification").json()["score"] == 100


def test_audit_events_and_call_attempts_persisted(client, session_factory):
    lead_id = create_demo_lead(client, HOT)
    start(client, lead_id)
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 10
        attempt = session.scalar(select(CallAttempt))
        assert attempt.lead_id == lead_id and attempt.status == "completed"


def test_duplicate_logical_call_attempt_prevented_by_db(db_session):
    lead = make_lead(db_session)
    for _ in range(2):
        db_session.add(CallAttempt(
            id=str(uuid4()), lead_id=lead.id, call_type="qualification",
            logical_idempotency_key=f"leadvoice:qualification:{lead.id}", attempt_number=1,
            status="queued",
        ))
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_call_type_check_constraint(db_session):
    lead = make_lead(db_session)
    db_session.add(CallAttempt(id="c1", lead_id=lead.id, call_type="reservation",
                               logical_idempotency_key="k", attempt_number=1, status="queued"))
    with pytest.raises(IntegrityError):
        db_session.flush()


def _result(lead_id: str) -> QualificationResult:
    return QualificationResult(
        id=str(uuid4()), lead_id=lead_id, reached="yes", budget_confirmed="unknown", areas=[],
        property_type="unknown", timeline="unknown", financing="unknown", purpose="unknown",
        is_decision_maker="unknown", viewing_requested="unknown", score_reasons=[],
    )


def test_duplicate_qualification_result_prevented_by_db(db_session):
    lead = make_lead(db_session)
    db_session.add_all([_result(lead.id), _result(lead.id)])
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_duplicate_suppression_prevented_by_db(db_session):
    lead = make_lead(db_session)
    db_session.add_all([
        SuppressionEntry(id=str(uuid4()), agency_id=lead.agency_id, phone_e164=HOT, reason="manual"),
        SuppressionEntry(id=str(uuid4()), agency_id=lead.agency_id, phone_e164=HOT, reason="manual"),
    ])
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_viewing_persists_with_check_constraint(client, session_factory):
    lead_id = create_demo_lead(client, HOT)
    start(client, lead_id)
    with session_factory() as session:
        assert session.scalar(select(Viewing)).status == "requested"
    with session_factory() as session:
        lead = make_lead(session)
        session.add(Viewing(id="v-bad", lead_id=lead.id, status="maybe"))
        with pytest.raises(IntegrityError):
            session.flush()


def test_lead_status_check_constraint(db_session):
    with pytest.raises(IntegrityError):
        make_lead(db_session, status="ranked")


def test_full_fake_workflow_persists_without_network(client, session_factory, no_network):
    lead_id = create_demo_lead(client, HOT)
    assert start(client, lead_id)["workflow_status"] == "completed"
    with session_factory() as session:
        assert session.get(Lead, lead_id).status == "completed"
        assert session.scalar(select(func.count()).select_from(QualificationResult)) == 1
        assert session.scalar(select(func.count()).select_from(Viewing)) == 1


def test_audit_sequence_is_monotonic_per_lead(db_session):
    from backend.app.db.repositories import AuditRepository
    audit = AuditRepository(db_session)
    a, b = make_lead(db_session), make_lead(db_session)
    for name in ["one", "two", "three"]:
        audit.record(a.id, name)
    audit.record(b.id, "other")
    assert [(e.sequence, e.event_type) for e in audit.list_for_lead(a.id)] == [
        (1, "one"), (2, "two"), (3, "three"),
    ]
    assert [e.sequence for e in audit.list_for_lead(b.id)] == [1]


def test_duplicate_audit_sequence_prevented_by_db(db_session):
    lead = make_lead(db_session)
    db_session.add_all([
        AuditEvent(id=str(uuid4()), lead_id=lead.id, sequence=1, event_type="a", safe_payload={}),
        AuditEvent(id=str(uuid4()), lead_id=lead.id, sequence=1, event_type="b", safe_payload={}),
    ])
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_duplicate_call_artifact_prevented_by_db(db_session):
    from backend.app.db.models import CallArtifact
    lead = make_lead(db_session)
    attempt = CallAttempt(id=str(uuid4()), lead_id=lead.id, call_type="qualification",
                          logical_idempotency_key=f"k-{lead.id}", attempt_number=1, status="completed")
    db_session.add(attempt)
    db_session.flush()
    db_session.add_all([
        CallArtifact(id=str(uuid4()), call_attempt_id=attempt.id, disclosure_version="v1"),
        CallArtifact(id=str(uuid4()), call_attempt_id=attempt.id, disclosure_version="v1"),
    ])
    with pytest.raises(IntegrityError):
        db_session.flush()
