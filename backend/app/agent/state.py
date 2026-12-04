from typing import Any, Literal, NotRequired, TypedDict


LeadWorkflowStatus = Literal[
    "lead_received",
    "call_queued",
    "call_in_progress",
    "qualified",
    "unreached",
    "call_failed",
    "viewing_requested",
    "completed",
    "blocked",
    "opted_out",
    "needs_review",
]


class LeadAgentState(TypedDict):
    lead_id: str
    workflow_status: LeadWorkflowStatus
    # In-memory outcome from a synchronous provider; never rebuilt from the DB.
    outcome: dict | None
    score: int | None
    score_band: str | None
    compliance_flags: list[str]
    blocked_reason: str | None
    viewing_id: str | None
    errors: list[str]
    knowledge_chunk_ids: list[str]
    # Set only when a provider webhook resumes the workflow (Phase 2, async calls):
    # the parsed QualificationOutcome, or None/garbage for an unusable report.
    call_result: NotRequired[Any]
    # Raw Vapi endedReason of the delivered report; audited only if it is a safe slug.
    ended_reason: NotRequired[str | None]
