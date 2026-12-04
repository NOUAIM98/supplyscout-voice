"""Spec 3.9: the smoke script refuses without every guard and the exact confirmation,
and a refusal makes no database write and no HTTP request."""
import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from backend.app.config import Settings
from backend.app.db.models import CallAttempt, Lead
from backend.poc import vapi_smoke_call
from backend.tests.helpers import AGENCY_ID, HOT, WARM, add_agency
from backend.tests.vapi_helpers import mock_vapi


def ready_settings(**overrides) -> Settings:
    values = dict(
        _env_file=None, call_provider_mode="vapi", live_calls_enabled=True,
        portfolio_demo_only=False, allowed_call_countries="US", allowed_call_recipients=HOT,
        app_env="development", vapi_api_key=SecretStr("test-key"),
        vapi_assistant_id="assistant-test", vapi_phone_number_id="pn_test",
        vapi_structured_output_id="so_test", vapi_webhook_hmac_secret=SecretStr("test-secret"),
    )
    values.update(overrides)
    return Settings(**values)


class Forbidden:
    """Fails the test if the script reaches the database, the provider or the prompt."""

    def __init__(self, what: str):
        self.what = what
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError(f"{self.what} must not be reached")


def run(argv, configured, answer=None):
    prompts = []

    def input_fn(prompt):
        prompts.append(prompt)
        if answer is None:
            raise AssertionError("prompt must not be reached")
        return answer

    sessions, providers = Forbidden("database"), Forbidden("provider")
    code = vapi_smoke_call.main(argv, configured=configured, input_fn=input_fn,
                                session_factory=sessions, provider_factory=providers)
    return code, prompts, sessions.calls, providers.calls


@pytest.mark.parametrize("overrides,number", [
    (dict(call_provider_mode="fake"), HOT),
    (dict(live_calls_enabled=False), HOT),
    (dict(portfolio_demo_only=True), HOT),
    ({}, "2025550101"),
    ({}, WARM),  # valid E.164 but not allowlisted
])
def test_smoke_refuses_before_prompt(overrides, number, capsys):
    code, prompts, db, provider = run([number, "--agency-id", AGENCY_ID], ready_settings(**overrides))
    assert code == vapi_smoke_call.REFUSED
    assert prompts == [] and db == 0 and provider == 0
    out = capsys.readouterr().out
    assert "No call placed" in out and HOT not in out


@pytest.mark.parametrize("answer", ["", "CALL", "call 0101", "CALL 0102", "CALL 0101 ", "yes",
                                    f"CALL {HOT}"])
def test_smoke_refuses_without_exact_confirmation(answer, capsys):
    code, prompts, db, provider = run([HOT, "--agency-id", AGENCY_ID], ready_settings(), answer)
    assert code == vapi_smoke_call.REFUSED
    assert prompts == ["This places ONE real call. Type 'CALL 0101' to continue: "]
    assert db == 0 and provider == 0
    assert "confirmation did not match" in capsys.readouterr().out


def test_smoke_refusal_makes_no_http_request(monkeypatch):
    sent = []
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request",
                        lambda self, request: sent.append(request) or pytest.fail("HTTP"))
    code, *_ = run([HOT, "--agency-id", AGENCY_ID], ready_settings(), "nope")
    assert code == vapi_smoke_call.REFUSED and sent == []


def test_smoke_confirmed_dispatches_through_guard_with_mocked_vapi(session_factory, monkeypatch, capsys):
    """Offline: MockTransport stands in for Vapi; proves the confirmed path uses the workflow."""
    from backend.app.config import settings
    for name, value in dict(call_provider_mode="vapi", live_calls_enabled=True,
                            portfolio_demo_only=False, allowed_call_countries=frozenset({"US"}),
                            allowed_call_recipients=frozenset({HOT})).items():
        monkeypatch.setattr(settings, name, value)
    with session_factory() as session:
        add_agency(session)
        session.commit()
    requests = []
    code = vapi_smoke_call.main(
        [HOT, "--agency-id", AGENCY_ID], configured=ready_settings(),
        input_fn=lambda prompt: "CALL 0101", session_factory=session_factory,
        provider_factory=lambda: mock_vapi("call_fixture_smoke", requests=requests))
    assert code == 0 and len(requests) == 1
    out = capsys.readouterr().out
    assert "workflow_status=call_in_progress" in out and HOT not in out
    with session_factory() as session:
        lead = session.scalar(select(Lead))
        assert lead.consent_source == "operator_smoke_test"
        assert session.scalar(select(CallAttempt)).provider_call_id == "call_fixture_smoke"


def test_smoke_unknown_agency_refuses_without_dispatch(session_factory):
    providers = Forbidden("provider")
    code = vapi_smoke_call.main(
        [HOT, "--agency-id", "no-such-agency"], configured=ready_settings(),
        input_fn=lambda prompt: "CALL 0101", session_factory=session_factory,
        provider_factory=providers)
    assert code == vapi_smoke_call.REFUSED and providers.calls == 0
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Lead)) == 0
