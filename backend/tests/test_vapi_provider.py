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
        vapi_structured_output_id="so_test",
        vapi_webhook_hmac_secret=SecretStr("secret"),
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_factory_builds_vapi_provider_when_fully_configured():
    assert isinstance(create_call_provider(_vapi_settings()), VapiCallProvider)


@pytest.mark.parametrize("missing", [
    "vapi_api_key", "vapi_assistant_id", "vapi_phone_number_id", "vapi_webhook_hmac_secret",
    "vapi_structured_output_id",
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
    # Request-level metadata is not a verified Vapi field: nothing depends on it.
    assert "metadata" not in body
    assert body["assistantOverrides"]["firstMessage"] == (
        "Hello Fictional, this is an AI assistant calling on behalf of Fictional Agency about "
        "your property enquiry DEMO-LISTING-001. This call is recorded, and you can ask us to "
        "stop calling you at any time. Is now a good time?")
    variables = body["assistantOverrides"]["variableValues"]
    assert variables["lead_first_name"] == "Fictional"
    assert variables["agency_name"] == "Fictional Agency"
    assert Decimal(variables["listing_price_min"]) == Decimal("420000")
    # Only the first name goes to the provider; no email, message or consent data.
    assert "Fictional Buyer" not in request.content.decode()
    attempt = db_session.scalar(select(CallAttempt))
    assert (attempt.status, attempt.provider_call_id) == ("in_progress", "vapi-call-42")
    assert db_session.get(Lead, lead.id).status == "call_in_progress"
    assert db_session.scalar(select(func.count()).select_from(QualificationResult)) == 0


@pytest.mark.parametrize("status_code,body,reason", [
    (401, {"message": "unauthorized"}, "http_4xx"),
    (500, {"error": "boom"}, "http_5xx"),
    (201, {"status": "queued"}, "missing_id"),
    (201, {"id": ""}, "missing_id"),
    (201, ["not", "an", "object"], "missing_id"),
])
def test_vapi_rejection_audits_reason_code_only(db_session, monkeypatch, status_code, body, reason):
    from backend.app.db.models import AuditEvent
    enable_vapi(monkeypatch)
    lead = make_lead(db_session)
    run(db_session, lead, mock_vapi(status_code=status_code, body=body))
    event = db_session.scalar(select(AuditEvent).where(AuditEvent.event_type == "call_dispatch_failed"))
    assert event.safe_payload == {"reason": reason}
    assert db_session.get(Lead, lead.id).status == "call_failed"


def test_vapi_unreachable_audits_not_sent(db_session, monkeypatch):
    import httpx
    from backend.app.db.models import AuditEvent
    from backend.app.providers.calls.vapi import VapiCallProvider
    enable_vapi(monkeypatch)
    lead = make_lead(db_session)

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    provider = VapiCallProvider(api_key=API_KEY, assistant_id="assistant-test",
                                phone_number_id="pn_test",
                                client=httpx.Client(transport=httpx.MockTransport(refuse)))
    run(db_session, lead, provider)
    event = db_session.scalar(select(AuditEvent).where(AuditEvent.event_type == "call_dispatch_failed"))
    assert event.safe_payload == {"reason": "not_sent"}
    assert db_session.scalar(select(CallAttempt)).status == "failed"


def test_vapi_timeout_is_dispatch_unknown_not_failed(db_session, monkeypatch):
    """Spec AC-2 lists timeout as a failure; Phase 2.1 G5 deliberately keeps a read timeout
    recoverable (the call may exist), so it is dispatch_unknown with no failure audit."""
    import httpx
    from backend.app.db.models import AuditEvent
    from backend.app.providers.calls.vapi import VapiCallProvider
    enable_vapi(monkeypatch)
    lead = make_lead(db_session)

    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    provider = VapiCallProvider(api_key=API_KEY, assistant_id="assistant-test",
                                phone_number_id="pn_test",
                                client=httpx.Client(transport=httpx.MockTransport(timeout)))
    run(db_session, lead, provider)
    assert db_session.scalar(select(CallAttempt)).status == "dispatch_unknown"
    assert db_session.scalar(select(func.count()).select_from(AuditEvent).where(
        AuditEvent.event_type == "call_dispatch_failed")) == 0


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


# --- end-of-call parsing (artifact.structuredOutputs) -------------------------

def parse(payload):
    return parse_end_of_call_report(payload, structured_output_id="so_test")


def _result(payload) -> dict:
    return payload["message"]["artifact"]["structuredOutputs"]["so_test"]["result"]


def test_parse_hot_report_maps_every_field():
    parsed = parse(report_dict("end_of_call_hot", "call_fixture_001"))
    outcome = parsed.outcome
    assert parsed.provider_call_id == "call_fixture_001" and outcome_is_valid(outcome)
    assert parsed.customer_number == HOT and parsed.phone_number_id == "pn_test"
    assert outcome.call_status == "completed" and outcome.reached == "yes"
    assert (outcome.budget_min, outcome.budget_max) == (Decimal("430000"), Decimal("470000"))
    assert outcome.areas == ["Fictional Heights"] and outcome.bedrooms_min == 2
    assert (outcome.timeline, outcome.financing, outcome.viewing_requested) == (
        "0_3_months", "cash", "yes")
    assert outcome.preferred_slot_text == "Saturday morning"
    assert outcome.summary.startswith("Fictional buyer")
    # Disclosure is never read from model output (the fixture's result says false).
    assert outcome.ai_disclosure_delivered is False and parsed.messages
    assert "TRANSCRIPT-MARKER" not in repr(outcome)


def test_structured_output_present_is_used_and_legacy_analysis_ignored():
    payload = report_dict("end_of_call_hot")
    payload["message"]["analysis"] = {"structuredData": {"timeline": "12_plus_months"}}
    assert parse(payload).outcome.timeline == "0_3_months"


def test_structured_output_null_result_is_missing():
    payload = report_dict("end_of_call_hot")
    payload["message"]["artifact"]["structuredOutputs"]["so_test"]["result"] = None
    parsed = parse(payload)
    assert parsed.outcome is None and parsed.problem == "structured_output_missing"


@pytest.mark.parametrize("mutate", [
    lambda m: m["artifact"]["structuredOutputs"].pop("so_test"),
    lambda m: m["artifact"].pop("structuredOutputs"),
    lambda m: m.pop("artifact"),
    lambda m: m["artifact"]["structuredOutputs"].update(
        so_other=m["artifact"]["structuredOutputs"].pop("so_test")),
])
def test_structured_output_missing_id_is_missing(mutate):
    payload = report_dict("end_of_call_hot")
    mutate(payload["message"])
    parsed = parse(payload)
    assert parsed.outcome is None and parsed.problem == "structured_output_missing"


@pytest.mark.parametrize("reason,status", [
    ("customer-did-not-answer", "no_answer"), ("customer-busy", "no_answer"),
    ("voicemail", "no_answer"), ("pipeline-error-openai-llm-failed", "failed"),
    ("twilio-failed-to-connect-call", "failed"), (None, "failed"),
    ("something-new", "failed"),
])
def test_parse_ended_reason(reason, status):
    payload = report_dict("end_of_call_hot")
    payload["message"]["endedReason"] = reason
    assert parse(payload).outcome.call_status == status


def test_parse_missing_fields_stay_unknown():
    outcome = parse(report_dict("end_of_call_opt_out")).outcome
    assert outcome.opt_out_requested is True
    assert (outcome.timeline, outcome.financing, outcome.budget_min) == ("unknown", "unknown", None)


@pytest.mark.parametrize("change,expected", [
    ({"timeline": "soon"}, "unknown"), ({"financing": "loan"}, "unknown"),
    ({"reached": "maybe"}, "unknown"), ({"property_type": "castle"}, "unknown"),
    ({"call_language": "de"}, None), ({"budget_min": "lots"}, None),
    ({"budget_max": -5}, None), ({"budget_min": True}, None),
    ({"bedrooms_min": 2.5}, None), ({"bedrooms_min": 51}, None),
    ({"areas": "Downtown"}, []), ({"areas": ["ok", 7]}, []), ({"reached": 1}, "unknown"),
    ({"budget_currency": "dollars"}, None), ({"preferred_slot_text": "x" * 201}, None),
    ({"timeline": None}, "unknown"),
])
def test_structured_output_bad_field_is_coerced_and_rest_kept(change, expected):
    """Spec 3.4 (objective 2): only the bad field falls back to unknown/None."""
    payload = report_dict("end_of_call_hot")
    _result(payload).update(change)
    parsed = parse(payload)
    (name,) = change
    assert parsed.problem is None and parsed.coerced_fields == (name,)
    outcome = parsed.outcome
    assert outcome.call_status == "completed" and getattr(outcome, name) == expected
    reference = parse(report_dict("end_of_call_hot")).outcome
    for other in ("reached", "budget_min", "budget_max", "budget_currency", "timeline",
                  "financing", "purpose", "viewing_requested", "preferred_slot_text", "areas"):
        if other != name:
            assert getattr(outcome, other) == getattr(reference, other), other


def test_structured_output_several_bad_fields_listed_sorted_by_name():
    payload = report_dict("end_of_call_hot")
    _result(payload).update({"timeline": "soon", "budget_min": "lots", "financing": 3})
    parsed = parse(payload)
    assert parsed.coerced_fields == ("budget_min", "financing", "timeline")
    assert parsed.outcome.budget_max == Decimal("470000") and parsed.outcome.purpose == "live"


def test_structured_output_valid_result_has_no_coerced_fields():
    assert parse(report_dict("end_of_call_hot")).coerced_fields == ()


@pytest.mark.parametrize("change", [{"opt_out_requested": "no"}, {"opt_out_requested": "yes"},
                                    {"wrong_number": 1}, {"wrong_number": "true"}])
def test_structured_output_bad_safety_field_needs_review_not_default(change):
    """No safe default exists for an unreadable opt-out or wrong-number answer."""
    payload = report_dict("end_of_call_hot")
    _result(payload).update(change)
    parsed = parse(payload)
    assert parsed.outcome is None and parsed.problem == "safety_field_invalid"
    assert parsed.coerced_fields == tuple(change)


def test_structured_output_result_not_an_object_is_invalid():
    payload = report_dict("end_of_call_hot")
    payload["message"]["artifact"]["structuredOutputs"]["so_test"]["result"] = "yes"
    assert parse(payload).problem == "result_invalid"


@pytest.mark.parametrize("payload", [
    None, [], {}, {"message": {"type": "status-update"}},
    {"message": {"type": "end-of-call-report"}},
    {"message": {"type": "end-of-call-report", "call": {"id": ""}}},
])
def test_parse_without_call_id_raises(payload):
    with pytest.raises(InvalidCallReport):
        parse(payload)


def test_structured_output_schema_file_matches_model():
    from backend.app.providers.calls.vapi_schema import SCHEMA_PATH, schema_json
    assert SCHEMA_PATH.read_text(encoding="utf-8") == schema_json(), (
        "Regenerate: python -m backend.app.providers.calls.vapi_schema")
    schema = json.loads(schema_json())
    assert "ai_disclosure_delivered" not in schema["properties"]
    assert "recording_notice_delivered" not in schema["properties"]
