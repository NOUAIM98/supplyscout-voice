import logging
import socket

import httpx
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


class NetworkBlocked(AssertionError):
    """Raised by the suite-wide guard; never caught as a provider error by accident."""


@pytest.fixture(autouse=True)
def network_guard(monkeypatch) -> None:
    """Suite-wide: any real outbound HTTP request or non-loopback socket fails the test.

    httpx.MockTransport and FastAPI's TestClient do not use these transports, so mocked
    traffic is unaffected; a provider built without a mock transport hits the guard.
    """
    original_connect = socket.socket.connect

    def external_connections_blocked(sock, address):
        # Windows asyncio uses a loopback socketpair for its internal wakeup pipe; the
        # local Postgres test database is loopback too.
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1", "localhost"}:
            return original_connect(sock, address)
        raise NetworkBlocked(f"External network connection attempted: {address!r}")

    def http_blocked(self, request):
        raise NetworkBlocked(f"Non-mocked HTTP request attempted: {request.method} {request.url}")

    monkeypatch.setattr(socket.socket, "connect", external_connections_blocked)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", http_blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", http_blocked)


@pytest.fixture
def no_network(network_guard) -> None:
    """Kept for readability in tests that are specifically about offline behaviour."""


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
