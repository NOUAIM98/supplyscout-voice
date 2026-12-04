"""Phase 2.1: needs_review lead status (G2) and call_artifacts (G4).

Revision ID: 0003_phase2_call_artifacts
Revises: 0002_knowledge_chunks
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_phase2_call_artifacts"
down_revision = "0002_knowledge_chunks"
branch_labels = None
depends_on = None

_OLD = (
    "'lead_received', 'call_queued', 'call_in_progress', 'qualified', 'unreached', "
    "'call_failed', 'viewing_requested', 'completed', 'blocked', 'opted_out'"
)
_NEW = _OLD + ", 'needs_review'"


def _status_check(values: str) -> None:
    # batch mode recreates the table on SQLite, which cannot ALTER a CHECK constraint.
    with op.batch_alter_table("leads", recreate="auto") as batch:
        batch.drop_constraint("ck_lead_status", type_="check")
        batch.create_check_constraint("ck_lead_status", f"status IN ({values})")


def upgrade() -> None:
    _status_check(_NEW)
    op.create_table(
        "call_artifacts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("call_attempt_id", sa.String(36), sa.ForeignKey("call_attempts.id"),
                  nullable=False),
        sa.Column("ended_reason", sa.String(100)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("duration_seconds", sa.Integer()),
        sa.Column("cost_usd", sa.Numeric(10, 4)),
        sa.Column("transcript", sa.Text()),
        sa.Column("recording_url", sa.String(500)),
        sa.Column("disclosure_version", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("call_attempt_id", name="uq_call_artifact_attempt"),
    )


def downgrade() -> None:
    op.drop_table("call_artifacts")
    # Leads parked in needs_review fall back to call_failed so the old CHECK holds.
    op.execute("UPDATE leads SET status = 'call_failed' WHERE status = 'needs_review'")
    _status_check(_OLD)
