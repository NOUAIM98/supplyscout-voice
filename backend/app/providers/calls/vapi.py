"""Vapi adapter: places the outbound call and parses the end-of-call report.

Vapi calls are asynchronous. ``start_qualification_call`` only creates the call and
returns a pending outcome carrying Vapi's call id; the result arrives later on the
signed webhook (``POST /api/v1/webhooks/vapi``) and resumes the workflow.

Nothing here logs request or response bodies: they carry the lead's phone number,
first name and, on the way back, the transcript.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import httpx

from ...db.models import Lead
from .base import QualificationOutcome


PENDING_STATUS = "queued"

# Vapi ``endedReason`` values that mean the lead was never reached. Anything not in
# NO_ANSWER_REASONS or COMPLETED_REASONS is treated as a failed call (fail closed).
NO_ANSWER_REASONS = frozenset({
    "customer-did-not-answer", "customer-busy", "voicemail",
    "twilio-reported-customer-misdialed", "vonage-rejected",
})
COMPLETED_REASONS = frozenset({
    "customer-ended-call", "assistant-ended-call", "assistant-said-end-call-phrase",
    "assistant-ended-call-after-message-spoken", "assistant-ended-call-with-hangup-task",
    "assistant-forwarded-call", "silence-timed-out", "exceeded-max-duration",
})

# Keys the assistant's structured-data plan must produce (docs/VAPI_ASSISTANT.md).
ENUM_FIELDS = (
    "reached", "budget_confirmed", "property_type", "timeline", "financing", "purpose",
    "is_decision_maker", "viewing_requested",
)
BOOL_FIELDS = (
    "ai_disclosure_delivered", "recording_notice_delivered", "opt_out_requested",
    "wrong_number",
)
SUMMARY_MAX_CHARS = 1000


class VapiError(RuntimeError):
    """Vapi refused or returned an unusable response. Message never echoes payloads."""


class InvalidCallReport(ValueError):
    """The end-of-call report cannot be turned into an outcome without guessing."""


@dataclass(frozen=True)
class EndOfCallReport:
    provider_call_id: str
    outcome: QualificationOutcome | None  # None: report present but unusable
    customer_number: str | None = None
    phone_number_id: str | None = None


class VapiCallProvider:
    mode = "vapi"

    def __init__(
        self, *, api_key: str, assistant_id: str, phone_number_id: str,
        base_url: str = "https://api.vapi.ai", timeout: float = 10.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._api_key = api_key
        self._assistant_id = assistant_id
        self._phone_number_id = phone_number_id
        self._base_url = base_url.rstrip("/")
        # Redirects are never followed: the bearer token must not leave base_url.
        self._client = client or httpx.Client(timeout=timeout, follow_redirects=False)

    def start_qualification_call(
        self, lead: Lead, *, knowledge_context: str = ""
    ) -> QualificationOutcome:
        response = self._client.post(
            f"{self._base_url}/call",
            json=self.call_request(lead, knowledge_context=knowledge_context),
            headers={"Authorization": f"Bearer {self._api_key}"},
        )
        if response.status_code not in (200, 201):
            raise VapiError(f"Vapi call creation failed with HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise VapiError("Vapi call creation returned a non-JSON body") from None
        call_id = body.get("id") if isinstance(body, dict) else None
        if not isinstance(call_id, str) or not call_id.strip():
            raise VapiError("Vapi call creation returned no call id")
        return QualificationOutcome(call_status=PENDING_STATUS, provider_call_id=call_id)

    def call_request(self, lead: Lead, *, knowledge_context: str = "") -> dict:
        first_name = (lead.full_name or "").strip().split(" ")[0]
        return {
            "assistantId": self._assistant_id,
            "phoneNumberId": self._phone_number_id,
            "customer": {"number": lead.phone_e164},
            "assistantOverrides": {"variableValues": {
                "lead_first_name": first_name,
                "preferred_language": lead.preferred_language,
                "listing_ref": lead.source_ref or "",
                "listing_price_min": _plain(lead.listing_price_min),
                "listing_price_max": _plain(lead.listing_price_max),
                "listing_currency": lead.currency or "",
                "knowledge_context": knowledge_context,
            }},
            # Echoed back on webhooks; only the opaque lead id, never contact data.
            "metadata": {"lead_id": lead.id, "call_type": "qualification"},
        }


def parse_end_of_call_report(payload: object) -> EndOfCallReport:
    """Map a Vapi ``end-of-call-report`` to a provider-neutral outcome.

    Raises InvalidCallReport only when the call id itself is missing (nothing to match).
    A report with a call id but unusable data returns ``outcome=None``.
    """
    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, dict) or message.get("type") != "end-of-call-report":
        raise InvalidCallReport("not an end-of-call report")
    call = message.get("call")
    call_id = call.get("id") if isinstance(call, dict) else None
    if not isinstance(call_id, str) or not call_id.strip():
        raise InvalidCallReport("end-of-call report has no call id")
    try:
        outcome = _outcome(call_id, message)
    except InvalidCallReport:
        outcome = None
    customer = call.get("customer")
    number = customer.get("number") if isinstance(customer, dict) else None
    phone_number_id = call.get("phoneNumberId")
    return EndOfCallReport(
        provider_call_id=call_id, outcome=outcome,
        customer_number=number if isinstance(number, str) else None,
        phone_number_id=phone_number_id if isinstance(phone_number_id, str) else None,
    )


def _outcome(call_id: str, message: dict) -> QualificationOutcome:
    reason = message.get("endedReason")
    if reason in NO_ANSWER_REASONS:
        return QualificationOutcome(call_status="no_answer", provider_call_id=call_id, reached="no")
    if reason not in COMPLETED_REASONS:
        return QualificationOutcome(call_status="failed", provider_call_id=call_id)
    analysis = message.get("analysis")
    data = analysis.get("structuredData") if isinstance(analysis, dict) else None
    if not isinstance(data, dict):
        # A connected call without extracted data cannot be scored honestly.
        raise InvalidCallReport("completed call has no structured data")
    values: dict = {}
    for name in ENUM_FIELDS:
        if name in data and data[name] is not None:
            values[name] = _string(data[name])
    for name in BOOL_FIELDS:
        if name in data and data[name] is not None:
            if not isinstance(data[name], bool):
                raise InvalidCallReport("boolean field has the wrong type")
            values[name] = data[name]
    for name in ("budget_min", "budget_max"):
        values[name] = _decimal(data.get(name))
    values["bedrooms_min"] = _int(data.get("bedrooms_min"))
    areas = data.get("areas", [])
    if areas is None:
        areas = []
    if not isinstance(areas, list) or not all(isinstance(a, str) for a in areas):
        raise InvalidCallReport("areas must be a list of strings")
    values["areas"] = [a.strip() for a in areas if a.strip()]
    for name in ("budget_currency", "preferred_slot_text", "call_language"):
        if data.get(name) is not None:
            values[name] = _string(data[name])
    summary = analysis.get("summary")
    if isinstance(summary, str) and summary.strip():
        values["summary"] = summary.strip()[:SUMMARY_MAX_CHARS]
    return QualificationOutcome(call_status="completed", provider_call_id=call_id, **values)


def _string(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidCallReport("text field has the wrong type")
    return value.strip()


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise InvalidCallReport("amount has the wrong type")
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise InvalidCallReport("amount is not a number") from None
    if not amount.is_finite() or amount < 0:
        raise InvalidCallReport("amount is out of range")
    return amount


def _int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 50:
        raise InvalidCallReport("bedrooms is out of range")
    return value


def _plain(value: Decimal | None) -> str:
    return "" if value is None else format(value, "f")
