import pytest

from backend.app.api import routes
from backend.tests.helpers import DEMO_LEAD, HOT, OPT_OUT, create_demo_lead, start


class ForbiddenProvider:
    mode = "live-test"

    def start_qualification_call(self, *args, **kwargs):
        raise AssertionError("Demo leads must never reach a non-fake provider")


def test_demo_completes_while_live_calls_disabled(client, monkeypatch):
    monkeypatch.setattr(routes, "provider", ForbiddenProvider())
    monkeypatch.setattr(routes.settings, "live_calls_enabled", False)
    monkeypatch.setattr(routes.settings, "portfolio_demo_only", True)
    lead_id = create_demo_lead(client, HOT)
    state = start(client, lead_id)
    assert state["workflow_status"] == "completed"
    assert state["score_band"] == "hot"
    assert client.get(f"/api/v1/leads/{lead_id}/viewing").status_code == 200


def test_portfolio_mode_rejects_non_demo_api(client, session_factory, monkeypatch):
    from backend.tests.helpers import make_lead
    with session_factory() as session:
        lead_id = make_lead(session).id
        session.commit()
    monkeypatch.setattr(routes.settings, "portfolio_demo_only", True)
    from backend.tests.test_lead_api import MANUAL_LEAD
    assert client.post("/api/v1/leads", json=MANUAL_LEAD).status_code == 403
    assert client.get(f"/api/v1/leads/{lead_id}").status_code == 403
    assert client.post(f"/api/v1/leads/{lead_id}/start-qualification").status_code == 403


def test_demo_creation_is_rate_limited(client, monkeypatch):
    monkeypatch.setattr(routes.settings, "demo_create_rate_limit", 2)
    for _ in range(2):
        assert client.post("/api/v1/demo/leads", json=DEMO_LEAD).status_code == 201
    response = client.post("/api/v1/demo/leads", json=DEMO_LEAD)
    assert response.status_code == 429


@pytest.mark.parametrize("phone", [
    "+12025550111", "+1202555010", "+33612345678", "+12025550201", "12025550101",
])
def test_demo_rejects_non_fictional_numbers(client, phone):
    assert client.post("/api/v1/demo/leads", json={**DEMO_LEAD, "phone_e164": phone}).status_code == 422


def test_demo_creates_fresh_agency_per_lead_and_records_consent(client, session_factory):
    from backend.app.db.models import Agency
    first = client.get(f"/api/v1/leads/{create_demo_lead(client)}").json()
    second = client.get(f"/api/v1/leads/{create_demo_lead(client)}").json()
    assert first["agency_id"] != second["agency_id"]
    with session_factory() as session:
        agency = session.get(Agency, first["agency_id"])
        assert (agency.name, agency.default_language, agency.country_code) == ("Demo Agency", "en", "US")
    assert first["source"] == "demo" and first["country_code"] == "US"
    assert first["consent_text_version"] == routes.DEMO_CONSENT_VERSION
    assert first["consent_captured_at"] is not None


def test_demo_lead_without_consent_is_blocked(client):
    lead_id = create_demo_lead(client, consent_given=False)
    assert client.get(f"/api/v1/leads/{lead_id}").json()["consent_captured_at"] is None
    state = start(client, lead_id)
    assert state["workflow_status"] == "blocked" and state["blocked_reason"] == "consent_missing"
    assert client.get(f"/api/v1/leads/{lead_id}/call-attempts").json() == []


def test_demo_opt_out_scenario_is_repeatable(client):
    for _ in range(2):
        assert start(client, create_demo_lead(client, OPT_OUT))["workflow_status"] == "opted_out"
