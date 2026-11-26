"""Deterministic offline provider. Scenario = last digit of a fictional +1202555010X number."""
import re
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from ...db.models import Lead
from .base import QualificationOutcome

FICTIONAL_PHONE = re.compile(r"\+1202555010(\d)")


def _hot() -> dict:
    return dict(
        reached="yes", ai_disclosure_delivered=True, recording_notice_delivered=True,
        budget_min=Decimal("400000"), budget_max=Decimal("500000"), budget_currency="USD",
        budget_confirmed="yes", areas=["Demo Harbour", "Demo Old Town"],
        property_type="apartment", bedrooms_min=2, timeline="0_3_months",
        financing="cash", purpose="live", is_decision_maker="yes",
        viewing_requested="yes", preferred_slot_text="Saturday morning",
        summary="Fictional buyer: cash, ready within 3 months, wants a viewing.",
    )


SCENARIOS: dict[str, dict] = {
    "1": _hot(),
    "2": dict(
        reached="yes", ai_disclosure_delivered=True, recording_notice_delivered=True,
        budget_min=Decimal("300000"), budget_max=Decimal("450000"), budget_currency="USD",
        budget_confirmed="yes", areas=["Demo Harbour"], property_type="apartment",
        timeline="3_6_months", financing="needs_mortgage", purpose="live",
        is_decision_maker="unknown", viewing_requested="no",
        summary="Fictional buyer: needs a mortgage, 3-6 months.",
    ),
    "3": dict(
        reached="yes", ai_disclosure_delivered=True, recording_notice_delivered=True,
        timeline="12_plus_months", financing="unknown", purpose="invest",
        viewing_requested="no", summary="Fictional buyer: early research, 12+ months.",
    ),
    "4": dict(call_status="no_answer", reached="no"),
    "5": dict(
        reached="yes", ai_disclosure_delivered=True, recording_notice_delivered=True,
        opt_out_requested=True, summary="Fictional lead asked for no further calls.",
    ),
    "6": dict(
        reached="yes", ai_disclosure_delivered=True, recording_notice_delivered=True,
        wrong_number=True, summary="Fictional person answering said this is a wrong number.",
    ),
    # Fixture of a provider bug: a qualified-looking call without the AI disclosure.
    "7": {**_hot(), "ai_disclosure_delivered": False},
}


class FakeCallProvider:
    mode = "fake"

    def start_qualification_call(
        self, lead: Lead, *, knowledge_context: str = ""
    ) -> QualificationOutcome:
        call_id = f"fake-{uuid5(NAMESPACE_URL, f'leadvoice:fake-call:{lead.id}')}"
        match = FICTIONAL_PHONE.fullmatch(lead.phone_e164 or "")
        values = SCENARIOS.get(match.group(1)) if match else None
        if values is None:
            return QualificationOutcome(call_status="failed", provider_call_id=call_id)
        values = dict(values)
        values.setdefault("call_status", "completed")
        values.setdefault("call_language", lead.preferred_language)
        return QualificationOutcome(provider_call_id=call_id, **values)
