"""Fail-closed pre-call gate. Runs before any CallAttempt row is created."""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...config import Settings
from ...db.models import Lead, SuppressionEntry
from ...db.repositories import AuditRepository


E164_PATTERN = re.compile(r"\+[1-9]\d{7,14}")


class LiveCallBlocked(PermissionError):
    """A safe, user-displayable call authorization failure with a reason code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def mask_phone(phone: str) -> str:
    return f"{phone[:3]}******{phone[-3:]}" if len(phone) >= 7 else "***"


def is_demo_lead(session: Session, lead: Lead) -> bool:
    return AuditRepository(session).exists(lead.id, "demo_lead_created")


def is_suppressed(session: Session, agency_id: str, phone_e164: str) -> bool:
    return session.scalar(
        select(SuppressionEntry.id).where(
            SuppressionEntry.agency_id == agency_id,
            SuppressionEntry.phone_e164 == phone_e164,
        ).limit(1)
    ) is not None


def assert_call_allowed(
    session: Session, settings: Settings, lead: Lead, *, provider_mode: str | None = None
) -> None:
    """Raise LiveCallBlocked unless every applicable check passes, in a fixed order.

    Consent, suppression and E.164 apply to the fake provider too, so tests exercise
    the real gate. ``provider_mode`` is the mode of the provider about to be used.
    """
    mode = provider_mode or settings.call_provider_mode
    live = mode != "fake"

    # 1. Demo leads never reach a live provider.
    if live and is_demo_lead(session, lead):
        raise LiveCallBlocked("demo_lead_live_provider", "Demo leads can only use the fake provider")
    # 2. Live mode preconditions.
    if live:
        if settings.portfolio_demo_only:
            raise LiveCallBlocked(
                "portfolio_demo_only", "Live calls are disabled for the portfolio deployment"
            )
        if settings.call_provider_mode == "fake":
            raise LiveCallBlocked("live_provider_not_selected", "Live call provider is not selected")
        if not settings.live_calls_enabled:
            raise LiveCallBlocked("live_calls_disabled", "Live calls are disabled")
    # 3. Phone must be E.164.
    if E164_PATTERN.fullmatch(lead.phone_e164 or "") is None:
        raise LiveCallBlocked("invalid_phone", "Lead phone is not valid E.164")
    # 4. Persisted consent evidence.
    if not (lead.consent_given and lead.consent_captured_at and lead.consent_text_version):
        raise LiveCallBlocked("consent_missing", "Recorded call consent is required")
    # 5. Opt-out and per-agency suppression.
    if lead.opted_out_at is not None:
        raise LiveCallBlocked("opted_out", "Lead has opted out of calls")
    if is_suppressed(session, lead.agency_id, lead.phone_e164):
        raise LiveCallBlocked("suppressed", "Phone is on the agency do-not-call list")
    # Phase 3: quiet-hours / local calling-window check goes here.
    if not live:
        return
    # 6. Country allowlist (empty by default → nothing allowed for live).
    if (lead.country_code or "").upper() not in settings.allowed_call_countries:
        raise LiveCallBlocked("country_not_allowed", "Lead country is not enabled for calls")
    # 7. Pilot recipient allowlist outside production (safety net until Phase 5).
    if settings.app_env != "production" and lead.phone_e164 not in settings.allowed_call_recipients:
        raise LiveCallBlocked("recipient_not_allowlisted", "Recipient is not allowlisted")
