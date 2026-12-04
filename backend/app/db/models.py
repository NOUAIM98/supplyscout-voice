from datetime import datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, ForeignKey
from sqlalchemy import Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, utc_now


LEAD_STATUSES = (
    "lead_received", "call_queued", "call_in_progress", "qualified", "unreached",
    "call_failed", "viewing_requested", "completed", "blocked", "opted_out",
    "needs_review",
)
VIEWING_STATUSES = ("requested", "confirmed", "cancelled", "no_show")
KNOWLEDGE_SOURCE_TYPES = (
    "property_listing", "area_note", "agency_policy", "call_policy", "faq",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{value}'" for value in values) + ")"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Agency(TimestampMixin, Base):
    __tablename__ = "agencies"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    default_language: Mapped[str] = mapped_column(String(2))
    country_code: Mapped[str] = mapped_column(String(2))


class Lead(TimestampMixin, Base):
    __tablename__ = "leads"
    __table_args__ = (CheckConstraint(_in("status", LEAD_STATUSES), name="ck_lead_status"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    agency_id: Mapped[str] = mapped_column(ForeignKey("agencies.id"), index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    phone_e164: Mapped[str] = mapped_column(String(16))
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    country_code: Mapped[str] = mapped_column(String(2))
    preferred_language: Mapped[str] = mapped_column(String(2))
    source: Mapped[str] = mapped_column(String(30))
    source_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    listing_price_min: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    listing_price_max: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    consent_given: Mapped[bool] = mapped_column(Boolean, default=False)
    consent_text_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    consent_captured_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    consent_source: Mapped[str | None] = mapped_column(String(100), nullable=True)
    opted_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="lead_received")
    knowledge_chunk_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class SuppressionEntry(Base):
    __tablename__ = "suppression_entries"
    __table_args__ = (
        UniqueConstraint("agency_id", "phone_e164", name="uq_suppression_agency_phone"),
        CheckConstraint(
            "reason IN ('opt_out_on_call', 'opt_out_request', 'manual')",
            name="ck_suppression_reason",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    agency_id: Mapped[str] = mapped_column(ForeignKey("agencies.id"), index=True)
    phone_e164: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class CallAttempt(TimestampMixin, Base):
    __tablename__ = "call_attempts"
    __table_args__ = (
        CheckConstraint("call_type IN ('qualification')", name="ck_call_type"),
        UniqueConstraint(
            "logical_idempotency_key", "attempt_number", name="uq_call_logical_attempt"
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), index=True)
    call_type: Mapped[str] = mapped_column(String(20))
    logical_idempotency_key: Mapped[str] = mapped_column(String(255))
    attempt_number: Mapped[int] = mapped_column(Integer, default=1)
    provider_call_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(40))


class QualificationResult(Base):
    __tablename__ = "qualification_results"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), unique=True)
    call_attempt_id: Mapped[str | None] = mapped_column(
        ForeignKey("call_attempts.id"), nullable=True
    )
    reached: Mapped[str] = mapped_column(String(10))
    ai_disclosure_delivered: Mapped[bool] = mapped_column(Boolean, default=False)
    recording_notice_delivered: Mapped[bool] = mapped_column(Boolean, default=False)
    opt_out_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    wrong_number: Mapped[bool] = mapped_column(Boolean, default=False)
    budget_min: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    budget_max: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    budget_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    budget_confirmed: Mapped[str] = mapped_column(String(10))
    areas: Mapped[list[str]] = mapped_column(JSON, default=list)
    property_type: Mapped[str] = mapped_column(String(20))
    bedrooms_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timeline: Mapped[str] = mapped_column(String(20))
    financing: Mapped[str] = mapped_column(String(20))
    purpose: Mapped[str] = mapped_column(String(10))
    is_decision_maker: Mapped[str] = mapped_column(String(10))
    viewing_requested: Mapped[str] = mapped_column(String(10))
    call_language: Mapped[str | None] = mapped_column(String(2), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score_band: Mapped[str | None] = mapped_column(String(20), nullable=True)
    score_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    scoring_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Viewing(TimestampMixin, Base):
    __tablename__ = "viewings"
    __table_args__ = (
        CheckConstraint(_in("status", VIEWING_STATUSES), name="ck_viewing_status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="requested")
    preferred_slot_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)


class AuditEvent(Base):
    """Payloads must never contain raw phone numbers, emails, names or transcripts."""

    __tablename__ = "audit_events"
    __table_args__ = (
        UniqueConstraint("lead_id", "sequence", name="uq_audit_lead_sequence"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), index=True)
    # Monotonic per lead; the only reliable ordering when created_at values tie.
    sequence: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(60))
    safe_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class WebhookReceipt(Base):
    __tablename__ = "webhook_receipts"
    __table_args__ = (
        UniqueConstraint("provider", "provider_event_id", name="uq_provider_event"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    provider: Mapped[str] = mapped_column(String(40))
    provider_event_id: Mapped[str] = mapped_column(String(150))
    provider_call_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    payload_hash: Mapped[str] = mapped_column(String(64))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(30), default="received")


class CallArtifact(Base):
    """What happened on the call, for human review. Never logged, audited or in activity."""

    __tablename__ = "call_artifacts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    call_attempt_id: Mapped[str] = mapped_column(ForeignKey("call_attempts.id"), unique=True)
    ended_reason: Mapped[str | None] = mapped_column(String(100), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Only the private, non-presigned URL (needs the API key to fetch); presigned*Url never stored.
    recording_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    disclosure_version: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class KnowledgeChunk(TimestampMixin, Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        CheckConstraint(
            _in("source_type", KNOWLEDGE_SOURCE_TYPES), name="ck_knowledge_source_type"
        ),
        UniqueConstraint("source_ref", name="uq_knowledge_source_ref"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_type: Mapped[str] = mapped_column(String(40))
    source_ref: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(200))
    content: Mapped[str] = mapped_column(Text)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    # SQLite JSON is storage for the explicit fake retrieval path, never pgvector.
    embedding: Mapped[list[float]] = mapped_column(Vector(384).with_variant(JSON(), "sqlite"))
