from io import StringIO

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from backend.app.config import settings
from backend.tests.postgres import local_test_database_url, requires_postgres

TABLES = {
    "agencies", "leads", "suppression_entries", "call_attempts", "qualification_results",
    "viewings", "audit_events", "webhook_receipts", "knowledge_chunks", "call_artifacts",
}


def _round_trip(url: str, monkeypatch) -> None:
    monkeypatch.setattr(settings, "database_url", url)
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    engine = create_engine(url)
    try:
        assert TABLES <= set(inspect(engine).get_table_names())
        command.downgrade(config, "base")
        assert not (TABLES & set(inspect(engine).get_table_names()))
        command.upgrade(config, "head")
        assert TABLES <= set(inspect(engine).get_table_names())
        columns = {c["name"]: c for c in inspect(engine).get_columns("audit_events")}
        assert columns["sequence"]["nullable"] is False
    finally:
        engine.dispose()


def test_sqlite_migration_round_trip(tmp_path, monkeypatch):
    _round_trip("sqlite:///" + str(tmp_path / "migration_test.db"), monkeypatch)


@requires_postgres
def test_postgres_migration_round_trip(monkeypatch):
    _round_trip(local_test_database_url(), monkeypatch)


def _offline_sql(monkeypatch, url: str) -> str:
    output = StringIO()
    monkeypatch.setattr(settings, "database_url", url)
    command.upgrade(Config("alembic.ini", output_buffer=output), "head", sql=True)
    return output.getvalue()


def test_postgres_migration_offline(monkeypatch):
    sql = _offline_sql(monkeypatch, "postgresql+psycopg://localhost/compile_only")
    assert "CREATE EXTENSION IF NOT EXISTS vector" in sql
    assert "VECTOR(384)" in sql
    assert "property_listing" in sql and "part_reference_note" not in sql
    assert "CREATE TABLE qualification_results" in sql
    assert "uq_suppression_agency_phone" in sql
    assert "'needs_review'" in sql  # 0003 widens ck_lead_status


def test_alembic_accepts_percent_encoded_database_password(monkeypatch):
    sql = _offline_sql(monkeypatch, "postgresql+psycopg://demo:p%40ss%25word%2Fvalue@localhost/demo")
    assert "CREATE TABLE knowledge_chunks" in sql


def test_downgrade_never_drops_vector_extension(monkeypatch):
    output = StringIO()
    monkeypatch.setattr(settings, "database_url", "postgresql+psycopg://localhost/compile_only")
    command.downgrade(Config("alembic.ini", output_buffer=output), "head:base", sql=True)
    assert "DROP EXTENSION" not in output.getvalue().upper()
