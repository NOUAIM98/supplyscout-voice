"""Provider webhooks. Vapi posts the end-of-call report here to resume the workflow.

Order of checks, each failing closed:
1. An HMAC secret must be configured (503 otherwise). ``x-signature`` must equal
   hex(HMAC-SHA256(secret, f"{x-timestamp}.{raw body}")), compared in constant time
   over the raw bytes before any JSON parsing, and ``x-timestamp`` must be within
   ``VAPI_WEBHOOK_MAX_SKEW_SECONDS`` of now (401 otherwise). Nothing is stored before
   this passes.
2. ``end-of-call-report`` and ``status-update`` are acted on; other Vapi events get 200
   and are not stored.
3. One WebhookReceipt per event, enforced by a unique constraint on
   ``f"{call.id}:end-of-call-report"`` or ``f"{call.id}:status-update:{status}"``. A replay
   with the same body hash gets 200 ``duplicate``; the same event id with a different
   hash gets 200 ``conflict`` plus audit ``webhook_payload_conflict`` (field-free), and
   the original data is left unchanged.
4. The call id must match a CallAttempt; otherwise the receipt is kept as
   ``unmatched`` and nothing else changes.
5. The lead row is locked and must still be ``call_in_progress`` with its attempt
   ``in_progress``; otherwise the receipt is ``ignored``. A status-update never changes the
   attempt or lead at all: it is stored (``recorded``, or ``ignored`` once the attempt is
   terminal) so only the end-of-call report finishes the call, whatever order they arrive in.

Bodies over 1 MB (1,000,000 bytes) are rejected with 413 before anything is parsed.

The raw body (it carries the transcript and phone number) is never logged, stored
or put in the audit trail: only its SHA-256 is kept on the receipt.
"""
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..agent.graph import LeadAgent
from ..agent.nodes import SAFETY_FIELD_INVALID, STRUCTURED_OUTPUT_MISSING, AgentDependencies
from ..config import settings
from ..db.base import utc_now
from ..db.models import CallArtifact, CallAttempt, Lead, WebhookReceipt
from ..db.repositories import AuditRepository, CallArtifactRepository, CallAttemptRepository
from ..db.session import get_db
from ..providers.calls import disclosure
from ..providers.calls.base import QualificationOutcome
from ..providers.calls.guard import is_demo_lead
from ..providers.calls.vapi import SAFETY_FIELD_INVALID as SAFETY_FIELD_INVALID_PROBLEM
from ..providers.calls.vapi import STRUCTURED_OUTPUT_MISSING as STRUCTURED_OUTPUT_MISSING_PROBLEM
from ..providers.calls.vapi import InvalidCallReport, parse_end_of_call_report


logger = logging.getLogger(__name__)
router = APIRouter()

MAX_BODY_BYTES = 1_000_000
END_OF_CALL = "end-of-call-report"
STATUS_UPDATE = "status-update"
VAPI_CALL_STATUSES = frozenset(
    {"scheduled", "queued", "ringing", "in-progress", "forwarding", "ended"})
TERMINAL_ATTEMPT_STATUSES = frozenset({"completed", "no_answer", "failed"})
SYNC_PREFIX = "sync_"


class _NoDispatch:
    """The resume path must never place a call; any attempt is a bug."""

    mode = "webhook"

    def start_qualification_call(self, lead: Lead, *, knowledge_context: str = "") -> QualificationOutcome:
        raise RuntimeError("Webhook processing must not dispatch calls")


@router.post("/api/v1/webhooks/vapi")
async def vapi_webhook(request: Request, session: Session = Depends(get_db)) -> dict[str, str]:
    secret = (
        settings.vapi_webhook_hmac_secret.get_secret_value()
        if settings.vapi_webhook_hmac_secret else ""
    )
    if not secret.strip():
        raise HTTPException(status_code=503, detail="Vapi webhook is not configured")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Webhook body too large")
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Webhook body too large")
    if not verify_signature(
        secret, raw, request.headers.get("x-timestamp"), request.headers.get("x-signature"),
        max_skew_seconds=settings.vapi_webhook_max_skew_seconds,
    ):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    return await run_in_threadpool(_process, session, raw)


def timestamp_seconds(value: str) -> float | None:
    """``x-timestamp`` as Unix seconds. Values >= 1e11 are taken as milliseconds
    (1e11 s is the year 5138; 1e11 ms is 1973), so both units are accepted."""
    value = value.strip()
    if not value.isdigit():
        return None
    number = int(value)
    return number / 1000 if number >= 100_000_000_000 else float(number)


def verify_signature(
    secret: str, raw: bytes, timestamp: str | None, signature: str | None,
    *, max_skew_seconds: int, now: float | None = None,
) -> bool:
    if not timestamp or not signature:
        return False
    seconds = timestamp_seconds(timestamp)
    if seconds is None:
        return False
    current = time.time() if now is None else now
    if abs(current - seconds) > max_skew_seconds:
        return False
    expected = hmac.new(
        secret.encode(), timestamp.strip().encode() + b"." + raw, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


def _process(session: Session, raw: bytes) -> dict[str, str]:
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="Webhook body is not JSON") from None
    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, dict):
        raise HTTPException(status_code=400, detail="Webhook body has no message")
    payload_hash = hashlib.sha256(raw).hexdigest()
    if message.get("type") == STATUS_UPDATE:
        return {"status": handle_status_update(session, message, payload_hash)}
    if message.get("type") != END_OF_CALL:
        return {"status": "ignored"}
    try:
        status = handle_end_of_call(session, payload, payload_hash)
    except InvalidCallReport:
        raise HTTPException(status_code=400, detail="End-of-call report has no call id") from None
    return {"status": status}


def handle_end_of_call(
    session: Session, payload: dict, payload_hash: str, *, source: str = "webhook"
) -> str:
    """Shared by the webhook and POST /leads/{id}/sync-call: one dedup key per call
    (``f"{call.id}:end-of-call-report"``), so whichever path comes second is a no-op.
    Must be the caller's first write in ``session``. Raises InvalidCallReport (no id)."""
    report = parse_end_of_call_report(
        payload, structured_output_id=settings.vapi_structured_output_id or "")
    receipt = insert_receipt(
        session, f"{report.provider_call_id}:{END_OF_CALL}", report.provider_call_id,
        payload_hash, source=source,
    )
    if isinstance(receipt, str):
        return receipt
    status = _apply(session, report)
    _finish(session, receipt, status, source)
    return status


def handle_status_update(session: Session, message: dict, payload_hash: str) -> str:
    call = message.get("call")
    call_id = call.get("id") if isinstance(call, dict) else None
    status = message.get("status")
    if not isinstance(call_id, str) or not call_id.strip():
        raise HTTPException(status_code=400, detail="Status update has no call id")
    if status not in VAPI_CALL_STATUSES:
        return "ignored"
    receipt = insert_receipt(
        session, f"{call_id}:{STATUS_UPDATE}:{status}", call_id, payload_hash)
    if isinstance(receipt, str):
        return receipt
    result = _apply_status_update(session, call_id, status)
    _finish(session, receipt, result, "webhook")
    return result


def insert_receipt(
    session: Session, event_id: str, call_id: str, payload_hash: str, *, source: str = "webhook"
) -> WebhookReceipt | str:
    """Insert the receipt (the request's first write) or explain why not.

    Returns ``"duplicate"`` for the same event with the same body hash (or when either
    side came from sync-call, whose hash is of the fetched call, not the raw body), and
    ``"conflict"`` for the same event with a different body: audited, never applied.
    """
    event_id, call_id = event_id[:150], call_id[:100]
    receipt = WebhookReceipt(
        id=str(uuid4()), provider="vapi", provider_event_id=event_id,
        provider_call_id=call_id, payload_hash=payload_hash, status="received",
    )
    session.add(receipt)
    try:
        # A duplicate (replay, or a concurrent delivery that committed first) can roll
        # the whole session back because nothing else was written yet.
        session.flush()
        return receipt
    except IntegrityError:
        session.rollback()
    existing = session.scalar(select(WebhookReceipt).where(
        WebhookReceipt.provider == "vapi", WebhookReceipt.provider_event_id == event_id))
    if (
        existing is None or existing.payload_hash == payload_hash or source != "webhook"
        or existing.status.startswith(SYNC_PREFIX)
    ):
        logger.info("Vapi webhook duplicate ignored")
        return "duplicate"
    attempt = CallAttemptRepository(session).for_provider_call(call_id)
    if attempt is not None:
        _lock_lead(session, attempt.lead_id)
        AuditRepository(session).record(
            attempt.lead_id, "webhook_payload_conflict", {"event": event_id.split(":", 1)[1]})
        session.flush()
    logger.warning("Vapi webhook payload conflict: same event, different body; not applied")
    return "conflict"


def _finish(session: Session, receipt: WebhookReceipt, status: str, source: str) -> None:
    receipt.status = f"{SYNC_PREFIX}{status}" if source != "webhook" else status
    receipt.processed_at = utc_now()
    session.flush()
    logger.info("Vapi webhook handled status=%s", status)


def _lock_lead(session: Session, lead_id: str) -> Lead | None:
    return session.scalar(
        select(Lead).where(Lead.id == lead_id).with_for_update()
        .execution_options(populate_existing=True)
    )


def _apply_status_update(session: Session, call_id: str, status: str) -> str:
    """Record-only: a status-update never changes the attempt or the lead, so the final
    state is the same whether it arrives before or after the end-of-call report, and a
    late ``in-progress`` can never regress a finished attempt."""
    attempt = CallAttemptRepository(session).for_provider_call(call_id)
    if attempt is None:
        return "unmatched"
    lead = _lock_lead(session, attempt.lead_id)
    attempt = session.scalar(
        select(CallAttempt).where(CallAttempt.id == attempt.id)
        .execution_options(populate_existing=True)
    )
    if lead is None or is_demo_lead(session, lead) or attempt.status in TERMINAL_ATTEMPT_STATUSES:
        return "ignored"
    return "recorded"


ATTACH_WINDOW = timedelta(minutes=30)


def _attach_dispatch_unknown(session: Session, report) -> CallAttempt | None:
    """Give an unknown call id to the one attempt whose create-call outcome was unknown.

    Runs after the rows of every lead with this number are locked (see ``_apply``).
    Exactly one candidate is required: same customer number, our phone number id, no
    provider call id yet, created within ATTACH_WINDOW. Zero or several → no attach.
    """
    if not report.customer_number or not settings.vapi_phone_number_id:
        return None
    if report.phone_number_id != settings.vapi_phone_number_id:
        return None
    cutoff = utc_now() - ATTACH_WINDOW
    candidates = [
        attempt for attempt in session.scalars(
            select(CallAttempt).join(Lead, Lead.id == CallAttempt.lead_id).where(
                Lead.phone_e164 == report.customer_number,
                CallAttempt.status == "dispatch_unknown",
                CallAttempt.provider_call_id.is_(None),
            ).execution_options(populate_existing=True)
        )
        if _aware(attempt.created_at) >= cutoff
    ]
    if len(candidates) != 1:
        return None
    attempt = candidates[0]
    attempt.provider_call_id = report.provider_call_id[:100]
    attempt.status = "in_progress"
    AuditRepository(session).record(attempt.lead_id, "call_dispatch_attached")
    return attempt


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _apply(session: Session, report) -> str:
    attempt = CallAttemptRepository(session).for_provider_call(report.provider_call_id)
    if attempt is None and report.customer_number:
        # The dispatch that created this call may still be committing (it holds the
        # lead row lock across the Vapi request). Wait on the locks of every lead with
        # this number, then look again with a fresh snapshot.
        session.scalars(
            select(Lead.id).where(Lead.phone_e164 == report.customer_number)
            .order_by(Lead.id).with_for_update()
        ).all()
        attempt = CallAttemptRepository(session).for_provider_call(report.provider_call_id)
    if attempt is None:
        attempt = _attach_dispatch_unknown(session, report)
    if attempt is None:
        return "unmatched"
    lead = _lock_lead(session, attempt.lead_id)
    attempt = session.scalar(
        select(CallAttempt).where(CallAttempt.id == attempt.id)
        .execution_options(populate_existing=True)
    )
    if (
        lead is None or is_demo_lead(session, lead)
        or lead.status != "call_in_progress" or attempt.status != "in_progress"
    ):
        return "ignored"
    agent = LeadAgent(AgentDependencies(session=session, provider=_NoDispatch()))
    if report.coerced_fields:
        # Field names only: the rejected values may be free text from the call.
        AuditRepository(session).record(
            lead.id, "structured_output_field_coerced", {"fields": list(report.coerced_fields)})
    call_result = {
        STRUCTURED_OUTPUT_MISSING_PROBLEM: STRUCTURED_OUTPUT_MISSING,
        SAFETY_FIELD_INVALID_PROBLEM: SAFETY_FIELD_INVALID,
    }.get(report.problem, report.outcome)
    if isinstance(call_result, QualificationOutcome) and call_result.call_status == "completed":
        # Only the transcript decides; the structured output cannot report these.
        call_result.ai_disclosure_delivered, call_result.recording_notice_delivered = (
            disclosure.detect(report.messages, lead.preferred_language))
    agent.run(LeadAgent.resume_state(lead.id, call_result, report.ended_reason))
    # Same transaction as the result: both commit or neither does.
    CallArtifactRepository(session).add(CallArtifact(
        id=str(uuid4()), call_attempt_id=attempt.id, ended_reason=report.ended_reason,
        started_at=report.started_at, ended_at=report.ended_at,
        duration_seconds=(
            max(0, round((report.ended_at - report.started_at).total_seconds()))
            if report.started_at and report.ended_at else None
        ),
        cost_usd=report.cost_usd, transcript=report.transcript,
        recording_url=report.recording_url, disclosure_version=disclosure.DISCLOSURE_VERSION,
    ))
    logger.info("Vapi call result applied lead_id=%s lead_status=%s", lead.id, lead.status)
    return "processed"
