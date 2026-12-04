import logging
import socket

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.db.base import Base
from backend.app.db.session import get_db
from backend.app.main import app
from backend.app.api import routes


engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSession = sessionmaker(bind=engine, expire_on_commit=False)


def override_get_db():
    with TestingSession() as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


@pytest.fixture(autouse=True)
def isolated_database(monkeypatch) -> None:
    monkeypatch.setattr(routes.settings, "portfolio_demo_only", False)
    # Never let a local backend/.env DATABASE_URL reach any test code path.
    monkeypatch.setattr(routes.settings, "database_url", None)
    routes._demo_create_attempts.clear()
    # Alembic's fileConfig (migration tests) disables existing loggers; re-enable ours
    # so log-privacy assertions never pass vacuously on an empty capture.
    for name, logger in logging.root.manager.loggerDict.items():
        if name.startswith("backend") and isinstance(logger, logging.Logger):
            logger.disabled = False
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    app.dependency_overrides[get_db] = override_get_db
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def no_network(monkeypatch) -> None:
    original_connect = socket.socket.connect

    def external_connections_blocked(sock, address):
        # Windows asyncio uses a loopback socketpair for its internal wakeup pipe.
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
            return original_connect(sock, address)
        raise AssertionError("No external network connection is allowed")

    monkeypatch.setattr(socket.socket, "connect", external_connections_blocked)


@pytest.fixture
def db_session() -> Session:
    with TestingSession() as session:
        yield session


@pytest.fixture
def session_factory():
    return TestingSession


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)
