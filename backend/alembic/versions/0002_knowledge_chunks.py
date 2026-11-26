"""Curated real-estate knowledge; SQLite JSON is fake-test storage only.

Revision ID: 0002_knowledge_chunks
Revises: 0001_leadvoice_baseline
"""
from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

revision = "0002_knowledge_chunks"
down_revision = "0001_leadvoice_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    postgres = op.get_context().dialect.name == "postgresql"
    if postgres:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source_type", sa.String(40), nullable=False),
        sa.Column("source_ref", sa.String(200), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("embedding", Vector(384) if postgres else sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "source_type IN ('property_listing', 'area_note', 'agency_policy', "
            "'call_policy', 'faq')",
            name="ck_knowledge_source_type",
        ),
        sa.UniqueConstraint("source_ref", name="uq_knowledge_source_ref"),
    )


def downgrade() -> None:
    op.drop_table("knowledge_chunks")
    # The vector extension may be shared by other tables/applications; retain it.
