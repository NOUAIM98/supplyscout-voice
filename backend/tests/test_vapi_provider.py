import json
import logging
from decimal import Decimal

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from backend.app.agent.graph import LeadAgent
from backend.app.agent.nodes import AgentDependencies
from backend.app.api import routes
from backend.app.config import Settings, settings
from backend.app.db.models import CallAttempt, Lead, QualificationResult
from backend.app.providers.calls.base import outcome_is_valid
from backend.app.providers.calls.factory import create_call_provider
from backend.app.providers.calls.fake import FakeCallProvider
from backend.app.providers.calls.vapi import (
    InvalidCallReport, VapiCallProvider, parse_end_of_call_report,
)
from backend.tests.helpers import HOT, OPT_OUT, create_demo_lead, make_lead, start
from backend.tests.vapi_helpers import API_KEY, enable_vapi, mock_vapi, report_dict


def run(session, lead, provider):
    agent = LeadAgent(AgentDependencies(session, provider))
    return agent.run_with_transitions(agent.initial_state(lead.id))


# --- settings and factory ---------------------------------------------------

def test_vapi_settings_default_off(monkeypatch):
    for name in ("CALL_PROVIDER_MODE", "VAPI_API_KEY", "VAPI_WEBHOOK_HMAC_SECRET", "LIVE_CALLS_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    configured = Settings(_env_file=None)
    assert configured.call_provider_mode == "fake"
    assert configured.live_calls_enabled is False
    assert configured.vapi_api_key is None and configured.vapi_webhook_hmac_secret is None
    assert configured.vapi_base_url == "https://api.vapi.ai"


def test_vapi_secrets_are_masked_in_repr(monkeypatch):
    monkeypatch.setenv("CALL_PROVIDER_MODE", "vapi")
    monkeypatch.setenv("VAPI_API_KEY", API_KEY)
    configured = Settings(_env_file=None)
    assert configured.call_provider_mode == "vapi"
    assert API_KEY not in repr(configured) and API_KEY not in str(configured.model_dump())


def _vapi_settings(**overrides) -> Settings:
    values = dict(
        call_provider_mode="vapi", vapi_api_key=SecretStr(API_KEY),
        vapi_assistant_id="assistant-test", vapi_phone_number_id="pn_test",
        vapi_webhook_hmac_secret=SecretStr("secret"),
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_factory_builds_vapi_provider_when_fully_configured():
    assert isinstance(create_call_provider(_vapi_settings()), VapiCallProvider)


@pytest.mark.parametrize("missing", [
    "vapi_api_key", "vapi_assistant_id", "vapi_phone_number_id", "vapi_webhook_hmac_secret",
])
def test_factory_refuses_vapi_without_required_setting(missing):
    with pytest.raises(RuntimeError) as error:
        create_call_provider(_vapi_settings(**{missing: None}))
    assert missing.upper() in str(error.value)
    assert API_KEY not in str(error.value)


def test_factory_refuses_blank_secret_and_plain_http():
    with pytest.raises(RuntimeError):
        create_call_provider(_vapi_settings(vapi_webhook_hmac_secret=SecretStr("  ")))
    with pytest.raises(RuntimeError, match="https"):
        create_call_provider(_vapi_settings(vapi_base_url="http://api.vapi.ai"))


# --- call creation ----------------------------------------------------------

def test_call_request_shape_and_pending_result(db_session, monkeypatch, no_network):
    enable_vapi(monkeypatch)
    requests = []
    lead = make_lead(db_session)
    state, observed = run(db_session, lead, mock_vapi("vapi-call-42", requests=requests))
    assert observed == ["call_queued", "call_in_progress"]
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "https://api.vapi.ai/call"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    body = json.loads(request.content)
    assert body["assistantId"] == "assistant-test"
    assert body["phoneNumberId"] == "pn_test"
    assert body["customer"] == {"number": HOT}
    assert body["metadata"] == {"lead_id": lead.id, "call_type": "qualification"}
    variables = body["assistantOverrides"]["variableValues"]
    assert variables["lead_first_name"] == "Fictional"
    assert Decimal(variables["listing_price_min"]) == Decimal("420000")
    # Only the first name goes to the provider; no email, message or consent data.
    assert "Fictional Buyer" not in request.content.decode()
    attempt = db_session.scalar(select(CallAttempt))
    assert (attempt.status, attempt.provider_call_id) == ("in_progress", "vapi-call-42")
    assert db_session.get(Lead, lead.id).status == "call_in_progress"
    assert db_session.scalar(select(func.count()).select_from(QualificationResult)) == 0


@pytest.mark.parametrize("status_code,body", [
    (401, {"message": "unauthorized"}),
    (500, {"error": "boom"}),
    (201, {"status": "queued"}),
    (201, {"id": ""}),
    (201, ["not", "an", "object"]),
])
def test_vapi_rejection_fails_call_without_leaking(db_session, monkeypatch, caplog, status_code, body):
    enable_vapi(monkeypatch)
    lead = make_lead(db_session)
    with caplog.at_level(logging.DEBUG):
        _, observed = run(db_session, lead, mock_vapi(status_code=status_code, body=body))
    assert observed == ["call_queued", "call_failed"]
    assert db_session.scalar(select(CallAttempt)).status == "failed"
    assert "VapiError" in caplog.text
    assert HOT not in caplog.text and API_KEY not in caplog.text


@pytest.mark.parametrize("change,reason", [
    (dict(live_calls_enabled=False), "live_calls_disabled"),
    (dict(portfolio_demo_only=True), "portfolio_demo_only"),
    (dict(allowed_call_recipients=frozenset()), "recipient_not_allowlisted"),
    (dict(allowed_call_countries=frozenset({"MA"})), "country_not_allowed"),
    (dict(call_provider_mode="fake"), "live_provider_not_selected"),
])
def test_vapi_never_dials_unless_every_live_guard_passes(db_session, monkeypatch, change, reason):
    enable_vapi(monkeypatch)
    for name, value in change.items():
        monkeypatch.setattr(settings, name, value)
    requests = []
    lead = make_lead(db_session)
    state, observed = run(db_session, lead, mock_vapi(requests=requests))
    assert observed == ["blocked"] and state["blocked_reason"] == reason
    assert requests == [] and db_session.scalar(select(func.count()).select_from(CallAttempt)) == 0


def test_vapi_respects_consent_and_suppression(db_session, monkeypatch):
    enable_vapi(monkeypatch)
    requests = []
    no_consent = make_lead(db_session, consent_given=False)
    assert run(db_session, no_consent, mock_vapi(requests=requests))[0]["blocked_reason"] == "consent_missing"
    opted = make_lead(db_session, phone=OPT_OUT, opted_out_at=no_consent.created_at)
    assert run(db_session, opted, mock_vapi(requests=requests))[0]["blocked_reason"] == "opted_out"
    assert requests == []


def test_demo_lead_never_uses_vapi_even_in_vapi_mode(client, monkeypatch, session_factory):
    enable_vapi(monkeypatch)
    requests = []
    monkeypatch.setattr(routes, "provider", mock_vapi(requests=requests))
    lead_id = create_demo_lead(client)
    assert start(client, lead_id)["workflow_status"] == "completed"
    assert requests == []
    with session_factory() as session:
        assert session.scalar(select(CallAttempt)).provider_call_id.startswith("fake-")


def test_demo_lead_blocked_if_handed_a_vapi_provider(client, monkeypatch, session_factory):
    enable_vapi(monkeypatch)
    lead_id = create_demo_lead(client)
    requests = []
    with session_factory() as session:
        state, observed = run(session, session.get(Lead, lead_id), mock_vapi(requests=requests))
    assert state["blocked_reason"] == "demo_lead_live_provider" and requests == []


def test_fake_provider_still_default(db_session):
    lead = make_lead(db_session)
    _, observed = run(db_session, lead, FakeCallProvider())
    assert observed[-1] == "completed"


# --- end-of-call parsing ----------------------------------------------------

def test_parse_hot_report_maps_every_field():
    parsed = parse_end_of_call_report(report_dict("end_of_call_hot", "c-1"))
    outcome = parsed.outcome
    assert parsed.provider_call_id == "c-1" and outcome_is_valid(outcome)
    assert outcome.call_status == "completed" and outcome.reached == "yes"
    assert outcome.ai_disclosure_delivered and outcome.recording_notice_delivered
    assert (outcome.budget_min, outcome.budget_max) == (Decimal("430000"), Decimal("470000"))
    assert outcome.areas == ["Fictional Heights"] and outcome.bedrooms_min == 2
    assert (outcome.timeline, outcome.financing, outcome.viewing_requested) == (
        "0_3_months", "cash", "yes")
    assert outcome.preferred_slot_text == "Saturday morning"
    assert outcome.summary.startswith("Fictional buyer")
    # The transcript is never copied into the outcome.
    assert "TRANSCRIPT-MARKER" not in repr(outcome)


@pytest.mark.parametrize("reason,status", [
    ("customer-did-not-answer", "no_answer"), ("customer-busy", "no_answer"),
    ("voicemail", "no_answer"), ("pipeline-error-openai-llm-failed", "failed"),
    ("twilio-failed-to-connect-call", "failed"), (None, "failed"),
    ("something-new", "failed"),
])
def test_parse_ended_reason(reason, status):
    payload = report_dict("end_of_call_hot")
    payload["message"]["endedReason"] = reason
    assert parse_end_of_call_report(payload).outcome.call_status == status


def test_parse_missing_fields_stay_unknown():
    payload = report_dict("end_of_call_opt_out")
    outcome = parse_end_of_call_report(payload).outcome
    assert outcome.opt_out_requested is True
    assert (outcome.timeline, outcome.financing, outcome.budget_min) == ("unknown", "unknown", None)


@pytest.mark.parametrize("mutate", [
    lambda d: d["message"]["analysis"].pop("structuredData"),
    lambda d: d["message"].pop("analysis"),
    lambda d: d["message"]["analysis"]["structuredData"].update(budget_min="lots"),
    lambda d: d["message"]["analysis"]["structuredData"].update(budget_max=-5),
    lambda d: d["message"]["analysis"]["structuredData"].update(budget_min=True),
    lambda d: d["message"]["analysis"]["structuredData"].update(bedrooms_min=2.5),
    lambda d: d["message"]["analysis"]["structuredData"].update(areas="Downtown"),
    lambda d: d["message"]["analysis"]["structuredData"].update(opt_out_requested="no"),
    lambda d: d["message"]["analysis"]["structuredData"].update(reached=1),
])
def test_parse_unusable_data_gives_no_outcome(mutate):
    payload = report_dict("end_of_call_hot")
    mutate(payload)
    assert parse_end_of_call_report(payload).outcome is None


def test_parse_out_of_vocabulary_enum_is_rejected_by_validator():
    payload = report_dict("end_of_call_hot")
    payload["message"]["analysis"]["structuredData"]["timeline"] = "soon"
    assert not outcome_is_valid(parse_end_of_call_report(payload).outcome)


@pytest.mark.parametrize("payload", [
    None, [], {}, {"message": {"type": "status-update"}},
    {"message": {"type": "end-of-call-report"}},
    {"message": {"type": "end-of-call-report", "call": {"id": ""}}},
])
def test_parse_without_call_id_raises(payload):
    with pytest.raises(InvalidCallReport):
        parse_end_of_call_report(payload)
