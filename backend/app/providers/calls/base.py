from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from ...db.models import Lead

CALL_STATUSES = frozenset({"completed", "no_answer", "failed"})
YES_NO_UNKNOWN = frozenset({"yes", "no", "unknown"})
PROPERTY_TYPES = frozenset(
    {"apartment", "villa", "house", "land", "commercial", "other", "unknown"}
)
TIMELINES = frozenset(
    {"0_3_months", "3_6_months", "6_12_months", "12_plus_months", "unknown"}
)
FINANCING = frozenset({"cash", "pre_approved", "needs_mortgage", "unknown"})
PURPOSES = frozenset({"live", "invest", "unknown"})
LANGUAGES = frozenset({"en", "fr", "ar"})


class DispatchOutcomeUnknown(RuntimeError):
    """The create-call request may have reached the provider (e.g. read timeout), so a
    real call may exist. Never retried blindly; resolved by the webhook or sync-call."""


@dataclass
class QualificationOutcome:
    """Provider-neutral call outcome. Every field defaults to unknown, never a guess."""

    call_status: str
    provider_call_id: str | None = None
    reached: str = "unknown"
    ai_disclosure_delivered: bool = False
    recording_notice_delivered: bool = False
    opt_out_requested: bool = False
    wrong_number: bool = False
    budget_min: Decimal | None = None
    budget_max: Decimal | None = None
    budget_currency: str | None = None
    budget_confirmed: str = "unknown"
    areas: list[str] = field(default_factory=list)
    property_type: str = "unknown"
    bedrooms_min: int | None = None
    timeline: str = "unknown"
    financing: str = "unknown"
    purpose: str = "unknown"
    is_decision_maker: str = "unknown"
    viewing_requested: str = "unknown"
    preferred_slot_text: str | None = None
    call_language: str | None = None
    summary: str | None = None


def outcome_is_valid(outcome: object) -> bool:
    """Reject null/garbage provider output instead of guessing values."""
    if not isinstance(outcome, QualificationOutcome):
        return False
    checks = (
        outcome.reached in YES_NO_UNKNOWN,
        outcome.budget_confirmed in YES_NO_UNKNOWN,
        outcome.is_decision_maker in YES_NO_UNKNOWN,
        outcome.viewing_requested in YES_NO_UNKNOWN,
        outcome.property_type in PROPERTY_TYPES,
        outcome.timeline in TIMELINES,
        outcome.financing in FINANCING,
        outcome.purpose in PURPOSES,
        outcome.call_language is None or outcome.call_language in LANGUAGES,
        isinstance(outcome.areas, list) and all(isinstance(a, str) for a in outcome.areas),
        all(isinstance(flag, bool) for flag in (
            outcome.ai_disclosure_delivered, outcome.recording_notice_delivered,
            outcome.opt_out_requested, outcome.wrong_number,
        )),
    )
    return all(checks)


class CallProvider(Protocol):
    mode: str

    def start_qualification_call(
        self, lead: Lead, *, knowledge_context: str = ""
    ) -> QualificationOutcome: ...
