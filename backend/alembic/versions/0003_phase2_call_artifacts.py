"""Phase 2.1: needs_review lead status (and call artifacts, see G4).

Revision ID: 0003_phase2_call_artifacts
Revises: 0002_knowledge_chunks
"""
from alembic import op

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


def downgrade() -> None:
    # Leads parked in needs_review fall back to call_failed so the old CHECK holds.
    op.execute("UPDATE leads SET status = 'call_failed' WHERE status = 'needs_review'")
    _status_check(_OLD)
