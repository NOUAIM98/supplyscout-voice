import logging
import re
from dataclasses import asdict, dataclass
from uuid import uuid4

from sqlalchemy.orm import Session

from ..config import settings
from ..db.base import utc_now
from ..db.models import CallAttempt, Lead, QualificationResult, Viewing
from ..db.repositories import AuditRepository, CallAttemptRepository, LeadRepository
from ..db.repositories import QualificationRepository, SuppressionRepository, ViewingRepository
from ..domain.scoring import score_lead
from ..knowledge.service import build_retriever, compose_call_context, load_context
from ..providers.calls.base import CALL_STATUSES, CallProvider, DispatchOutcomeUnknown
from ..providers.calls.base import outcome_is_valid
from ..providers.calls.guard import LiveCallBlocked, assert_call_allowed
from .state import LeadAgentState


# call_result marker for a connected call whose structured output is missing or null.
STRUCTURED_OUTPUT_MISSING = "structured_output_missing"
SAFETY_FIELD_INVALID = "structured_output_safety_field_invalid"
# Resume markers that park a connected call for human review; the marker is the audit event.
NEEDS_REVIEW_MARKERS = frozenset({STRUCTURED_OUTPUT_MISSING, SAFETY_FIELD_INVALID})


logger = logging.getLogger(__name__)
# A raw Vapi endedReason reaches the audit payload only if it matches this (spec AC-4).
SAFE_ENDED_REASON = re.compile(r"[a-z0-9.-]{1,80}")
# Fixed VapiError codes; anything else is recorded as "error".
DISPATCH_FAILURE_CODES = frozenset(
    {"not_sent", "http_4xx", "http_5xx", "invalid_response", "missing_id"})

RESULT_FIELDS = (
    "reached", "ai_disclosure_delivered", "recording_notice_delivered", "opt_out_requested",
    "wrong_number", "budget_min", "budget_max", "budget_currency", "budget_confirmed",
    "areas", "property_type", "bedrooms_min", "timeline", "financing", "purpose",
    "is_decision_maker", "viewing_requested", "call_language", "summary",
)


def idempotency_key(lead_id: str) -> str:
    return f"leadvoice:qualification:{lead_id}"


@dataclass
class AgentDependencies:
    session: Session
    provider: CallProvider


class LeadNodes:
    def __init__(self, dependencies: AgentDependencies) -> None:
        self.dependencies = dependencies
        session = dependencies.session
        self.leads = LeadRepository(session)
        self.attempts = CallAttemptRepository(session)
        self.results = QualificationRepository(session)
        self.viewings = ViewingRepository(session)
        self.suppressions = SuppressionRepository(session)
        self.audit = AuditRepository(session)

    def check_call_allowed(self, state: LeadAgentState) -> dict:
        lead = self._lead(state)
        try:
            assert_call_allowed(
                self.dependencies.session, settings, lead,
                provider_mode=self.dependencies.provider.mode,
            )
        except LiveCallBlocked as exc:
            lead.status = "blocked"
            self.audit.record(lead.id, "call_blocked", {"reason": exc.code})
            return {"workflow_status": "blocked", "blocked_reason": exc.code, "errors": [str(exc)]}
        lead.status = "call_queued"
        self.audit.record(lead.id, "call_queued")
        return {"workflow_status": "call_queued", "blocked_reason": None, "errors": []}

    def dispatch_qualification_call(self, state: LeadAgentState) -> dict:
        lead = self._lead(state)
        key = idempotency_key(lead.id)
        if self.attempts.for_operation(key) is not None:
            # Exactly one logical attempt per lead in Phase 1.
            return {"workflow_status": lead.status, "outcome": None}
        retriever = build_retriever(self.dependencies.session)
        chunks = retriever.retrieve(lead) if retriever else []
        lead.knowledge_chunk_ids = [chunk.id for chunk in chunks]
        self.audit.record(lead.id, "knowledge_retrieved", {"chunk_count": len(chunks)})
        attempt = self.attempts.add(CallAttempt(
            id=str(uuid4()), lead_id=lead.id, call_type="qualification",
            logical_idempotency_key=key, attempt_number=1, status="queued",
        ))
        self.dependencies.session.flush()
        lead.status = "call_in_progress"
        self.audit.record(lead.id, "call_dispatched", {"provider_mode": self.dependencies.provider.mode})
        context = compose_call_context(load_context(self.dependencies.session, lead.knowledge_chunk_ids))
        # Phase 3: retry scheduling for failed/no-answer attempts hooks in here.
        try:
            outcome = self.dependencies.provider.start_qualification_call(
                lead, knowledge_context=context
            )
        except DispatchOutcomeUnknown:
            # A real call may exist: keep the lead in progress so its report can still be
            # matched (webhooks.py attaches it) instead of discarding it as failed.
            attempt.status = "dispatch_unknown"
            self.audit.record(lead.id, "call_dispatch_unknown")
            logger.warning("Qualification dispatch outcome unknown lead_id=%s", lead.id)
            return {"workflow_status": "call_in_progress", "outcome": None,
                    "knowledge_chunk_ids": lead.knowledge_chunk_ids}
        except Exception as exc:
            # Exception text may echo call payloads; log the type only.
            logger.error(
                "Qualification dispatch failed lead_id=%s exception_type=%s",
                lead.id, type(exc).__name__,
            )
            # Only a fixed reason code reaches the audit trail, never exception text.
            reason = getattr(exc, "code", None)
            reason = reason if reason in DISPATCH_FAILURE_CODES else "error"
            return self._fail(lead, attempt, "call_dispatch_failed", {"reason": reason})
        if outcome_is_valid(outcome):
            attempt.provider_call_id = outcome.provider_call_id
        return self._apply_outcome(lead, attempt, outcome)

    def receive_call_result(self, state: LeadAgentState) -> dict:
        """Resume an asynchronous call: apply the result delivered by the webhook."""
        lead = self._lead(state)
        attempt = self.attempts.for_operation(idempotency_key(lead.id))
        if lead.status != "call_in_progress" or attempt is None or attempt.status != "in_progress":
            # Late or duplicate result: the lead has already moved on. Change nothing.
            return {"workflow_status": lead.status, "outcome": None, "call_result": None}
        outcome = state.get("call_result")
        if isinstance(outcome, str) and outcome in NEEDS_REVIEW_MARKERS:
            # The call connected but nothing usable was extracted (or an opt-out /
            # wrong-number answer is unreadable): no guessed result, a human reviews the
            # call artifact instead.
            attempt.status = "completed"
            lead.status = "needs_review"
            self.audit.record(lead.id, outcome)
            return {"workflow_status": "needs_review", "outcome": None, "call_result": None}
        if outcome_is_valid(outcome) and outcome.provider_call_id != attempt.provider_call_id:
            return {"workflow_status": lead.status, "outcome": None, "call_result": None}
        if outcome_is_valid(outcome) and outcome.call_status not in CALL_STATUSES:
            # A webhook never carries a pending status; refuse rather than loop.
            return {**self._fail(lead, attempt, "call_result_invalid"), "call_result": None}
        if outcome_is_valid(outcome) and outcome.call_status == "failed":
            ended = state.get("ended_reason")
            payload = {"ended_reason": ended} if isinstance(ended, str) and SAFE_ENDED_REASON.fullmatch(ended) else {}
            return {**self._fail(lead, attempt, "call_failed", payload), "call_result": None}
        return {**self._apply_outcome(lead, attempt, outcome), "call_result": None}

    def _apply_outcome(self, lead: Lead, attempt: CallAttempt, outcome: object) -> dict:
        if not outcome_is_valid(outcome):
            return self._fail(lead, attempt, "call_result_invalid")
        if outcome.call_status == "failed":
            return self._fail(lead, attempt, "call_failed")
        if outcome.call_status not in CALL_STATUSES:
            attempt.status = "in_progress"
            self.audit.record(lead.id, "call_status_pending")
            return {"workflow_status": "call_in_progress", "outcome": None,
                    "knowledge_chunk_ids": lead.knowledge_chunk_ids}
        attempt.status = outcome.call_status
        self.audit.record(lead.id, "call_completed", {"call_status": outcome.call_status})
        return {
            "workflow_status": "call_in_progress",
            "outcome": {**asdict(outcome), "call_attempt_id": attempt.id},
            "knowledge_chunk_ids": lead.knowledge_chunk_ids,
        }

    def store_qualification(self, state: LeadAgentState) -> dict:
        lead = self._lead(state)
        outcome = state["outcome"] or {}
        result = self.results.add(QualificationResult(
            id=str(uuid4()), lead_id=lead.id, call_attempt_id=outcome.get("call_attempt_id"),
            score_reasons=[], **{name: outcome[name] for name in RESULT_FIELDS},
        ))
        lead.status = "qualified" if result.reached == "yes" else "unreached"
        self.audit.record(lead.id, "qualification_stored", {"reached": result.reached})
        return {"workflow_status": lead.status}

    def score_lead(self, state: LeadAgentState) -> dict:
        lead = self._lead(state)
        result = self.results.for_lead(lead.id)
        scored = score_lead(lead, result)
        result.score, result.score_band = scored.score, scored.band
        result.score_reasons, result.scoring_version = scored.reasons, scored.version
        self.audit.record(lead.id, "lead_scored", {
            "score": scored.score, "band": scored.band, "version": scored.version,
        })
        update = {"score": scored.score, "score_band": scored.band, "compliance_flags": []}
        if scored.band == "do_not_contact":
            self.suppressions.suppress(lead.agency_id, lead.phone_e164, "opt_out_on_call")
            lead.opted_out_at = utc_now()
            lead.status = "opted_out"
            self.audit.record(lead.id, "lead_opted_out", {"reason": "opt_out_on_call"})
            return {**update, "workflow_status": "opted_out"}
        if result.reached == "yes" and not result.ai_disclosure_delivered:
            self.audit.record(lead.id, "compliance_flag_ai_disclosure_missing")
            update["compliance_flags"] = ["ai_disclosure_missing"]
        return {**update, "workflow_status": lead.status}

    def request_viewing(self, state: LeadAgentState) -> dict:
        lead = self._lead(state)
        viewing = self.viewings.add(Viewing(
            id=str(uuid4()), lead_id=lead.id, status="requested",
            preferred_slot_text=(state["outcome"] or {}).get("preferred_slot_text"),
            source_ref=lead.source_ref,
        ))
        lead.status = "viewing_requested"
        self.audit.record(lead.id, "viewing_requested")
        return {"workflow_status": "viewing_requested", "viewing_id": viewing.id}

    def complete(self, state: LeadAgentState) -> dict:
        lead = self._lead(state)
        lead.status = "completed"
        self.audit.record(lead.id, "workflow_completed")
        return {"workflow_status": "completed"}

    def _fail(self, lead: Lead, attempt: CallAttempt, event: str, payload: dict | None = None) -> dict:
        attempt.status = "failed"
        lead.status = "call_failed"
        self.audit.record(lead.id, event, payload)
        return {"workflow_status": "call_failed", "outcome": None,
                "errors": ["Qualification call failed."]}

    def _lead(self, state: LeadAgentState) -> Lead:
        lead = self.leads.get(state["lead_id"])
        if lead is None:
            raise KeyError(state["lead_id"])
        return lead
