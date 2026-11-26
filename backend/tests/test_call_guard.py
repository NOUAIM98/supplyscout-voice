from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from backend.app.api import routes
from backend.app.config import Settings
from backend.app.db.models import AuditEvent, CallAttempt, SuppressionEntry
from backend.app.db.repositories import AuditRepository
from backend.app.providers.calls.guard import LiveCallBlocked, assert_call_allowed, mask_phone
from backend.tests.helpers import HOT, create_demo_lead, make_lead


def live_settings(**overrides) -> Settings:
    values = dict(
        _env_file=None, portfolio_demo_only=False, live_calls_enabled=True,
        allowed_call_countries="US", allowed_call_recipients=HOT, app_env="development",
    )
    values.update(overrides)
    configured = Settings(**values)
    # The Literal only admits "fake" until Phase 2; simulate a selected live provider.
    object.__setattr__(configured, "call_provider_mode", "live-test")
    return configured


def blocked_code(session, settings, lead, mode) -> str:
    with pytest.raises(LiveCallBlocked) as exc:
        assert_call_allowed(session, settings, lead, provider_mode=mode)
    return exc.value.code


def test_guards_default_closed():
    configured = Settings(_env_file=None)
    assert configured.portfolio_demo_only is True
    assert configured.call_provider_mode == "fake"
    assert configured.live_calls_enabled is False
    assert configured.allowed_call_recipients == frozenset()
    assert configured.allowed_call_countries == frozenset()


def test_recipient_allowlist_is_exact_match_not_substring():
    configured = Settings(_env_file=None, allowed_call_recipients=f" {HOT} ,+12025550102")
    assert configured.allowed_call_recipients == frozenset({HOT, "+12025550102"})
    assert "+1202555" not in configured.allowed_call_recipients


def test_valid_lead_passes_fake(db_session):
    assert_call_allowed(db_session, Settings(_env_file=None), make_lead(db_session), provider_mode="fake")


def test_valid_lead_passes_live(db_session):
    assert_call_allowed(db_session, live_settings(), make_lead(db_session), provider_mode="live-test")


def test_demo_lead_never_reaches_live_provider(db_session):
    lead = make_lead(db_session)
    AuditRepository(db_session).record(lead.id, "demo_lead_created")
    assert blocked_code(db_session, live_settings(), lead, "live-test") == "demo_lead_live_provider"


def test_portfolio_mode_blocks_live_before_other_checks(db_session):
    lead = make_lead(db_session, phone="not-a-phone", consent_given=False)
    configured = live_settings(portfolio_demo_only=True, live_calls_enabled=False)
    assert blocked_code(db_session, configured, lead, "live-test") == "portfolio_demo_only"


def test_live_provider_not_selected_blocks(db_session):
    configured = live_settings()
    object.__setattr__(configured, "call_provider_mode", "fake")
    assert blocked_code(db_session, configured, make_lead(db_session), "live-test") == "live_provider_not_selected"


def test_live_calls_disabled_blocks(db_session):
    configured = live_settings(live_calls_enabled=False)
    assert blocked_code(db_session, configured, make_lead(db_session), "live-test") == "live_calls_disabled"


@pytest.mark.parametrize("mode", ["fake", "live-test"])
@pytest.mark.parametrize("phone", ["12025550101", "+0202555010", "+1 202 555 0101", ""])
def test_invalid_e164_blocks(db_session, mode, phone):
    assert blocked_code(db_session, live_settings(), make_lead(db_session, phone=phone), mode) == "invalid_phone"


@pytest.mark.parametrize("mode", ["fake", "live-test"])
@pytest.mark.parametrize("override", [
    {"consent_given": False},
    {"consent_captured_at": None},
    {"consent_text_version": None},
])
def test_missing_consent_blocks(db_session, mode, override):
    lead = make_lead(db_session, **override)
    assert blocked_code(db_session, live_settings(), lead, mode) == "consent_missing"


@pytest.mark.parametrize("mode", ["fake", "live-test"])
def test_opted_out_blocks(db_session, mode):
    lead = make_lead(db_session, opted_out_at=datetime(2026, 11, 2, tzinfo=timezone.utc))
    assert blocked_code(db_session, live_settings(), lead, mode) == "opted_out"


@pytest.mark.parametrize("mode", ["fake", "live-test"])
def test_suppressed_phone_blocks(db_session, mode):
    lead = make_lead(db_session)
    db_session.add(SuppressionEntry(id="s1", agency_id=lead.agency_id, phone_e164=HOT, reason="manual"))
    db_session.flush()
    assert blocked_code(db_session, live_settings(), lead, mode) == "suppressed"


def test_suppression_is_scoped_to_agency(db_session):
    lead = make_lead(db_session)
    other = make_lead(db_session, agency_id="agency-test-0002")
    db_session.add(SuppressionEntry(id="s1", agency_id=other.agency_id, phone_e164=HOT, reason="manual"))
    db_session.flush()
    assert_call_allowed(db_session, live_settings(), lead, provider_mode="fake")


def test_country_not_allowed_blocks(db_session):
    assert blocked_code(db_session, live_settings(allowed_call_countries=""), make_lead(db_session), "live-test") == "country_not_allowed"
    assert blocked_code(db_session, live_settings(allowed_call_countries="FR,MA"), make_lead(db_session), "live-test") == "country_not_allowed"


def test_recipient_allowlist_required_outside_production(db_session):
    lead = make_lead(db_session)
    assert blocked_code(db_session, live_settings(allowed_call_recipients=""), lead, "live-test") == "recipient_not_allowlisted"
    assert_call_allowed(db_session, live_settings(allowed_call_recipients="", app_env="production"),
                        lead, provider_mode="live-test")


def test_country_and_allowlist_do_not_apply_to_fake(db_session):
    assert_call_allowed(db_session, Settings(_env_file=None), make_lead(db_session, country_code="MA"),
                        provider_mode="fake")


def test_phone_mask_never_returns_full_number():
    assert mask_phone(HOT) == "+12******101"
    assert HOT not in mask_phone(HOT)
    assert mask_phone("+123") == "***"


def test_blocked_call_creates_no_attempt_and_audits_reason_only(client, session_factory):
    lead_id = create_demo_lead(client, consent_given=False)
    state = client.post(f"/api/v1/leads/{lead_id}/start-qualification").json()
    assert state["workflow_status"] == "blocked"
    assert state["blocked_reason"] == "consent_missing"
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(CallAttempt)) == 0
        events = [e for e in session.scalars(select(AuditEvent)) if e.event_type == "call_blocked"]
        assert len(events) == 1 and events[0].safe_payload == {"reason": "consent_missing"}
    assert client.get(f"/api/v1/leads/{lead_id}/call-attempts").json() == []


def test_invalid_e164_rejected_before_provider_invocation(client, session_factory, monkeypatch):
    calls = []
    monkeypatch.setattr(routes.provider, "start_qualification_call",
                        lambda *a, **k: calls.append(1))
    with session_factory() as session:
        lead = make_lead(session, phone="+12-INVALID")
        session.commit()
        lead_id = lead.id
    state = client.post(f"/api/v1/leads/{lead_id}/start-qualification").json()
    assert state["workflow_status"] == "blocked" and state["blocked_reason"] == "invalid_phone"
    assert calls == []
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(CallAttempt)) == 0
