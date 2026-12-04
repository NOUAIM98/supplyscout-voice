"""Original Phase 2 spec items closed in the follow-up (see docs/PHASE_2_GAP_AUDIT.md)."""
from sqlalchemy import func, select

from backend.app.api import routes
from backend.app.config import Settings
from backend.app.db.models import (
    AuditEvent, CallAttempt, QualificationResult, SuppressionEntry, WebhookReceipt,
)
from backend.tests.helpers import HOT, OPT_OUT, make_lead
from backend.tests.vapi_helpers import (
    API_KEY, WEBHOOK_SECRET, enable_vapi, mock_vapi, pending_lead, post_webhook, report,
)


def count(session_factory, model) -> int:
    with session_factory() as session:
        return session.scalar(select(func.count()).select_from(model))


# --- 3.8: runtime endpoint ----------------------------------------------------

def test_runtime_endpoint_in_vapi_mode_exposes_only_mode_and_flag(client, monkeypatch):
    enable_vapi(monkeypatch)
    response = client.get("/api/v1/runtime")
    assert response.json() == {"call_provider_mode": "vapi", "live_calls_enabled": True}
    for secret in (API_KEY, WEBHOOK_SECRET, "assistant-test", "pn_test", "so_test", HOT):
        assert secret not in response.text


# --- AC-1: settings ------------------------------------------------------------

def test_test_database_url_is_read_from_the_env_file_not_the_os_env(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TEST_DATABASE_URL=postgresql+psycopg://u:p@localhost:5434/leadvoice_test\n",
        encoding="utf-8")
    configured = Settings(_env_file=env_file)
    assert configured.test_database_url == "postgresql+psycopg://u:p@localhost:5434/leadvoice_test"
    assert Settings(_env_file=None).test_database_url is None


def test_vapi_request_timeout_setting_name(monkeypatch):
    monkeypatch.setenv("VAPI_REQUEST_TIMEOUT_SECONDS", "7.5")
    assert Settings(_env_file=None).vapi_request_timeout_seconds == 7.5


# --- AC-2: second start makes no HTTP request ------------------------------------

def test_second_start_qualification_makes_zero_http_requests(client, session_factory, monkeypatch):
    enable_vapi(monkeypatch)
    requests = []
    monkeypatch.setattr(routes, "provider", mock_vapi("vapi-call-0001", requests=requests))
    with session_factory() as session:
        lead_id = make_lead(session, phone=HOT).id
        session.commit()
    first = client.post(f"/api/v1/leads/{lead_id}/start-qualification")
    assert first.status_code == 200 and first.json()["workflow_status"] == "call_in_progress"
    assert len(requests) == 1
    for _ in range(2):
        again = client.post(f"/api/v1/leads/{lead_id}/start-qualification")
        assert again.status_code in (200, 409)
    assert len(requests) == 1
    assert count(session_factory, CallAttempt) == 1


# --- AC-5: duplicate opt-out report ------------------------------------------------

def test_duplicate_opt_out_report_creates_one_suppression(client, session_factory, monkeypatch):
    enable_vapi(monkeypatch)
    lead_id = pending_lead(session_factory, phone=OPT_OUT)
    body = report("end_of_call_opt_out")
    assert post_webhook(client, body).json() == {"status": "processed"}
    events = count(session_factory, AuditEvent)
    for _ in range(3):
        assert post_webhook(client, body).json() == {"status": "duplicate"}
    assert count(session_factory, SuppressionEntry) == 1
    assert count(session_factory, WebhookReceipt) == 1
    assert count(session_factory, QualificationResult) == 1
    assert count(session_factory, AuditEvent) == events
    assert client.get(f"/api/v1/leads/{lead_id}").json()["status"] == "opted_out"
