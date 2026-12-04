"""G6: POST /leads/{id}/sync-call reconciles a call whose report never arrived."""
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from backend.app.api import routes
from backend.app.config import settings
from backend.app.db.base import utc_now
from backend.app.db.models import CallAttempt, Lead, QualificationResult, WebhookReceipt
from backend.app.providers.calls.vapi import VapiCallProvider
from backend.tests.helpers import create_demo_lead, start
from backend.tests.vapi_helpers import (
    API_KEY, enable_vapi, pending_lead, post_webhook, report, report_dict,
)

CALL_ID = "call_fixture_301"


@pytest.fixture(autouse=True)
def vapi_mode(monkeypatch):
    enable_vapi(monkeypatch)


def ended_call(status: str = "ended") -> dict:
    message = report_dict("end_of_call_hot", CALL_ID)["message"]
    return {
        **message["call"], "status": status, "endedReason": message["endedReason"],
        "startedAt": message["startedAt"], "endedAt": message["endedAt"],
        "cost": message["cost"], "artifact": message["artifact"],
    }


def vapi_get(monkeypatch, body=None, status_code=200, requests=None, error=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        if error is not None:
            raise error("simulated", request=request)
        return httpx.Response(status_code, json=ended_call() if body is None else body)

    monkeypatch.setattr(routes, "provider", VapiCallProvider(
        api_key=API_KEY, assistant_id="assistant-test", phone_number_id="pn_test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    ))


def stuck_lead(session_factory, minutes: int = 16) -> str:
    lead_id = pending_lead(session_factory, call_id=CALL_ID)
    with session_factory() as session:
        session.scalar(select(CallAttempt)).created_at = utc_now() - timedelta(minutes=minutes)
        session.commit()
    return lead_id


def sync(client, lead_id):
    return client.post(f"/api/v1/leads/{lead_id}/sync-call")


def count(session_factory, model) -> int:
    with session_factory() as session:
        return session.scalar(select(func.count()).select_from(model))


def test_sync_call_completes_stuck_lead_once(client, session_factory, monkeypatch, no_network):
    requests = []
    vapi_get(monkeypatch, requests=requests)
    lead_id = stuck_lead(session_factory)
    response = sync(client, lead_id)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "processed"
    assert response.json()["workflow"]["workflow_status"] == "completed"
    assert [str(r.url) for r in requests] == [f"https://api.vapi.ai/call/{CALL_ID}"]
    assert requests[0].headers["authorization"] == f"Bearer {API_KEY}"
    assert client.get(f"/api/v1/leads/{lead_id}/call-artifact").json()["transcript"]
    # The late webhook for the same call is now a duplicate no-op.
    assert post_webhook(client, report("end_of_call_hot", call_id=CALL_ID)).json() == {
        "status": "duplicate"}
    assert count(session_factory, QualificationResult) == 1
    assert count(session_factory, WebhookReceipt) == 1
    with session_factory() as session:
        # Sync hashes the fetched call, not the webhook body: its receipt is marked so the
        # late webhook is a duplicate rather than a payload conflict.
        assert session.scalar(select(WebhookReceipt)).status == "sync_processed"
    from backend.app.db.models import AuditEvent
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.event_type == "webhook_payload_conflict")) == 0
    # A second sync finds nothing left to do.
    assert sync(client, lead_id).json()["detail"]["reason"] == "no_call_in_progress"


def test_sync_call_after_webhook_is_conflict(client, session_factory, monkeypatch):
    requests = []
    vapi_get(monkeypatch, requests=requests)
    lead_id = stuck_lead(session_factory)
    post_webhook(client, report("end_of_call_hot", call_id=CALL_ID))
    response = sync(client, lead_id)
    assert response.status_code == 409 and response.json()["detail"]["reason"] == "no_call_in_progress"
    assert requests == []


def test_sync_call_too_early(client, session_factory, monkeypatch):
    requests = []
    vapi_get(monkeypatch, requests=requests)
    lead_id = stuck_lead(session_factory, minutes=14)
    response = sync(client, lead_id)
    assert response.status_code == 409 and response.json()["detail"]["reason"] == "too_early"
    assert requests == []


def test_sync_call_fake_mode_is_conflict(client, session_factory, monkeypatch):
    lead_id = stuck_lead(session_factory)
    monkeypatch.setattr(settings, "call_provider_mode", "fake")
    response = sync(client, lead_id)
    assert response.status_code == 409 and response.json()["detail"]["reason"] == "fake_mode"


def test_sync_call_demo_lead_is_conflict(client, monkeypatch):
    vapi_get(monkeypatch)
    monkeypatch.setattr(settings, "call_provider_mode", "fake")
    lead_id = create_demo_lead(client)
    start(client, lead_id)
    monkeypatch.setattr(settings, "call_provider_mode", "vapi")
    assert sync(client, lead_id).json()["detail"]["reason"] == "fake_mode"


def test_sync_call_dispatch_unknown_without_call_id(client, session_factory, monkeypatch):
    requests = []
    vapi_get(monkeypatch, requests=requests)
    lead_id = stuck_lead(session_factory)
    with session_factory() as session:
        attempt = session.scalar(select(CallAttempt))
        attempt.status, attempt.provider_call_id = "dispatch_unknown", None
        session.commit()
    response = sync(client, lead_id)
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "dispatch_unknown_without_call_id"
    assert requests == []


def test_sync_call_not_ended_changes_nothing(client, session_factory, monkeypatch):
    vapi_get(monkeypatch, body=ended_call(status="in-progress"))
    lead_id = stuck_lead(session_factory)
    response = sync(client, lead_id)
    assert response.status_code == 409 and response.json()["detail"]["reason"] == "call_not_ended"
    assert count(session_factory, WebhookReceipt) == 0
    with session_factory() as session:
        assert session.get(Lead, lead_id).status == "call_in_progress"


@pytest.mark.parametrize("kwargs", [
    {"status_code": 404, "body": {"message": "not found"}},
    {"status_code": 500, "body": {}},
    {"body": {"id": "someone-else", "status": "ended"}},
    {"error": httpx.ReadTimeout},
])
def test_sync_call_vapi_failure_is_502(client, session_factory, monkeypatch, kwargs):
    vapi_get(monkeypatch, **kwargs)
    lead_id = stuck_lead(session_factory)
    response = sync(client, lead_id)
    assert response.status_code == 502
    assert count(session_factory, WebhookReceipt) == 0
    with session_factory() as session:
        assert session.get(Lead, lead_id).status == "call_in_progress"


def test_sync_call_is_agency_scoped(client, session_factory, monkeypatch):
    vapi_get(monkeypatch)
    lead_id = stuck_lead(session_factory)
    assert client.post(f"/api/v1/leads/{lead_id}/sync-call?agency_id=other").status_code == 404
