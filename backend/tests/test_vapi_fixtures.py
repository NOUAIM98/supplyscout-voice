"""Spec AC-4: recorded fixtures per scenario; Vapi scores equal the Phase 1 fake scores."""
import pytest
from sqlalchemy import func, select

from backend.app.api import routes
from backend.app.db.models import AuditEvent, QualificationResult
from backend.app.providers.calls.fake import FakeCallProvider
from backend.tests.helpers import COLD, HOT, NO_ANSWER, OPT_OUT, WARM, WRONG, make_lead
from backend.tests.vapi_helpers import enable_vapi, pending_lead, post_webhook, report


def final(client, lead_id):
    lead = client.get(f"/api/v1/leads/{lead_id}").json()
    qualification = client.get(f"/api/v1/leads/{lead_id}/qualification")
    scored = qualification.json() if qualification.status_code == 200 else {}
    viewing = client.get(f"/api/v1/leads/{lead_id}/viewing").status_code == 200
    return lead["status"], scored.get("score"), scored.get("score_band"), viewing


def fake_final(client, session_factory, monkeypatch, phone):
    monkeypatch.setattr(routes, "provider", FakeCallProvider())
    with monkeypatch.context() as m:
        m.setattr(routes.settings, "call_provider_mode", "fake")
        with session_factory() as session:
            # Separate agency: an opt-out suppresses the number per agency.
            lead_id = make_lead(session, phone=phone, agency_id="agency-fake-run").id
            session.commit()
        assert client.post(f"/api/v1/leads/{lead_id}/start-qualification").status_code == 200
        return final(client, lead_id)


@pytest.mark.parametrize("fixture,phone", [
    ("end_of_call_warm", WARM),
    ("end_of_call_cold", COLD),
    ("end_of_call_no_answer", NO_ANSWER),
    ("end_of_call_opt_out", OPT_OUT),
    ("end_of_call_wrong_number", WRONG),
])
def test_vapi_fixture_scores_equal_fake_provider(client, session_factory, monkeypatch, fixture, phone):
    expected = fake_final(client, session_factory, monkeypatch, phone)
    enable_vapi(monkeypatch)
    lead_id = pending_lead(session_factory, phone=phone, call_id=f"call_fixture_{phone[-1]}")
    body = report(fixture, call_id=f"call_fixture_{phone[-1]}")
    assert post_webhook(client, body).json() == {"status": "processed"}
    assert final(client, lead_id) == expected


def test_vapi_hot_fixture_scores_equal_fake_provider(client, session_factory, monkeypatch):
    """The hot fixture's budget differs from the fake scenario; the scored band must not."""
    expected = fake_final(client, session_factory, monkeypatch, HOT)
    enable_vapi(monkeypatch)
    lead_id = pending_lead(session_factory, phone=HOT)
    assert post_webhook(client, report("end_of_call_hot")).json() == {"status": "processed"}
    assert final(client, lead_id) == expected


def test_null_result_fixture_needs_review(client, session_factory, monkeypatch):
    enable_vapi(monkeypatch)
    lead_id = pending_lead(session_factory)
    assert post_webhook(client, report("end_of_call_null_result")).json() == {"status": "processed"}
    assert final(client, lead_id) == ("needs_review", None, None, False)
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(QualificationResult)) == 0


def test_unknown_ended_reason_fixture_fails_with_safe_reason(client, session_factory, monkeypatch):
    enable_vapi(monkeypatch)
    lead_id = pending_lead(session_factory)
    body = report("end_of_call_unknown_ended_reason")
    assert post_webhook(client, body).json() == {"status": "processed"}
    assert final(client, lead_id)[0] == "call_failed"
    with session_factory() as session:
        event = session.scalar(select(AuditEvent).where(AuditEvent.event_type == "call_failed"))
        assert event.safe_payload == {"ended_reason": "pipeline-error-new-provider-reason"}


def test_unknown_enum_fixture_is_coerced_and_scored(client, session_factory, monkeypatch):
    enable_vapi(monkeypatch)
    lead_id = pending_lead(session_factory)
    assert post_webhook(client, report("end_of_call_unknown_enum")).json() == {"status": "processed"}
    status, score, band, _ = final(client, lead_id)
    assert status == "completed" and score is not None and score < 100
    assert client.get(f"/api/v1/leads/{lead_id}/qualification").json()["timeline"] == "unknown"
    with session_factory() as session:
        event = session.scalar(select(AuditEvent).where(
            AuditEvent.event_type == "structured_output_field_coerced"))
        assert event.safe_payload == {"fields": ["timeline"]}
