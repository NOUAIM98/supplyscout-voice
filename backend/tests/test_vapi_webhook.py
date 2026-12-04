import hashlib
import hmac
import json
import logging
import time
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from backend.app.config import settings
from backend.app.db.models import (
    AuditEvent, CallArtifact, CallAttempt, Lead, QualificationResult, SuppressionEntry, Viewing,
    WebhookReceipt,
)
from backend.tests.helpers import COLD, HOT, OPT_OUT, create_demo_lead, start
from backend.tests.vapi_helpers import (
    WEBHOOK_SECRET, enable_vapi, pending_lead, post_webhook, report, sign,
)


@pytest.fixture(autouse=True)
def vapi_mode(monkeypatch):
    enable_vapi(monkeypatch)


def count(session_factory, model) -> int:
    with session_factory() as session:
        return session.scalar(select(func.count()).select_from(model))


def lead_status(session_factory, lead_id: str) -> str:
    with session_factory() as session:
        return session.get(Lead, lead_id).status


# --- authentication ---------------------------------------------------------

def test_webhook_unconfigured_returns_503_and_stores_nothing(client, session_factory, monkeypatch):
    lead_id = pending_lead(session_factory)
    for value in (None, SecretStr(""), SecretStr("   ")):
        monkeypatch.setattr(settings, "vapi_webhook_hmac_secret", value)
        assert post_webhook(client, report("end_of_call_hot")).status_code == 503
    assert count(session_factory, WebhookReceipt) == 0
    assert lead_status(session_factory, lead_id) == "call_in_progress"


def _assert_rejected(response, session_factory, lead_id):
    assert response.status_code == 401
    assert count(session_factory, WebhookReceipt) == 0
    assert count(session_factory, QualificationResult) == 0
    assert count(session_factory, CallArtifact) == 0
    assert lead_status(session_factory, lead_id) == "call_in_progress"


def test_hmac_valid_signature_is_processed(client, session_factory):
    lead_id = pending_lead(session_factory)
    assert post_webhook(client, report("end_of_call_hot")).json() == {"status": "processed"}
    assert lead_status(session_factory, lead_id) == "completed"


@pytest.mark.parametrize("secret", [None, "", "wrong", WEBHOOK_SECRET + "x", WEBHOOK_SECRET[:-1]])
def test_hmac_wrong_or_missing_secret_returns_401_and_stores_nothing(client, session_factory, secret):
    lead_id = pending_lead(session_factory)
    _assert_rejected(post_webhook(client, report("end_of_call_hot"), secret=secret),
                     session_factory, lead_id)


def test_hmac_tampered_body_returns_401(client, session_factory):
    lead_id = pending_lead(session_factory)
    original = report("end_of_call_hot")
    tampered = original.replace(b'"financing": "cash"', b'"financing": "needs_mortgage"')
    assert tampered != original
    _assert_rejected(post_webhook(client, tampered, signed_body=original), session_factory, lead_id)


@pytest.mark.parametrize("drop", ["x-signature", "x-timestamp"])
def test_hmac_missing_header_returns_401(client, session_factory, drop):
    lead_id = pending_lead(session_factory)
    body = report("end_of_call_hot")
    timestamp = str(int(time.time()))
    headers = {"content-type": "application/json", "x-timestamp": timestamp,
               "x-signature": sign(body, timestamp)}
    del headers[drop]
    _assert_rejected(client.post("/api/v1/webhooks/vapi", content=body, headers=headers),
                     session_factory, lead_id)


@pytest.mark.parametrize("offset", [-901, 901, -86400, 86400])
def test_hmac_stale_or_future_timestamp_returns_401(client, session_factory, offset):
    lead_id = pending_lead(session_factory)
    timestamp = str(int(time.time()) + offset)
    _assert_rejected(post_webhook(client, report("end_of_call_hot"), timestamp=timestamp),
                     session_factory, lead_id)


def test_hmac_signature_and_timestamp_in_wrong_place_rejected(client, session_factory):
    lead_id = pending_lead(session_factory)
    body = report("end_of_call_hot")
    timestamp = str(int(time.time()))
    response = client.post(
        f"/api/v1/webhooks/vapi?x-timestamp={timestamp}&x-signature={sign(body, timestamp)}",
        content=body, headers={"content-type": "application/json"},
    )
    _assert_rejected(response, session_factory, lead_id)
    # Signing only the body (no timestamp prefix) is not the Vapi scheme either.
    bare = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    _assert_rejected(post_webhook(client, body, signature=bare), session_factory, lead_id)


def test_hmac_milliseconds_timestamp_accepted(client, session_factory):
    lead_id = pending_lead(session_factory)
    timestamp = str(int(time.time() * 1000))
    assert post_webhook(client, report("end_of_call_hot"), timestamp=timestamp).json() == {
        "status": "processed"}
    assert lead_status(session_factory, lead_id) == "completed"


def test_hmac_is_computed_over_raw_bytes(client, session_factory):
    """Whitespace and key order differ from any re-serialisation of the parsed JSON."""
    lead_id = pending_lead(session_factory)
    fixture = report("end_of_call_hot")
    raw = b'{ "message" :\n {"type":"end-of-call-report",  ' + fixture[fixture.index(b'"endedReason"'):]
    payload = json.loads(raw)
    assert json.dumps(payload).encode() != raw
    assert json.dumps(payload, separators=(",", ":")).encode() != raw
    # Signing the re-serialised JSON must fail ...
    _assert_rejected(post_webhook(client, raw, signed_body=json.dumps(payload).encode()),
                     session_factory, lead_id)
    # ... and signing the exact raw bytes must pass.
    assert post_webhook(client, raw).json() == {"status": "processed"}


def test_hmac_uppercase_hex_signature_accepted(client, session_factory):
    pending_lead(session_factory)
    body = report("end_of_call_hot")
    timestamp = str(int(time.time()))
    assert post_webhook(client, body, timestamp=timestamp,
                        signature=sign(body, timestamp).upper()).status_code == 200


# --- malformed and irrelevant events ------------------------------------------

@pytest.mark.parametrize("body", [b"not json", b"[]", b"{}", b'{"message": "x"}'])
def test_malformed_body_is_400_and_stores_nothing(client, session_factory, body):
    assert post_webhook(client, body).status_code == 400
    assert count(session_factory, WebhookReceipt) == 0


def test_end_of_call_without_call_id_is_400(client, session_factory):
    body = b'{"message": {"type": "end-of-call-report", "endedReason": "customer-ended-call"}}'
    assert post_webhook(client, body).status_code == 400
    assert count(session_factory, WebhookReceipt) == 0


def test_other_vapi_events_are_acknowledged_and_not_stored(client, session_factory):
    lead_id = pending_lead(session_factory)
    response = post_webhook(client, report("status_update"))
    assert response.status_code == 200 and response.json() == {"status": "ignored"}
    assert count(session_factory, WebhookReceipt) == 0
    assert lead_status(session_factory, lead_id) == "call_in_progress"


def test_oversized_body_is_rejected(client, session_factory):
    body = b'{"message": {"type": "x", "pad": "' + b"a" * (2 * 1024 * 1024) + b'"}}'
    assert post_webhook(client, body).status_code == 413
    assert count(session_factory, WebhookReceipt) == 0


# --- resuming the workflow ----------------------------------------------------

def test_hot_report_resumes_workflow_to_completed_with_viewing(client, session_factory):
    lead_id = pending_lead(session_factory)
    body = report("end_of_call_hot", lead_id=lead_id)
    response = post_webhook(client, body)
    assert response.status_code == 200 and response.json() == {"status": "processed"}
    assert lead_status(session_factory, lead_id) == "completed"
    qualification = client.get(f"/api/v1/leads/{lead_id}/qualification").json()
    assert (qualification["score"], qualification["score_band"]) == (100, "hot")
    assert client.get(f"/api/v1/leads/{lead_id}/viewing").json()["preferred_slot_text"] == "Saturday morning"
    with session_factory() as session:
        attempt = session.scalar(select(CallAttempt))
        assert (attempt.status, attempt.provider_call_id) == ("completed", "vapi-call-0001")
        result = session.scalar(select(QualificationResult))
        assert result.call_attempt_id == attempt.id
        receipt = session.scalar(select(WebhookReceipt))
        assert receipt.status == "processed" and receipt.processed_at is not None
        assert receipt.provider == "vapi" and receipt.provider_call_id == "vapi-call-0001"
        assert receipt.payload_hash == hashlib.sha256(body).hexdigest()
    events = [e["event_type"] for e in client.get(f"/api/v1/leads/{lead_id}/activity").json()]
    assert events[-6:] == [
        "call_status_pending", "call_completed", "qualification_stored", "lead_scored",
        "viewing_requested", "workflow_completed",
    ]


def test_replay_is_a_noop(client, session_factory):
    lead_id = pending_lead(session_factory)
    body = report("end_of_call_hot")
    assert post_webhook(client, body).json() == {"status": "processed"}
    events_after_first = count(session_factory, AuditEvent)
    original = client.get(f"/api/v1/leads/{lead_id}/qualification").json()
    for _ in range(3):
        response = post_webhook(client, body)
        assert response.status_code == 200 and response.json() == {"status": "duplicate"}
    # A replay with a different body for the same call is still the same event.
    altered = report("end_of_call_opt_out")
    assert post_webhook(client, altered).json() == {"status": "duplicate"}
    assert count(session_factory, WebhookReceipt) == 1
    assert count(session_factory, QualificationResult) == 1
    assert count(session_factory, Viewing) == 1
    assert count(session_factory, SuppressionEntry) == 0
    assert count(session_factory, AuditEvent) == events_after_first
    assert client.get(f"/api/v1/leads/{lead_id}/qualification").json() == original


def test_concurrent_delivery_loser_does_nothing(client, session_factory):
    """The receipt unique constraint decides the race: whoever commits first wins."""
    lead_id = pending_lead(session_factory)
    with session_factory() as session:
        # The winning delivery's receipt is already committed when the loser flushes.
        session.add(WebhookReceipt(
            id=str(uuid4()), provider="vapi",
            provider_event_id="vapi-call-0001:end-of-call-report",
            provider_call_id="vapi-call-0001", payload_hash="0" * 64, status="received",
        ))
        session.commit()
    response = post_webhook(client, report("end_of_call_hot"))
    assert response.status_code == 200 and response.json() == {"status": "duplicate"}
    assert count(session_factory, WebhookReceipt) == 1
    assert count(session_factory, QualificationResult) == 0
    assert lead_status(session_factory, lead_id) == "call_in_progress"


def test_unknown_call_id_is_kept_as_unmatched(client, session_factory):
    lead_id = pending_lead(session_factory)
    response = post_webhook(client, report("end_of_call_hot", call_id="vapi-call-unknown"))
    assert response.status_code == 200 and response.json() == {"status": "unmatched"}
    with session_factory() as session:
        receipt = session.scalar(select(WebhookReceipt))
        assert receipt.status == "unmatched" and receipt.provider_call_id == "vapi-call-unknown"
    assert count(session_factory, QualificationResult) == 0
    assert lead_status(session_factory, lead_id) == "call_in_progress"


def test_late_report_for_finished_lead_is_ignored(client, session_factory):
    lead_id = pending_lead(session_factory)
    with session_factory() as session:
        session.get(Lead, lead_id).status = "call_failed"
        session.scalar(select(CallAttempt)).status = "failed"
        session.commit()
    response = post_webhook(client, report("end_of_call_hot"))
    assert response.json() == {"status": "ignored"}
    assert count(session_factory, QualificationResult) == 0
    assert lead_status(session_factory, lead_id) == "call_failed"


def test_report_for_demo_lead_is_ignored(client, session_factory):
    lead_id = create_demo_lead(client, COLD)
    start(client, lead_id)
    with session_factory() as session:
        call_id = session.scalar(select(CallAttempt)).provider_call_id
        # Even if a demo lead were somehow left pending, a webhook must not touch it.
        session.get(Lead, lead_id).status = "call_in_progress"
        session.scalar(select(CallAttempt)).status = "in_progress"
        session.commit()
    assert post_webhook(client, report("end_of_call_hot", call_id=call_id)).json() == {"status": "ignored"}
    assert lead_status(session_factory, lead_id) == "call_in_progress"


def test_no_answer_report_marks_lead_unreached(client, session_factory):
    lead_id = pending_lead(session_factory)
    assert post_webhook(client, report("end_of_call_no_answer")).json() == {"status": "processed"}
    assert lead_status(session_factory, lead_id) == "unreached"
    with session_factory() as session:
        assert session.scalar(select(CallAttempt)).status == "no_answer"
        assert session.scalar(select(QualificationResult)).score_band == "unreached"
    assert client.get(f"/api/v1/leads/{lead_id}/viewing").status_code == 404


def test_opt_out_report_suppresses_and_blocks_next_call(client, session_factory):
    lead_id = pending_lead(session_factory, phone=OPT_OUT)
    assert post_webhook(client, report("end_of_call_opt_out")).json() == {"status": "processed"}
    assert lead_status(session_factory, lead_id) == "opted_out"
    with session_factory() as session:
        entries = list(session.scalars(select(SuppressionEntry)))
        assert len(entries) == 1 and entries[0].reason == "opt_out_on_call"
    with pytest.raises(AssertionError, match="blocked"):
        pending_lead(session_factory, phone=OPT_OUT, call_id="vapi-call-0002")


def test_failed_call_report_marks_call_failed(client, session_factory):
    lead_id = pending_lead(session_factory)
    body = report("end_of_call_hot").replace(b"customer-ended-call", b"pipeline-error-openai-llm-failed")
    assert post_webhook(client, body).json() == {"status": "processed"}
    assert lead_status(session_factory, lead_id) == "call_failed"
    assert count(session_factory, QualificationResult) == 0


@pytest.mark.parametrize("old,new", [
    (b'"timeline": "0_3_months"', b'"timeline": "soon"'),
    (b'"budget_min": 430000', b'"budget_min": "lots"'),
    (b'"reached": "yes"', b'"reached": "maybe"'),
])
def test_unusable_report_fails_without_guessing(client, session_factory, old, new):
    lead_id = pending_lead(session_factory)
    body = report("end_of_call_hot").replace(old, new)
    assert post_webhook(client, body).json() == {"status": "processed"}
    assert lead_status(session_factory, lead_id) == "call_failed"
    assert count(session_factory, QualificationResult) == 0
    events = [e["event_type"] for e in client.get(f"/api/v1/leads/{lead_id}/activity").json()]
    assert events[-1] == "call_result_invalid"


def test_missing_ai_disclosure_flags_and_creates_no_viewing(client, session_factory):
    lead_id = pending_lead(session_factory)
    # The assistant skipped the disclosure line; the model output cannot override this.
    body = report("end_of_call_hot").replace(
        b"this is an AI assistant calling about", b"I am calling about")
    post_webhook(client, body)
    state = client.get(f"/api/v1/leads/{lead_id}/workflow").json()
    assert state["workflow_status"] == "qualified"
    assert state["compliance_flags"] == ["ai_disclosure_missing"]
    assert client.get(f"/api/v1/leads/{lead_id}/viewing").status_code == 404


def test_structured_output_missing_parks_lead_in_needs_review(client, session_factory):
    lead_id = pending_lead(session_factory)
    body = report("end_of_call_hot")
    payload = json.loads(body)
    payload["message"]["artifact"]["structuredOutputs"]["so_test"]["result"] = None
    assert post_webhook(client, json.dumps(payload).encode()).json() == {"status": "processed"}
    assert lead_status(session_factory, lead_id) == "needs_review"
    assert count(session_factory, QualificationResult) == 0
    with session_factory() as session:
        assert session.scalar(select(CallAttempt)).status == "completed"
    events = [e["event_type"] for e in client.get(f"/api/v1/leads/{lead_id}/activity").json()]
    assert events[-1] == "structured_output_missing"
    assert client.get(f"/api/v1/leads/{lead_id}").json()["status"] == "needs_review"


def test_structured_output_missing_id_parks_lead_in_needs_review(client, session_factory, monkeypatch):
    lead_id = pending_lead(session_factory)
    monkeypatch.setattr(settings, "vapi_structured_output_id", "so_other")
    post_webhook(client, report("end_of_call_hot"))
    assert lead_status(session_factory, lead_id) == "needs_review"
    assert count(session_factory, QualificationResult) == 0


def test_webhook_never_dispatches_a_call(client, session_factory, monkeypatch):
    from backend.app.api import routes
    calls = []

    class Spy:
        mode = "vapi"

        def start_qualification_call(self, lead, *, knowledge_context=""):
            calls.append(1)

    monkeypatch.setattr(routes, "provider", Spy())
    lead_id = pending_lead(session_factory)
    post_webhook(client, report("end_of_call_hot"))
    assert calls == []
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(CallAttempt)) == 1
    # start-qualification after the result is still a no-op.
    assert start(client, lead_id)["workflow_status"] == "completed" and calls == []


# --- privacy ----------------------------------------------------------------

def test_transcript_and_phone_never_logged_audited_or_stored(client, session_factory, caplog):
    lead_id = pending_lead(session_factory)
    with caplog.at_level(logging.DEBUG):
        post_webhook(client, report("end_of_call_hot"))
        post_webhook(client, report("end_of_call_hot"))  # duplicate path too
        post_webhook(client, report("end_of_call_hot", call_id="vapi-unknown"))
        activity = client.get(f"/api/v1/leads/{lead_id}/activity").text
        artifact = client.get(f"/api/v1/leads/{lead_id}/call-artifact").json()
    assert "Vapi webhook handled status=processed" in caplog.text  # capture is live
    assert "Vapi webhook duplicate ignored" in caplog.text
    assert "TRANSCRIPT-MARKER" not in caplog.text and HOT not in caplog.text
    assert WEBHOOK_SECRET not in caplog.text
    assert "TRANSCRIPT-MARKER" not in activity and HOT not in activity
    # The transcript is kept for review, only behind the call-artifact endpoint.
    assert "TRANSCRIPT-MARKER" in artifact["transcript"]
    with session_factory() as session:
        for event in session.scalars(select(AuditEvent)):
            blob = repr(event.safe_payload)
            assert "TRANSCRIPT-MARKER" not in blob and HOT not in blob and "Fictional" not in blob
        for receipt in session.scalars(select(WebhookReceipt)):
            assert "TRANSCRIPT-MARKER" not in repr(vars(receipt))
        summary = session.scalar(select(QualificationResult)).summary
        assert "TRANSCRIPT-MARKER" not in summary
    assert lead_status(session_factory, lead_id) == "completed"


# --- call artifacts (G4) ------------------------------------------------------

def test_call_artifact_stored_with_result(client, session_factory):
    lead_id = pending_lead(session_factory)
    assert client.get(f"/api/v1/leads/{lead_id}/call-artifact").status_code == 404
    post_webhook(client, report("end_of_call_hot"))
    artifact = client.get(f"/api/v1/leads/{lead_id}/call-artifact").json()
    assert artifact["ended_reason"] == "customer-ended-call"
    assert artifact["duration_seconds"] == 192 and artifact["cost_usd"] == "0.2100"
    assert artifact["started_at"].startswith("2026-11-27T10:00:00")
    assert artifact["recording_url"] == "https://storage.vapi.example/rec_fixture_001.wav"
    assert artifact["disclosure_version"] == "v1"
    assert artifact["transcript"].startswith("AI: Hello Fictional")
    with session_factory() as session:
        stored = session.scalar(select(CallArtifact))
        assert stored.call_attempt_id == session.scalar(select(CallAttempt)).id
        assert "X-Amz-Signature" not in repr(vars(stored))  # presigned URL never stored


def test_call_artifact_is_agency_scoped(client, session_factory):
    lead_id = pending_lead(session_factory)
    post_webhook(client, report("end_of_call_hot"))
    with session_factory() as session:
        agency_id = session.get(Lead, lead_id).agency_id
    assert client.get(f"/api/v1/leads/{lead_id}/call-artifact?agency_id={agency_id}").status_code == 200
    assert client.get(f"/api/v1/leads/{lead_id}/call-artifact?agency_id=other").status_code == 404


def test_call_artifact_hidden_in_portfolio_mode(client, session_factory, monkeypatch):
    lead_id = pending_lead(session_factory)
    post_webhook(client, report("end_of_call_hot"))
    monkeypatch.setattr(settings, "portfolio_demo_only", True)
    assert client.get(f"/api/v1/leads/{lead_id}/call-artifact").status_code == 403


def test_call_artifact_kept_for_needs_review_and_no_answer(client, session_factory):
    review = pending_lead(session_factory)
    payload = json.loads(report("end_of_call_hot"))
    payload["message"]["artifact"]["structuredOutputs"] = {}
    post_webhook(client, json.dumps(payload).encode())
    assert client.get(f"/api/v1/leads/{review}/call-artifact").json()["transcript"]
    unreached = pending_lead(session_factory, phone=COLD, call_id="vapi-call-0002")
    post_webhook(client, report("end_of_call_no_answer", call_id="vapi-call-0002"))
    assert client.get(f"/api/v1/leads/{unreached}/call-artifact").json()["ended_reason"] == (
        "customer-did-not-answer")


def test_call_artifact_not_written_for_ignored_or_duplicate(client, session_factory):
    pending_lead(session_factory)
    post_webhook(client, report("end_of_call_hot"))
    post_webhook(client, report("end_of_call_hot"))
    post_webhook(client, report("end_of_call_hot", call_id="vapi-unknown"))
    assert count(session_factory, CallArtifact) == 1


@pytest.mark.parametrize("url", [
    "https://storage.vapi.example/rec.wav?X-Amz-Signature=abc", "http://storage.vapi.example/rec.wav",
])
def test_call_artifact_drops_signed_or_plain_http_recording_url(client, session_factory, url):
    lead_id = pending_lead(session_factory)
    payload = json.loads(report("end_of_call_hot"))
    payload["message"]["artifact"]["recordingUrl"] = url
    post_webhook(client, json.dumps(payload).encode())
    assert client.get(f"/api/v1/leads/{lead_id}/call-artifact").json()["recording_url"] is None


# --- graph-level resume guards ----------------------------------------------

def _resume(session_factory, lead_id, outcome):
    from backend.app.agent.graph import LeadAgent
    from backend.app.agent.nodes import AgentDependencies
    from backend.app.api.webhooks import _NoDispatch
    with session_factory() as session:
        agent = LeadAgent(AgentDependencies(session, _NoDispatch()))
        _, observed = agent.run_with_transitions(LeadAgent.resume_state(lead_id, outcome))
        session.commit()
        return observed


def test_resume_with_other_call_id_changes_nothing(session_factory):
    from backend.app.providers.calls.base import QualificationOutcome
    lead_id = pending_lead(session_factory)
    outcome = QualificationOutcome(call_status="completed", provider_call_id="someone-else", reached="yes")
    assert _resume(session_factory, lead_id, outcome) == ["call_in_progress"]
    assert lead_status(session_factory, lead_id) == "call_in_progress"
    assert count(session_factory, QualificationResult) == 0


def test_resume_with_pending_status_fails_instead_of_looping(session_factory):
    from backend.app.providers.calls.base import QualificationOutcome
    lead_id = pending_lead(session_factory)
    outcome = QualificationOutcome(call_status="ringing", provider_call_id="vapi-call-0001")
    assert _resume(session_factory, lead_id, outcome) == ["call_failed"]


def test_resume_on_finished_lead_is_noop(client, session_factory):
    lead_id = pending_lead(session_factory)
    post_webhook(client, report("end_of_call_hot"))
    from backend.app.providers.calls.base import QualificationOutcome
    outcome = QualificationOutcome(call_status="completed", provider_call_id="vapi-call-0001")
    assert _resume(session_factory, lead_id, outcome) == ["completed"]
    assert count(session_factory, QualificationResult) == 1
