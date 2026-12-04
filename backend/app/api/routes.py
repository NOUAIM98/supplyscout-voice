import hashlib
import json
from collections import defaultdict, deque
from datetime import timedelta, timezone
from threading import Lock
from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agent.graph import LeadAgent
from ..agent.nodes import AgentDependencies, idempotency_key
from ..agent.state import LeadAgentState
from ..config import settings
from ..db.base import utc_now
from ..db.models import Agency, Lead, QualificationResult, Viewing
from ..db.repositories import AgencyRepository, AuditRepository, CallArtifactRepository
from ..db.repositories import CallAttemptRepository
from ..db.repositories import LeadRepository, QualificationRepository, ViewingRepository
from ..db.session import get_db
from ..providers.calls.factory import create_call_provider
from ..providers.calls.fake import FakeCallProvider
from ..providers.calls.guard import is_demo_lead, mask_phone
from ..providers.calls.vapi import VapiError, report_from_call
from .webhooks import handle_end_of_call
from ..schemas.leads import DemoLeadCreate, LeadCreate, LeadRead, QualificationRead, ViewingRead


router = APIRouter()
provider = create_call_provider(settings)
_demo_create_attempts: dict[str, deque[float]] = defaultdict(deque)
_demo_create_lock = Lock()

DEMO_CONSENT_VERSION = "demo-consent-v1"


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/api/v1/runtime")
def get_runtime() -> dict[str, str | bool]:
    return {
        "call_provider_mode": settings.call_provider_mode,
        "live_calls_enabled": settings.live_calls_enabled,
    }


@router.post("/api/v1/leads", response_model=LeadRead, status_code=status.HTTP_201_CREATED)
def create_lead(payload: LeadCreate, session: Session = Depends(get_db)) -> LeadRead:
    if settings.portfolio_demo_only:
        raise HTTPException(status_code=403, detail="Only the isolated fictional demo API is enabled")
    if AgencyRepository(session).get(payload.agency_id) is None:
        raise HTTPException(status_code=404, detail="Agency not found")
    lead = LeadRepository(session).add(Lead(
        id=str(uuid4()), status="lead_received", knowledge_chunk_ids=[],
        **payload.model_dump(),
    ))
    AuditRepository(session).record(lead.id, "lead_received", {"source": lead.source})
    session.flush()
    return _lead_response(lead)


@router.post("/api/v1/demo/leads", response_model=LeadRead, status_code=status.HTTP_201_CREATED)
def create_demo_lead(
    payload: DemoLeadCreate, request: Request, session: Session = Depends(get_db)
) -> LeadRead:
    _enforce_demo_create_rate_limit(request)
    agency = _demo_agency(session)
    now = utc_now()
    lead = LeadRepository(session).add(Lead(
        id=str(uuid4()), agency_id=agency.id, country_code=agency.country_code,
        source="demo", status="lead_received", knowledge_chunk_ids=[],
        consent_text_version=DEMO_CONSENT_VERSION if payload.consent_given else None,
        consent_captured_at=now if payload.consent_given else None,
        consent_source="demo_form" if payload.consent_given else None,
        **payload.model_dump(),
    ))
    audit = AuditRepository(session)
    audit.record(lead.id, "lead_received", {"source": "demo"})
    audit.record(lead.id, "demo_lead_created")
    session.flush()
    return _lead_response(lead)


@router.get("/api/v1/leads/{lead_id}", response_model=LeadRead)
def get_lead(lead_id: str, agency_id: str | None = None, session: Session = Depends(get_db)) -> LeadRead:
    return _lead_response(_get_lead(session, lead_id, agency_id))


@router.post("/api/v1/leads/{lead_id}/start-qualification")
def start_qualification(
    lead_id: str, agency_id: str | None = None, session: Session = Depends(get_db)
) -> LeadAgentState:
    lead = _get_lead(session, lead_id, agency_id)
    # Hold the lead row for the whole dispatch: a concurrent trigger waits and then sees
    # the new status, and a fast webhook for this call waits until the attempt is visible.
    lead = session.scalar(
        select(Lead).where(Lead.id == lead.id).with_for_update()
        .execution_options(populate_existing=True)
    )
    state = _workflow_state(session, lead)
    if state["workflow_status"] != "lead_received":
        # Second trigger is a no-op: no new attempt, no new result (retries are Phase 3).
        return state
    try:
        result = _agent(session, lead).run(state)
    except ValueError:
        # Retrieval misconfiguration (e.g. fake RAG in production): fail before any call.
        raise HTTPException(status_code=503, detail="RAG configuration is not ready") from None
    session.flush()
    return {**_workflow_state(session, lead), "errors": result.get("errors", [])}


SYNC_MIN_AGE = timedelta(minutes=15)
SYNCABLE_ATTEMPT_STATUSES = frozenset({"queued", "in_progress", "dispatch_unknown"})


@router.post("/api/v1/leads/{lead_id}/sync-call")
def sync_call(lead_id: str, agency_id: str | None = None, session: Session = Depends(get_db)) -> dict:
    """Reconcile a call whose end-of-call report never arrived (Vapi sends it once by
    default). Same processing and dedup key as the webhook; a later webhook is a no-op."""
    lead = _get_lead(session, lead_id, agency_id)
    if settings.call_provider_mode != "vapi" or not hasattr(provider, "get_call") or (
        is_demo_lead(session, lead)
    ):
        _conflict("fake_mode", "Call sync is only available for Vapi calls")
    attempt = CallAttemptRepository(session).for_operation(idempotency_key(lead.id))
    if attempt is None or attempt.status not in SYNCABLE_ATTEMPT_STATUSES:
        _conflict("no_call_in_progress", "No call is waiting for a result")
    if not attempt.provider_call_id:
        # The create-call outcome is unknown and Vapi never told us an id: nothing to
        # fetch. Resolving these needs the Phase 3 sweep (list calls by number and time).
        _conflict("dispatch_unknown_without_call_id", "The call id is unknown; Phase 3 sweep")
    created = attempt.created_at if attempt.created_at.tzinfo else attempt.created_at.replace(
        tzinfo=timezone.utc)
    if utc_now() - created < SYNC_MIN_AGE:
        _conflict("too_early", "Wait 15 minutes after dispatch before syncing")
    try:
        call = provider.get_call(attempt.provider_call_id)
    except VapiError:
        raise HTTPException(status_code=502, detail="Could not fetch the call from Vapi") from None
    if call.get("status") != "ended":
        _conflict("call_not_ended", "The call has not ended yet")
    raw = json.dumps(call, sort_keys=True, default=str).encode()
    status_ = handle_end_of_call(
        session, report_from_call(call), hashlib.sha256(raw).hexdigest(), source="sync")
    session.flush()
    return {"status": status_, "workflow": _workflow_state(session, lead)}


def _conflict(reason: str, message: str) -> None:
    raise HTTPException(status_code=409, detail={"reason": reason, "message": message})


@router.get("/api/v1/leads/{lead_id}/workflow")
def get_workflow(lead_id: str, agency_id: str | None = None, session: Session = Depends(get_db)) -> LeadAgentState:
    return _workflow_state(session, _get_lead(session, lead_id, agency_id))


@router.get("/api/v1/leads/{lead_id}/activity")
def get_activity(lead_id: str, agency_id: str | None = None, session: Session = Depends(get_db)) -> list[dict]:
    _get_lead(session, lead_id, agency_id)
    # Event types and timestamps only: payloads never leave the server.
    return [
        {"id": event.id, "event_type": event.event_type, "created_at": event.created_at}
        for event in AuditRepository(session).list_for_lead(lead_id)
    ]


@router.get("/api/v1/leads/{lead_id}/call-attempts")
def get_call_attempts(lead_id: str, agency_id: str | None = None, session: Session = Depends(get_db)) -> list[dict]:
    _get_lead(session, lead_id, agency_id)
    return [
        {"id": a.id, "call_type": a.call_type, "attempt_number": a.attempt_number,
         "status": a.status, "provider_call_id": a.provider_call_id}
        for a in CallAttemptRepository(session).list_for_lead(lead_id)
    ]


@router.get("/api/v1/leads/{lead_id}/call-artifact")
def get_call_artifact(lead_id: str, agency_id: str | None = None, session: Session = Depends(get_db)) -> dict:
    _get_lead(session, lead_id, agency_id)
    artifact = CallArtifactRepository(session).for_lead(lead_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Call artifact not available")
    return {
        "call_attempt_id": artifact.call_attempt_id, "ended_reason": artifact.ended_reason,
        "started_at": artifact.started_at, "ended_at": artifact.ended_at,
        "duration_seconds": artifact.duration_seconds,
        "cost_usd": None if artifact.cost_usd is None else str(artifact.cost_usd),
        "transcript": artifact.transcript, "recording_url": artifact.recording_url,
        "disclosure_version": artifact.disclosure_version, "created_at": artifact.created_at,
    }


@router.get("/api/v1/leads/{lead_id}/qualification", response_model=QualificationRead)
def get_qualification(lead_id: str, agency_id: str | None = None, session: Session = Depends(get_db)) -> QualificationResult:
    _get_lead(session, lead_id, agency_id)
    result = QualificationRepository(session).for_lead(lead_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Qualification result not available")
    return result


@router.get("/api/v1/leads/{lead_id}/viewing", response_model=ViewingRead)
def get_viewing(lead_id: str, agency_id: str | None = None, session: Session = Depends(get_db)) -> Viewing:
    _get_lead(session, lead_id, agency_id)
    viewing = ViewingRepository(session).for_lead(lead_id)
    if viewing is None:
        raise HTTPException(status_code=404, detail="Viewing not available")
    return viewing


def _enforce_demo_create_rate_limit(request: Request) -> None:
    client = request.client.host if request.client else "unknown"
    now = monotonic()
    cutoff = now - settings.demo_create_rate_window_seconds
    with _demo_create_lock:
        attempts = _demo_create_attempts[client]
        while attempts and attempts[0] <= cutoff:
            attempts.popleft()
        if len(attempts) >= settings.demo_create_rate_limit:
            raise HTTPException(status_code=429, detail="Demo request limit reached. Please try again later.")
        attempts.append(now)


def _demo_agency(session: Session) -> Agency:
    # One fresh agency per demo lead, so one visitor's opt-out (per-agency
    # suppression) never blocks the next visitor's demo with the same number.
    agency = AgencyRepository(session).add(Agency(
        id=str(uuid4()), name="Demo Agency", default_language="en", country_code="US",
    ))
    session.flush()
    return agency


def _agent(session: Session, lead: Lead) -> LeadAgent:
    call_provider = FakeCallProvider() if is_demo_lead(session, lead) else provider
    return LeadAgent(AgentDependencies(session=session, provider=call_provider))


def _get_lead(session: Session, lead_id: str, agency_id: str | None) -> Lead:
    lead = LeadRepository(session).get(lead_id, agency_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    if settings.portfolio_demo_only and not is_demo_lead(session, lead):
        raise HTTPException(status_code=403, detail="Only fictional demo leads are available")
    return lead


def _workflow_state(session: Session, lead: Lead) -> LeadAgentState:
    result = QualificationRepository(session).for_lead(lead.id)
    viewing = ViewingRepository(session).for_lead(lead.id)
    audit = AuditRepository(session)
    blocked = next((e for e in reversed(audit.list_for_lead(lead.id)) if e.event_type == "call_blocked"), None)
    return {
        "lead_id": lead.id,
        "workflow_status": lead.status,
        "outcome": None,
        "score": result.score if result else None,
        "score_band": result.score_band if result else None,
        "compliance_flags": (
            ["ai_disclosure_missing"]
            if audit.exists(lead.id, "compliance_flag_ai_disclosure_missing") else []
        ),
        "blocked_reason": blocked.safe_payload.get("reason") if blocked else None,
        "viewing_id": viewing.id if viewing else None,
        "errors": [],
        "knowledge_chunk_ids": lead.knowledge_chunk_ids or [],
    }


def _lead_response(lead: Lead) -> LeadRead:
    return LeadRead(
        id=lead.id, agency_id=lead.agency_id, full_name=lead.full_name,
        phone_masked=mask_phone(lead.phone_e164), country_code=lead.country_code,
        preferred_language=lead.preferred_language, source=lead.source,
        source_ref=lead.source_ref, listing_price_min=lead.listing_price_min,
        listing_price_max=lead.listing_price_max, currency=lead.currency,
        consent_given=lead.consent_given, consent_text_version=lead.consent_text_version,
        consent_captured_at=lead.consent_captured_at, opted_out_at=lead.opted_out_at,
        status=lead.status, received_at=lead.received_at, created_at=lead.created_at,
        updated_at=lead.updated_at,
    )
