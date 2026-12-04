"""Postgres-only test support. TEST_DATABASE_URL comes from settings (backend/.env).

Only a local host and a database whose name contains "test" are accepted, so these
tests can never touch a shared, remote or production database.
"""
from urllib.parse import urlsplit

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from backend.app.config import settings

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

requires_postgres = pytest.mark.skipif(
    not settings.test_database_url,
    reason="TEST_DATABASE_URL not set; Postgres tests need a disposable local database",
)


def local_test_database_url() -> str:
    url = settings.test_database_url or ""
    parts = urlsplit(url)
    assert parts.scheme.startswith("postgresql"), "TEST_DATABASE_URL must be PostgreSQL"
    assert parts.hostname in LOCAL_HOSTS, "TEST_DATABASE_URL must be a local database"
    assert "test" in parts.path.lstrip("/"), "TEST_DATABASE_URL database name must contain 'test'"
    return url


TABLES = (
    "webhook_receipts", "call_artifacts", "viewings", "qualification_results", "call_attempts",
    "audit_events", "suppression_entries", "leads", "agencies", "knowledge_chunks",
)


@pytest.fixture
def pg_session_factory(monkeypatch):
    """Migrated (alembic head) local Postgres, emptied before and after each test."""
    url = local_test_database_url()
    monkeypatch.setattr(settings, "database_url", url)
    command.upgrade(Config("alembic.ini"), "head")
    monkeypatch.setattr(settings, "database_url", None)
    engine = create_engine(url, pool_size=10)
    existing = set(inspect(engine).get_table_names())

    def truncate() -> None:
        names = [t for t in TABLES if t in existing]
        with engine.begin() as connection:
            connection.execute(text(f"TRUNCATE {', '.join(names)} CASCADE"))

    truncate()
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        truncate()
        engine.dispose()
