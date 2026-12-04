"""Vapi test helpers. No network: every HTTP call goes through httpx.MockTransport."""
import hashlib
import hmac
import json
import time
from pathlib import Path

import httpx
from pydantic import SecretStr

from backend.app.agent.graph import LeadAgent
from backend.app.agent.nodes import AgentDependencies
from backend.app.config import settings
from backend.app.providers.calls.vapi import VapiCallProvider
from backend.tests.helpers import (
    COLD, FAILED, HOT, NO_ANSWER, NO_DISCLOSURE, OPT_OUT, WARM, WRONG, make_lead,
)

FIXTURES = Path(__file__).parent / "fixtures" / "vapi"
WEBHOOK_SECRET = "test-webhook-secret-not-real"
API_KEY = "test-api-key-not-real"
WEBHOOK_URL = "/api/v1/webhooks/vapi"


def enable_vapi(monkeypatch) -> None:
    """Every live guard satisfied for the fictional test numbers only."""
    monkeypatch.setattr(settings, "call_provider_mode", "vapi")
    monkeypatch.setattr(settings, "live_calls_enabled", True)
    monkeypatch.setattr(settings, "allowed_call_countries", frozenset({"US"}))
    monkeypatch.setattr(settings, "allowed_call_recipients", frozenset(
        {HOT, WARM, COLD, NO_ANSWER, OPT_OUT, WRONG, NO_DISCLOSURE, FAILED}
    ))
    monkeypatch.setattr(settings, "vapi_api_key", SecretStr(API_KEY))
    monkeypatch.setattr(settings, "vapi_assistant_id", "assistant-test")
    monkeypatch.setattr(settings, "vapi_phone_number_id", "pn_test")
    monkeypatch.setattr(settings, "vapi_structured_output_id", "so_test")
    monkeypatch.setattr(settings, "vapi_webhook_hmac_secret", SecretStr(WEBHOOK_SECRET))


def mock_vapi(call_id: str = "vapi-call-0001", status_code: int = 201, body=None, requests=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        payload = {"id": call_id, "status": "queued"} if body is None else body
        return httpx.Response(status_code, json=payload)

    return VapiCallProvider(
        api_key=API_KEY, assistant_id="assistant-test", phone_number_id="pn_test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def pending_lead(session_factory, phone: str = HOT, call_id: str = "vapi-call-0001") -> str:
    """Dispatch through the real graph and guard with a mocked Vapi; returns the lead id."""
    with session_factory() as session:
        lead = make_lead(session, phone=phone)
        agent = LeadAgent(AgentDependencies(session, mock_vapi(call_id)))
        state = agent.run(agent.initial_state(lead.id))
        assert state["workflow_status"] == "call_in_progress", state
        session.commit()
        return lead.id


def report(name: str, call_id: str = "vapi-call-0001", lead_id: str = "lead") -> bytes:
    text = (FIXTURES / f"{name}.json").read_text(encoding="utf-8")
    return text.replace("CALL_ID", call_id).replace("LEAD_ID", lead_id).encode()


def report_dict(name: str, call_id: str = "vapi-call-0001") -> dict:
    return json.loads(report(name, call_id))


def sign(body: bytes, timestamp: str, secret: str = WEBHOOK_SECRET) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def post_webhook(client, body: bytes, secret: str | None = WEBHOOK_SECRET,
                 timestamp: str | None = None, signature: str | None = None,
                 signed_body: bytes | None = None):
    """POST with a valid HMAC by default; override pieces to forge a bad request."""
    timestamp = str(int(time.time())) if timestamp is None else timestamp
    headers = {"content-type": "application/json"}
    if secret is not None:
        headers["x-timestamp"] = timestamp
        headers["x-signature"] = signature or sign(
            body if signed_body is None else signed_body, timestamp, secret)
    return client.post(WEBHOOK_URL, content=body, headers=headers)
