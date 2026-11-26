import json

import pytest
from sqlalchemy import func, select

from backend.app.api import routes
from backend.app.config import Settings
from backend.app.db.models import CallAttempt
from backend.app.providers.calls.factory import create_call_provider
from backend.app.providers.calls.fake import FakeCallProvider
from backend.tests.helpers import (
    AGENCY_ID, COLD, FAILED, HOT, NO_ANSWER, NO_DISCLOSURE, OPT_OUT, WARM, WRONG,
    add_agency, create_demo_lead, start,
)

MANUAL_LEAD = {
    "agency_id": AGENCY_ID, "full_name": "Fictional Manual Buyer", "phone_e164": WARM,
    "email": "buyer@example.test", "country_code": "US", "preferred_language": "fr",
    "source": "web_form", "consent_given": True, "consent_text_version": "web-v3",
    "consent_captured_at": "2026-11-01T10:00:00Z", "consent_source": "listing_form",
}


def test_health_returns_only_safe_status(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_settings_default_to_fake_without_api_key(monkeypatch):
    for name in ["VAPI_API_KEY", "CALLE_API_KEY", "CALL_PROVIDER_MODE"]:
        monkeypatch.delenv(name, raising=False)
    configured = Settings(_env_file=None)
    assert configured.call_provider_mode == "fake"
    assert not hasattr(configured, "calle_api_key")


def test_factory_returns_fake_provider():
    assert isinstance(create_call_provider(Settings(_env_file=None)), FakeCallProvider)


def test_runtime_endpoint_is_safe(client):
    assert client.get("/api/v1/runtime").json() == {
        "call_provider_mode": "fake", "live_calls_enabled": False,
    }


def test_manual_lead_create_requires_existing_agency(client, session_factory):
    assert client.post("/api/v1/leads", json=MANUAL_LEAD).status_code == 404
    with session_factory() as session:
        add_agency(session)
        session.commit()
    response = client.post("/api/v1/leads", json=MANUAL_LEAD)
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "lead_received" and body["agency_id"] == AGENCY_ID
    assert body["phone_masked"] == "+12******102"
    assert WARM not in response.text and "buyer@example.test" not in response.text


def test_manual_lead_rejected_in_portfolio_mode(client, monkeypatch):
    monkeypatch.setattr(routes.settings, "portfolio_demo_only", True)
    assert client.post("/api/v1/leads", json=MANUAL_LEAD).status_code == 403


@pytest.mark.parametrize("override", [
    {"preferred_language": "de"}, {"source": "cold_list"}, {"phone_e164": "0612345678"},
    {"country_code": "usa"}, {"currency": "usd"},
    {"listing_price_min": "500", "listing_price_max": "100"},
])
def test_schema_enforces_enumerations(client, override):
    assert client.post("/api/v1/leads", json={**MANUAL_LEAD, **override}).status_code == 422


def test_lead_read_masks_phone(client):
    lead_id = create_demo_lead(client, HOT)
    response = client.get(f"/api/v1/leads/{lead_id}")
    assert response.json()["phone_masked"] == "+12******101"
    assert HOT not in response.text


def test_agency_scope_mismatch_returns_404(client):
    lead_id = create_demo_lead(client, HOT)
    agency_id = client.get(f"/api/v1/leads/{lead_id}").json()["agency_id"]
    assert client.get(f"/api/v1/leads/{lead_id}", params={"agency_id": agency_id}).status_code == 200
    for path in ["", "/workflow", "/activity", "/call-attempts"]:
        assert client.get(f"/api/v1/leads/{lead_id}{path}", params={"agency_id": "other"}).status_code == 404
    assert client.post(f"/api/v1/leads/{lead_id}/start-qualification",
                       params={"agency_id": "other"}).status_code == 404
    assert client.get("/api/v1/leads/missing").status_code == 404


def test_workflow_waits_for_explicit_start(client):
    lead_id = create_demo_lead(client, HOT)
    for _ in range(2):
        assert client.get(f"/api/v1/leads/{lead_id}/workflow").json()["workflow_status"] == "lead_received"
    assert client.get(f"/api/v1/leads/{lead_id}/call-attempts").json() == []
    assert client.get(f"/api/v1/leads/{lead_id}/qualification").status_code == 404


def test_activity_has_no_sensitive_values(client):
    lead_id = create_demo_lead(client, HOT, full_name="Fictional Unique Name")
    start(client, lead_id)
    response = client.get(f"/api/v1/leads/{lead_id}/activity")
    events = response.json()
    assert all(set(event) == {"id", "event_type", "created_at"} for event in events)
    # Events written in one request can share a timestamp, so compare as a multiset.
    assert sorted(e["event_type"] for e in events) == sorted([
        "lead_received", "demo_lead_created", "call_queued", "knowledge_retrieved",
        "call_dispatched", "call_completed", "qualification_stored", "lead_scored",
        "viewing_requested", "workflow_completed",
    ])
    assert HOT not in response.text and "Fictional Unique Name" not in response.text


def test_audit_payloads_have_no_pii(client, session_factory):
    from backend.app.db.models import AuditEvent
    for phone in [HOT, OPT_OUT]:
        start(client, create_demo_lead(client, phone, full_name="Fictional Unique Name"))
    with session_factory() as session:
        payloads = json.dumps([e.safe_payload for e in session.scalars(select(AuditEvent))])
    assert "+1202" not in payloads and "Fictional Unique Name" not in payloads


def test_fake_provider_performs_no_network_request(client, no_network):
    lead_id = create_demo_lead(client, HOT)
    assert start(client, lead_id)["workflow_status"] == "completed"


@pytest.mark.parametrize("phone,status,band,score,viewing", [
    (HOT, "completed", "hot", 100, True),
    (WARM, "completed", "warm", 60, False),
    (COLD, "completed", "cold", 0, False),
    (NO_ANSWER, "unreached", "unreached", None, False),
    (OPT_OUT, "opted_out", "do_not_contact", None, False),
    (WRONG, "completed", "invalid", None, False),
    (NO_DISCLOSURE, "qualified", "hot", 100, False),
    (FAILED, "call_failed", None, None, False),
], ids=["hot", "warm", "cold", "no_answer", "opt_out", "wrong_number", "no_disclosure", "failed"])
def test_fake_scenarios_end_to_end(client, session_factory, phone, status, band, score, viewing):
    lead_id = create_demo_lead(client, phone)
    state = start(client, lead_id)
    assert state["workflow_status"] == status
    assert (state["score_band"], state["score"]) == (band, score)
    attempts = client.get(f"/api/v1/leads/{lead_id}/call-attempts").json()
    assert len(attempts) == 1 and attempts[0]["call_type"] == "qualification"
    qualification = client.get(f"/api/v1/leads/{lead_id}/qualification")
    if band is None:
        assert qualification.status_code == 404
        assert attempts[0]["status"] == "failed"
    else:
        body = qualification.json()
        assert body["score_band"] == band and body["scoring_version"] == "v1"
        assert body["score_reasons"]
    viewing_response = client.get(f"/api/v1/leads/{lead_id}/viewing")
    assert (viewing_response.status_code == 200) == viewing
    if viewing:
        assert viewing_response.json()["status"] == "requested"
        assert viewing_response.json()["preferred_slot_text"] == "Saturday morning"
        assert viewing_response.json()["source_ref"] == "DEMO-LISTING-001"
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(CallAttempt)) == 1
