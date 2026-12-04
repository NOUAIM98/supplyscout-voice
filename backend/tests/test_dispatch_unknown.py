"""G5: a create-call request that may have reached Vapi never loses the real call."""
import logging
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from backend.app.agent.graph import LeadAgent
from backend.app.agent.nodes import AgentDependencies
from backend.app.api import routes
from backend.app.config import settings
from backend.app.db.base import utc_now
from backend.app.db.models import CallAttempt, Lead, QualificationResult, WebhookReceipt
from backend.app.providers.calls.vapi import VapiCallProvider
from backend.tests.helpers import HOT, make_lead, start
from backend.tests.vapi_helpers import API_KEY, enable_vapi, post_webhook, report


@pytest.fixture(autouse=True)
def vapi_mode(monkeypatch):
    enable_vapi(monkeypatch)


def raising(exc_type, calls=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        raise exc_type("simulated", request=request)

    return VapiCallProvider(
        api_key=API_KEY, assistant_id="assistant-test", phone_number_id="pn_test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def dispatch_unknown_lead(session_factory, phone=HOT, exc_type=httpx.ReadTimeout) -> str:
    with session_factory() as session:
        lead = make_lead(session, phone=phone)
        agent = LeadAgent(AgentDependencies(session, raising(exc_type)))
        _, observed = agent.run_with_transitions(agent.initial_state(lead.id))
        assert observed == ["call_queued", "call_in_progress"]
        session.commit()
        return lead.id


def attempt_of(session_factory, lead_id) -> CallAttempt:
    with session_factory() as session:
        return session.scalar(select(CallAttempt).where(CallAttempt.lead_id == lead_id))


@pytest.mark.parametrize("exc_type", [
    httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.RemoteProtocolError,
])
def test_dispatch_unknown_after_request_sent(session_factory, client, caplog, exc_type):
    with caplog.at_level(logging.DEBUG):
        lead_id = dispatch_unknown_lead(session_factory, exc_type=exc_type)
    attempt = attempt_of(session_factory, lead_id)
    assert attempt.status == "dispatch_unknown" and attempt.provider_call_id is None
    with session_factory() as session:
        assert session.get(Lead, lead_id).status == "call_in_progress"
    events = [e["event_type"] for e in client.get(f"/api/v1/leads/{lead_id}/activity").json()]
    assert events[-1] == "call_dispatch_unknown"
    assert HOT not in caplog.text and API_KEY not in caplog.text


@pytest.mark.parametrize("exc_type", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout])
def test_dispatch_not_sent_is_failed(session_factory, exc_type):
    with session_factory() as session:
        lead = make_lead(session)
        agent = LeadAgent(AgentDependencies(session, raising(exc_type)))
        _, observed = agent.run_with_transitions(agent.initial_state(lead.id))
        assert observed == ["call_queued", "call_failed"]
        assert session.scalar(select(CallAttempt)).status == "failed"


def test_dispatch_unknown_then_webhook_completes_once(session_factory, client):
    lead_id = dispatch_unknown_lead(session_factory)
    body = report("end_of_call_hot", call_id="call_fixture_201")
    assert post_webhook(client, body).json() == {"status": "processed"}
    with session_factory() as session:
        assert session.get(Lead, lead_id).status == "completed"
        attempt = session.scalar(select(CallAttempt))
        assert (attempt.status, attempt.provider_call_id) == ("completed", "call_fixture_201")
    assert post_webhook(client, body).json() == {"status": "duplicate"}
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(QualificationResult)) == 1
    events = [e["event_type"] for e in client.get(f"/api/v1/leads/{lead_id}/activity").json()]
    assert "call_dispatch_attached" in events and events[-1] == "workflow_completed"


def test_dispatch_unknown_two_candidates_is_unmatched(session_factory, client):
    first = dispatch_unknown_lead(session_factory)
    second = dispatch_unknown_lead(session_factory)
    response = post_webhook(client, report("end_of_call_hot", call_id="call_fixture_202"))
    assert response.json() == {"status": "unmatched"}
    for lead_id in (first, second):
        attempt = attempt_of(session_factory, lead_id)
        assert attempt.status == "dispatch_unknown" and attempt.provider_call_id is None
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(QualificationResult)) == 0
        assert session.scalar(select(WebhookReceipt)).status == "unmatched"


def test_dispatch_unknown_older_than_30_minutes_is_unmatched(session_factory, client):
    lead_id = dispatch_unknown_lead(session_factory)
    with session_factory() as session:
        session.scalar(select(CallAttempt)).created_at = utc_now() - timedelta(minutes=31)
        session.commit()
    assert post_webhook(client, report("end_of_call_hot", call_id="call_fixture_203")).json() == {
        "status": "unmatched"}
    assert attempt_of(session_factory, lead_id).status == "dispatch_unknown"


def test_dispatch_unknown_other_phone_number_id_is_unmatched(session_factory, client):
    dispatch_unknown_lead(session_factory)
    body = report("end_of_call_hot", call_id="call_fixture_204").replace(b'"pn_test"', b'"pn_other"')
    assert post_webhook(client, body).json() == {"status": "unmatched"}


def test_dispatch_unknown_other_customer_number_is_unmatched(session_factory, client):
    dispatch_unknown_lead(session_factory)
    body = report("end_of_call_hot", call_id="call_fixture_205").replace(
        b'"number": "+12025550101"', b'"number": "+12025550102"')
    assert post_webhook(client, body).json() == {"status": "unmatched"}


def test_second_start_on_dispatch_unknown_lead_places_no_call(session_factory, client, monkeypatch):
    lead_id = dispatch_unknown_lead(session_factory)
    calls = []
    monkeypatch.setattr(routes, "provider", raising(httpx.ReadTimeout, calls))
    assert start(client, lead_id)["workflow_status"] == "call_in_progress"
    assert calls == []
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(CallAttempt)) == 1
