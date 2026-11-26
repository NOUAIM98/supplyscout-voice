"""LeadVoice baseline: agencies, leads, suppression, calls, results, viewings, audit.

Revision ID: 0001_leadvoice_baseline
Revises:
"""
from alembic import op
import sqlalchemy as sa

revision = "0001_leadvoice_baseline"
down_revision = None
branch_labels = None
depends_on = None

LEAD_STATUSES = (
    "'lead_received', 'call_queued', 'call_in_progress', 'qualified', 'unreached', "
    "'call_failed', 'viewing_requested', 'completed', 'blocked', 'opted_out'"
)


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "agencies",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("default_language", sa.String(2), nullable=False),
        sa.Column("country_code", sa.String(2), nullable=False),
        *_timestamps(),
    )
    op.create_table(
        "leads",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("agency_id", sa.String(36), sa.ForeignKey("agencies.id"), nullable=False),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("phone_e164", sa.String(16), nullable=False),
        sa.Column("email", sa.String(254), nullable=True),
        sa.Column("country_code", sa.String(2), nullable=False),
        sa.Column("preferred_language", sa.String(2), nullable=False),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("source_ref", sa.String(200), nullable=True),
        sa.Column("listing_price_min", sa.Numeric(14, 2), nullable=True),
        sa.Column("listing_price_max", sa.Numeric(14, 2), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("consent_given", sa.Boolean(), nullable=False),
        sa.Column("consent_text_version", sa.String(50), nullable=True),
        sa.Column("consent_captured_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_source", sa.String(100), nullable=True),
        sa.Column("opted_out_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("knowledge_chunk_ids", sa.JSON(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(f"status IN ({LEAD_STATUSES})", name="ck_lead_status"),
    )
    op.create_index("ix_leads_agency_id", "leads", ["agency_id"])
    op.create_table(
        "suppression_entries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("agency_id", sa.String(36), sa.ForeignKey("agencies.id"), nullable=False),
        sa.Column("phone_e164", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("agency_id", "phone_e164", name="uq_suppression_agency_phone"),
        sa.CheckConstraint(
            "reason IN ('opt_out_on_call', 'opt_out_request', 'manual')",
            name="ck_suppression_reason",
        ),
    )
    op.create_index("ix_suppression_entries_agency_id", "suppression_entries", ["agency_id"])
    op.create_table(
        "call_attempts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("lead_id", sa.String(36), sa.ForeignKey("leads.id"), nullable=False),
        sa.Column("call_type", sa.String(20), nullable=False),
        sa.Column("logical_idempotency_key", sa.String(255), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("provider_call_id", sa.String(100), nullable=True),
        sa.Column("status", sa.String(40), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("call_type IN ('qualification')", name="ck_call_type"),
        sa.UniqueConstraint(
            "logical_idempotency_key", "attempt_number", name="uq_call_logical_attempt"
        ),
    )
    op.create_index("ix_call_attempts_lead_id", "call_attempts", ["lead_id"])
    op.create_table(
        "qualification_results",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("lead_id", sa.String(36), sa.ForeignKey("leads.id"), nullable=False, unique=True),
        sa.Column(
            "call_attempt_id", sa.String(36), sa.ForeignKey("call_attempts.id"), nullable=True
        ),
        sa.Column("reached", sa.String(10), nullable=False),
        sa.Column("ai_disclosure_delivered", sa.Boolean(), nullable=False),
        sa.Column("recording_notice_delivered", sa.Boolean(), nullable=False),
        sa.Column("opt_out_requested", sa.Boolean(), nullable=False),
        sa.Column("wrong_number", sa.Boolean(), nullable=False),
        sa.Column("budget_min", sa.Numeric(14, 2), nullable=True),
        sa.Column("budget_max", sa.Numeric(14, 2), nullable=True),
        sa.Column("budget_currency", sa.String(3), nullable=True),
        sa.Column("budget_confirmed", sa.String(10), nullable=False),
        sa.Column("areas", sa.JSON(), nullable=False),
        sa.Column("property_type", sa.String(20), nullable=False),
        sa.Column("bedrooms_min", sa.Integer(), nullable=True),
        sa.Column("timeline", sa.String(20), nullable=False),
        sa.Column("financing", sa.String(20), nullable=False),
        sa.Column("purpose", sa.String(10), nullable=False),
        sa.Column("is_decision_maker", sa.String(10), nullable=False),
        sa.Column("viewing_requested", sa.String(10), nullable=False),
        sa.Column("call_language", sa.String(2), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("score_band", sa.String(20), nullable=True),
        sa.Column("score_reasons", sa.JSON(), nullable=False),
        sa.Column("scoring_version", sa.String(20), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "viewings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("lead_id", sa.String(36), sa.ForeignKey("leads.id"), nullable=False, unique=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("preferred_slot_text", sa.String(200), nullable=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_ref", sa.String(200), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "status IN ('requested', 'confirmed', 'cancelled', 'no_show')",
            name="ck_viewing_status",
        ),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("lead_id", sa.String(36), sa.ForeignKey("leads.id"), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(60), nullable=False),
        sa.Column("safe_payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("lead_id", "sequence", name="uq_audit_lead_sequence"),
    )
    op.create_index("ix_audit_events_lead_id", "audit_events", ["lead_id"])
    op.create_table(
        "webhook_receipts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("provider_event_id", sa.String(150), nullable=False),
        sa.Column("provider_call_id", sa.String(100), nullable=True),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(30), nullable=False),
        sa.UniqueConstraint("provider", "provider_event_id", name="uq_provider_event"),
    )


def downgrade() -> None:
    op.drop_table("webhook_receipts")
    op.drop_index("ix_audit_events_lead_id", table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_table("viewings")
    op.drop_table("qualification_results")
    op.drop_index("ix_call_attempts_lead_id", table_name="call_attempts")
    op.drop_table("call_attempts")
    op.drop_index("ix_suppression_entries_agency_id", table_name="suppression_entries")
    op.drop_table("suppression_entries")
    op.drop_index("ix_leads_agency_id", table_name="leads")
    op.drop_table("leads")
    op.drop_table("agencies")
