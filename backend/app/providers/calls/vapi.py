"""Vapi adapter: places the outbound call and parses the end-of-call report.

Vapi calls are asynchronous. ``start_qualification_call`` only creates the call and
returns a pending outcome carrying Vapi's call id; the result arrives later on the
signed webhook (``POST /api/v1/webhooks/vapi``) and resumes the workflow.

Nothing here logs request or response bodies: they carry the lead's phone number,
first name and, on the way back, the transcript.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from urllib.parse import quote

import httpx
from pydantic import ValidationError

from sqlalchemy.orm import object_session

from ...db.models import Agency, Lead
from . import disclosure
from .base import DispatchOutcomeUnknown, QualificationOutcome
from .vapi_schema import QualificationExtraction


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

_NOT_SENT = (
    httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol,
    httpx.ProxyError, httpx.LocalProtocolError,
)


class VapiError(RuntimeError):
    """Vapi refused or returned an unusable response. Message never echoes payloads.

    ``code`` is a short fixed reason safe for the audit trail: ``not_sent``, ``http_4xx``,
    ``http_5xx``, ``invalid_response`` or ``missing_id``.
    """

    def __init__(self, message: str, code: str = "error") -> None:
        super().__init__(message)
        self.code = code


def _http_code(status: int) -> str:
    return "http_5xx" if status >= 500 else "http_4xx"


class InvalidCallReport(ValueError):
    """The end-of-call report cannot be turned into an outcome without guessing."""


# Why a connected call produced no outcome (``EndOfCallReport.problem``).
STRUCTURED_OUTPUT_MISSING = "structured_output_missing"  # id absent or result null
RESULT_INVALID = "result_invalid"  # present but not a JSON object
# opt_out_requested / wrong_number malformed: no safe default exists (False could call
# someone who asked to stop), so the whole result goes to human review instead.
SAFETY_FIELD_INVALID = "safety_field_invalid"
SAFETY_FIELDS = frozenset({"opt_out_requested", "wrong_number"})


@dataclass(frozen=True)
class EndOfCallReport:
    provider_call_id: str
    outcome: QualificationOutcome | None  # None: see ``problem``
    problem: str | None = None
    messages: tuple = ()  # artifact.messages, for the deterministic disclosure check
    # Stored in call_artifacts only; never logged or audited.
    ended_reason: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    cost_usd: Decimal | None = None
    transcript: str | None = None
    recording_url: str | None = None
    customer_number: str | None = None
    phone_number_id: str | None = None
    # Structured-output field NAMES whose value was out of enum or the wrong type and was
    # replaced by the field's unknown/None default. Values are never kept.
    coerced_fields: tuple[str, ...] = ()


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
        try:
            response = self._client.post(
                f"{self._base_url}/call",
                json=self.call_request(lead, knowledge_context=knowledge_context),
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        except _NOT_SENT:
            # Failed before the request left this process: no call can exist.
            raise VapiError("Could not reach Vapi", "not_sent") from None
        except httpx.TransportError:
            # Sent, but no usable answer (read timeout, dropped connection): a real call
            # may exist. Caller marks the attempt dispatch_unknown instead of failed.
            raise DispatchOutcomeUnknown("Vapi call creation outcome unknown") from None
        if response.status_code not in (200, 201):
            raise VapiError(f"Vapi call creation failed with HTTP {response.status_code}",
                            _http_code(response.status_code))
        try:
            body = response.json()
        except ValueError:
            raise VapiError("Vapi call creation returned a non-JSON body", "invalid_response") from None
        call_id = body.get("id") if isinstance(body, dict) else None
        if not isinstance(call_id, str) or not call_id.strip():
            raise VapiError("Vapi call creation returned no call id", "missing_id")
        return QualificationOutcome(call_status=PENDING_STATUS, provider_call_id=call_id)

    def get_call(self, call_id: str) -> dict:
        """``GET /call/{id}`` for reconciliation. Raises VapiError on any failure."""
        try:
            response = self._client.get(
                f"{self._base_url}/call/{quote(call_id, safe='')}",
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        except httpx.TransportError:
            raise VapiError("Could not fetch the Vapi call", "not_sent") from None
        if response.status_code != 200:
            raise VapiError(f"Vapi call fetch failed with HTTP {response.status_code}",
                            _http_code(response.status_code))
        try:
            body = response.json()
        except ValueError:
            raise VapiError("Vapi call fetch returned a non-JSON body", "invalid_response") from None
        if not isinstance(body, dict) or body.get("id") != call_id:
            raise VapiError("Vapi call fetch returned a different call", "invalid_response")
        return body

    def call_request(self, lead: Lead, *, knowledge_context: str = "") -> dict:
        first_name = (lead.full_name or "").strip().split(" ")[0]
        agency_name = _agency_name(lead)
        return {
            "assistantId": self._assistant_id,
            "phoneNumberId": self._phone_number_id,
            "customer": {"number": lead.phone_e164},
            "assistantOverrides": {
                # Versioned disclosure line; checked word for word after the call.
                "firstMessage": disclosure.first_message(
                    lead.preferred_language, first_name=first_name,
                    listing_ref=lead.source_ref or "", agency_name=agency_name,
                ),
                "variableValues": {
                    "lead_first_name": first_name,
                    "agency_name": agency_name,
                    "preferred_language": lead.preferred_language,
                    "listing_ref": lead.source_ref or "",
                    "listing_price_min": _plain(lead.listing_price_min),
                    "listing_price_max": _plain(lead.listing_price_max),
                    "listing_currency": lead.currency or "",
                    "knowledge_context": knowledge_context,
                },
            },
        }


def _agency_name(lead: Lead) -> str:
    session = object_session(lead)
    agency = session.get(Agency, lead.agency_id) if session is not None else None
    return agency.name if agency is not None else ""


def parse_end_of_call_report(payload: object, *, structured_output_id: str) -> EndOfCallReport:
    """Map a Vapi ``end-of-call-report`` to a provider-neutral outcome.

    Raises InvalidCallReport only when the call id itself is missing (nothing to match).
    The qualification is read from
    ``message.artifact.structuredOutputs[structured_output_id].result`` only.
    """
    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, dict) or message.get("type") != "end-of-call-report":
        raise InvalidCallReport("not an end-of-call report")
    call = message.get("call")
    call_id = call.get("id") if isinstance(call, dict) else None
    if not isinstance(call_id, str) or not call_id.strip():
        raise InvalidCallReport("end-of-call report has no call id")
    outcome, problem, coerced = _outcome(call_id, message, structured_output_id)
    customer = call.get("customer")
    number = customer.get("number") if isinstance(customer, dict) else None
    phone_number_id = call.get("phoneNumberId")
    return EndOfCallReport(
        provider_call_id=call_id, outcome=outcome, problem=problem,
        messages=tuple(_artifact(message).get("messages") or ()),
        ended_reason=_text(message.get("endedReason"), 100),
        started_at=_timestamp(message.get("startedAt")),
        ended_at=_timestamp(message.get("endedAt")),
        cost_usd=_cost(message.get("cost")),
        transcript=_text(_artifact(message).get("transcript"), 200_000),
        recording_url=_recording_url(_artifact(message).get("recordingUrl")),
        customer_number=number if isinstance(number, str) else None,
        phone_number_id=phone_number_id if isinstance(phone_number_id, str) else None,
        coerced_fields=coerced,
    )


def coerce_result(result: dict) -> tuple[QualificationExtraction, tuple[str, ...]]:
    """Validate each field on its own (spec 3.4): a value outside its enum, of the wrong
    type or out of range becomes that field's default ("unknown", None, False or []),
    and only its name is reported. Every other field is kept exactly as validated."""
    kept, coerced = {}, []
    for name in QualificationExtraction.model_fields:
        if name not in result:
            continue
        try:
            QualificationExtraction.model_validate({name: result[name]})
        except ValidationError:
            coerced.append(name)
        else:
            kept[name] = result[name]
    return QualificationExtraction.model_validate(kept), tuple(sorted(coerced))


def _outcome(
    call_id: str, message: dict, structured_output_id: str
) -> tuple[QualificationOutcome | None, str | None, tuple[str, ...]]:
    reason = message.get("endedReason")
    if reason in NO_ANSWER_REASONS:
        return (QualificationOutcome(call_status="no_answer", provider_call_id=call_id,
                                     reached="no"), None, ())
    if reason not in COMPLETED_REASONS:
        return QualificationOutcome(call_status="failed", provider_call_id=call_id), None, ()
    outputs = _artifact(message).get("structuredOutputs")
    entry = outputs.get(structured_output_id) if isinstance(outputs, dict) else None
    result = entry.get("result") if isinstance(entry, dict) else None
    if result is None:
        # Connected, but extraction did not run or failed: a human must look at it.
        return None, STRUCTURED_OUTPUT_MISSING, ()
    if not isinstance(result, dict):
        return None, RESULT_INVALID, ()
    data, coerced = coerce_result(result)
    if SAFETY_FIELDS.intersection(coerced):
        return None, SAFETY_FIELD_INVALID, coerced
    values = data.model_dump(exclude={"budget_min", "budget_max"})
    values["areas"] = [area.strip() for area in data.areas if area.strip()]
    for name in ("budget_min", "budget_max"):
        amount = getattr(data, name)
        values[name] = None if amount is None else Decimal(str(amount))
    return (QualificationOutcome(call_status="completed", provider_call_id=call_id, **values),
            None, coerced)


def report_from_call(call: dict) -> dict:
    """Wrap a ``GET /call/{id}`` Call object in the end-of-call-report shape, so sync-call
    goes through exactly the same parser as the webhook."""
    return {"message": {
        "type": "end-of-call-report",
        "endedReason": call.get("endedReason"),
        "startedAt": call.get("startedAt"),
        "endedAt": call.get("endedAt"),
        "cost": call.get("cost"),
        "call": call,
        "artifact": call.get("artifact") if isinstance(call.get("artifact"), dict) else {},
    }}


def _text(value: object, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) and value.strip() else None


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _cost(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0 or amount >= 1_000_000:
        return None
    return amount.quantize(Decimal("0.0001"))


def _recording_url(value: object) -> str | None:
    # A query string means a signed/presigned link: temporary and a credential. Never keep it.
    if not isinstance(value, str) or not value.startswith("https://") or "?" in value:
        return None
    return value[:500]


def _artifact(message: dict) -> dict:
    artifact = message.get("artifact")
    return artifact if isinstance(artifact, dict) else {}


def _plain(value: Decimal | None) -> str:
    return "" if value is None else format(value, "f")
