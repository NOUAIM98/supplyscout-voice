"""Provider webhooks. Vapi posts the end-of-call report here to resume the workflow.

Order of checks, each failing closed:
1. A webhook secret must be configured (503 otherwise) and match ``x-vapi-secret``
   in constant time (401 otherwise). Nothing is stored before this passes.
2. Only ``end-of-call-report`` messages are acted on; other Vapi events get 200 and
   are not stored.
3. One WebhookReceipt per (provider, call id + event type), enforced by a unique
   constraint: a replay or a concurrent duplicate gets 200 and does nothing.
4. The call id must match a CallAttempt; otherwise the receipt is kept as
   ``unmatched`` and nothing else changes.
5. The lead row is locked and must still be ``call_in_progress`` with its attempt
   ``in_progress``; otherwise the receipt is ``ignored``.

The raw body (it carries the transcript and phone number) is never logged, stored
or put in the audit trail: only its SHA-256 is kept on the receipt.
"""
import hashlib
import hmac
import json
import logging
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..agent.graph import LeadAgent
from ..agent.nodes import AgentDependencies
from ..config import settings
from ..db.base import utc_now
from ..db.models import CallAttempt, Lead, WebhookReceipt
from ..db.repositories import CallAttemptRepository
from ..db.session import get_db
from ..providers.calls.base import QualificationOutcome
from ..providers.calls.guard import is_demo_lead
from ..providers.calls.vapi import InvalidCallReport, parse_end_of_call_report


logger = logging.getLogger(__name__)
router = APIRouter()

MAX_BODY_BYTES = 2 * 1024 * 1024
END_OF_CALL = "end-of-call-report"


class _NoDispatch:
    """The resume path must never place a call; any attempt is a bug."""

    mode = "webhook"

    def start_qualification_call(self, lead: Lead, *, knowledge_context: str = "") -> QualificationOutcome:
        raise RuntimeError("Webhook processing must not dispatch calls")


@router.post("/api/v1/webhooks/vapi")
async def vapi_webhook(request: Request, session: Session = Depends(get_db)) -> dict[str, str]:
    secret = settings.vapi_webhook_secret.get_secret_value() if settings.vapi_webhook_secret else ""
    if not secret.strip():
        raise HTTPException(status_code=503, detail="Vapi webhook is not configured")
    provided = request.headers.get("x-vapi-secret", "")
    if not hmac.compare_digest(provided.encode(), secret.encode()):
        raise HTTPException(status_code=401, detail="Invalid webhook secret")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Webhook body too large")
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Webhook body too large")
    return await run_in_threadpool(_process, session, raw)


def _process(session: Session, raw: bytes) -> dict[str, str]:
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="Webhook body is not JSON") from None
    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, dict):
        raise HTTPException(status_code=400, detail="Webhook body has no message")
    if message.get("type") != END_OF_CALL:
        return {"status": "ignored"}
    try:
        report = parse_end_of_call_report(payload)
    except InvalidCallReport:
        raise HTTPException(status_code=400, detail="End-of-call report has no call id") from None

    receipt = WebhookReceipt(
        id=str(uuid4()), provider="vapi",
        provider_event_id=f"{report.provider_call_id}:{END_OF_CALL}"[:150],
        provider_call_id=report.provider_call_id[:100],
        payload_hash=hashlib.sha256(raw).hexdigest(), status="received",
    )
    session.add(receipt)
    try:
        # The receipt is this request's first write, so a duplicate (replay, or a
        # concurrent delivery that committed first) can roll the whole session back.
        session.flush()
    except IntegrityError:
        session.rollback()
        logger.info("Vapi webhook duplicate ignored")
        return {"status": "duplicate"}

    receipt.status = _apply(session, report)
    receipt.processed_at = utc_now()
    session.flush()
    logger.info("Vapi webhook handled status=%s", receipt.status)
    return {"status": receipt.status}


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
        return "unmatched"
    lead = session.scalar(
        select(Lead).where(Lead.id == attempt.lead_id).with_for_update()
        .execution_options(populate_existing=True)
    )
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
    agent.run(LeadAgent.resume_state(lead.id, report.outcome))
    logger.info("Vapi call result applied lead_id=%s lead_status=%s", lead.id, lead.status)
    return "processed"
