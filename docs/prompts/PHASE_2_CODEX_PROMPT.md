# Codex Prompt — Phase 2: Vapi Adapter + Signed End-of-Call Webhook

> Repo: https://github.com/NOUAIM98/leadvoice — branch from `main` (`04ca374`) to `phase-2-vapi`.

---

## 1. Role

You are a senior backend engineer adding a real voice provider (Vapi) behind the existing `CallProvider` boundary, plus a signed, idempotent webhook that completes the lead workflow. You keep every Phase 1 safety property, make the smallest coherent change, never place a real call, and report only what you actually ran.

Do not restart, replace, restore, or overwrite the existing implementation. Inspect the current worktree and previous Codex work first.

## 2. Context and verified current state

Verified on the developer machine at `04ca374`:

- `python -m pytest -q backend/tests` → **167 passed** with `TEST_DATABASE_URL` set to a local Postgres 17 + pgvector container (`localhost:5434/leadvoice_test`); 166 passed + 1 skipped without it.
- `alembic upgrade head` succeeds on Postgres: `0001_leadvoice_baseline` → `0002_knowledge_chunks`.
- Phase 1 state (read `docs/PHASE_1_INVARIANTS.md` and `README.md` first):
  - Tables: `agencies`, `leads`, `suppression_entries`, `qualification_results`, `viewings`, `call_attempts`, `audit_events` (with per-lead `sequence`), `webhook_receipts` (unique `provider + provider_event_id`, **unused so far**), `knowledge_chunks`.
  - `assert_call_allowed` with 7 ordered checks; `call_provider_mode: Literal["fake"]`; fake scenarios by last digit of `+1202555010X`.
  - LangGraph re-entered per request from DB; idempotency key `leadvoice:qualification:{lead_id}`; "unknown provider status stays pending" leaves the lead in `call_in_progress`.
  - `# Phase 3:` markers exist in guard and dispatch — leave them.
- Known gaps this phase must close:
  1. `TEST_DATABASE_URL` is read from `os.environ` only, so the value in `backend/.env` is ignored.
  2. `AuditEvent.sequence` is max+1; concurrent writes for one lead can collide (documented risk from Phase 1.1).

### Vapi facts (from docs.vapi.ai, checked 2026-11-27 — re-check the linked pages before coding and report any difference)

- **Create call:** `POST https://api.vapi.ai/call`, `Authorization: Bearer <private key>`, body `{"assistantId", "phoneNumberId", "customer": {"number": "+E164"}, "assistantOverrides": {...}}`. Response contains the call `id`. `assistantOverrides.variableValues` fills `{{variables}}` in prompts. (https://docs.vapi.ai/calls/outbound-calling)
- **Get call:** `GET https://api.vapi.ai/call/{id}` (use for reconciliation).
- **Envelope:** every server message is `POST {"message": {"type": ..., "call": {...}, ...}}`. `status-update` carries `message.status` ∈ `scheduled|queued|ringing|in-progress|forwarding|ended`. (https://docs.vapi.ai/server-url/events)
- **End-of-call report** (https://docs.vapi.ai/server-url/end-of-call-report):
  - Sent after post-call processing; usually seconds after the call, up to ~10 min for some telephony paths. Calls that never connect still get a report with empty fields. Calls failing before start may get **no** report.
  - Fields: `endedReason`, `startedAt`, `endedAt`, `cost`, `costs`, `call.id` (use for dedup), `artifact.transcript`, `artifact.messages`, `artifact.recordingUrl` (private), `artifact.structuredOutputs` keyed by output id → `{name, result}`; `result` may be `null` when extraction fails. `analysis` is legacy.
  - **No event id.** Duplicates happen; retries are byte-identical. Order vs `status-update` is not guaranteed.
  - **Default: no retry.** Retries only with `server.backoffPlan` (`maxRetries` = total attempts).
  - **Verification:** HMAC custom credential via `server.credentialId`. Defaults: `sha256`, hex, header `x-signature`, timestamp header `x-timestamp`, signed content = `"{timestamp}.{raw_body}"`. Compute on raw bytes before JSON parsing; constant-time compare; reject timestamps outside a window longer than total retry delay (retries reuse the original timestamp).
  - Any `2xx` = success; Vapi waits `server.timeoutSeconds` (default 20 s).

## 3. Objective and acceptance criteria

Make LeadVoice able to dispatch a qualification call through Vapi and complete the workflow from Vapi's signed end-of-call report — exactly once per call, safely under duplicates and concurrency — while every automated test stays offline.

### 3.1 Settings (`backend/app/config.py`)

- `call_provider_mode: Literal["fake", "vapi"]` (default `"fake"`).
- New: `vapi_api_key`, `vapi_base_url` (default `https://api.vapi.ai`), `vapi_assistant_id`, `vapi_phone_number_id`, `vapi_structured_output_id`, `vapi_webhook_hmac_secret`, `vapi_webhook_max_skew_seconds` (default 900, must be > 0), `vapi_request_timeout_seconds` (default 10).
- `test_database_url: str | None` loaded through the same settings class, so `backend/.env` works; tests read it from settings (fall back to env var only if the settings object is not importable).
- **Fail closed at startup:** if `call_provider_mode == "vapi"` and any of key / assistant id / phone number id / structured output id / HMAC secret is missing, app startup raises with a message naming the missing setting (never its value).

**AC-1** Tests cover default fake mode, vapi mode with all settings, and each missing setting failing closed. `TEST_DATABASE_URL` set only in `backend/.env` makes the Postgres tests run (prove with a test that monkeypatches the settings source, not the OS env).

### 3.2 Vapi provider (`backend/app/providers/calls/vapi.py`)

- Use `httpx` (already a dependency). **No new dependencies**, no Vapi SDK.
- Split the protocol into two operations so live calls are asynchronous:
  - `start_qualification_call(lead, *, idempotency_key, knowledge_context="") -> DispatchResult(provider_call_id, status)` — Vapi returns immediately; the outcome arrives via webhook.
  - The fake provider keeps returning a full outcome synchronously (existing behaviour and tests unchanged); dispatch code branches on a `provider.is_async` flag, mirroring how SupplyScout branched on `mode == "calle"`.
- Request body: `assistantId`, `phoneNumberId`, `customer.number`, and `assistantOverrides`:
  - `firstMessage` = repo-versioned disclosure template for the lead's `preferred_language` (see 3.3).
  - `variableValues`: `lead_first_name` (first token of `full_name` only), `agency_name`, `listing_ref`, `language`, `knowledge_context` (bounded, from the existing RAG composition). Never send email, consent metadata, or internal ids except the idempotency key.
- Send the idempotency key in `metadata` **only if** the current API reference confirms a `metadata` field on create-call; otherwise omit it and report that. Correlation never depends on it — it uses the returned call `id` (3.5).
- Persist `provider_call_id` on the `CallAttempt` and **flush/commit before returning**, so a fast webhook can always find the attempt.
- Errors: timeout / 4xx / 5xx / missing `id` → attempt `failed`, lead `call_failed`, audit `call_dispatch_failed` with `{"reason": "<code>"}` only. **No automatic retry** (retries are Phase 3). Log with `mask_phone`; never log the API key, request body, or response body.
- `get_call(provider_call_id)` for reconciliation (3.6).

**AC-2** Tests use `httpx.MockTransport` only: correct URL, headers, and body shape; no email or consent data in the body; `provider_call_id` persisted before return; each error path; a second `start-qualification` makes **zero** HTTP calls. A test asserts the suite makes no real network calls (transport guard that fails on any non-mocked request).

### 3.3 Disclosure as code (`backend/app/voice/disclosures.py`)

- One template per language (`en`, `fr`, `ar`), each stating: caller is an AI assistant, acting for `{agency_name}`, the call is recorded, and the lead can ask to stop being called. Version constant `DISCLOSURE_VERSION = "v1"`. Arabic text is Modern Standard Arabic for now (Darija is a later decision); mark it `# needs native review`.
- **`ai_disclosure_delivered` and `recording_notice_delivered` are computed deterministically**, not taken from the model: true only if the **first assistant turn** in `artifact.messages` (normalised: case-folded, whitespace-collapsed, punctuation-stripped) contains the disclosure's required key phrases for that language. The structured output's own claim about disclosure is ignored.

**AC-3** Tests: matching first turn → true; disclosure only in a later turn → false; missing messages → false; each language.

### 3.4 Structured output mapping (`backend/app/providers/calls/vapi_mapping.py`)

- Read `message.artifact.structuredOutputs[settings.vapi_structured_output_id].result`.
- Map into the existing `QualificationOutcome` with **strict validation** (Pydantic model mirroring the Phase 1 enums). Any value outside an enum → `unknown`; wrong types → `unknown`/`None`. Never infer a field that is absent.
- Ship the JSON Schema the Vapi structured output must use at `docs/vapi/structured_output_schema.json`, generated from the same Pydantic model (a test asserts the file equals the generated schema, so they cannot drift).
- `endedReason` mapping table in code (document it): customer-did-not-answer / busy / voicemail → `no_answer`; pipeline or provider errors → `failed`; normal hang-ups → `completed`. Unknown `endedReason` → `failed` with the raw value recorded in the audit payload **only if** it matches `^[a-z0-9.-]{1,80}$`.
- `result` is `null` or the output id is missing on a connected call → **do not store a QualificationResult**; lead status becomes new terminal-for-now status `needs_review`; audit `structured_output_missing`.

**AC-4** Fixture-driven tests (fixtures in `backend/tests/fixtures/vapi/`, all fictional `+1202555010X` numbers): hot, warm, cold, opt-out, wrong number, no-answer (empty report), null result, unknown enum values, unknown `endedReason`. Scores must equal the Phase 1 fake-provider scores for equivalent inputs.

### 3.5 Webhook (`POST /api/v1/webhooks/vapi`)

Processing order — each step is a separate, tested function:

1. Read **raw body** bytes. Reject > 1 MB with 413.
2. Verify HMAC: `hex(hmac_sha256(secret, f"{x-timestamp}.{raw_body}"))` vs `x-signature`, `hmac.compare_digest`. Missing/invalid → **401**, no DB write except a counter-free log line. Timestamp outside `±vapi_webhook_max_skew_seconds` → 401. Accept timestamp in seconds or milliseconds (detect by magnitude) and document it.
3. Parse JSON; malformed → 400.
4. Dedup key: `provider_event_id = f"{call.id}:{message.type}"` for `end-of-call-report`; `f"{call.id}:status-update:{status}"` for `status-update`. Other message types → 200, ignored, no receipt.
5. **Single transaction:** insert `WebhookReceipt(provider="vapi", provider_event_id, provider_call_id, payload_hash=sha256(raw_body))`. On unique-violation: if hash equal → 200 duplicate (no-op); if hash differs → 200, audit `webhook_payload_conflict` on the lead (if found), do not apply.
6. Find the `CallAttempt` by `provider_call_id`. Not found → receipt status `unmatched`, 200 (never 404 — Vapi would only log it).
7. **Lock the lead row** (`SELECT … FOR UPDATE` via `with_for_update()`) before any workflow/audit write. Re-enter the LangGraph workflow from DB state.
8. `status-update`: map to attempt status; **never move a terminal attempt backward** (`completed|no_answer|failed` are terminal). `ended` alone does not complete the workflow — only the end-of-call report does (order is not guaranteed).
9. `end-of-call-report`: store a `CallArtifact` (3.7), map outcome (3.4), compute disclosure flags (3.3), then run the existing `store_qualification → score_lead → request_viewing → complete` path. Opt-out creates the `SuppressionEntry` exactly as in Phase 1.
10. Mark receipt `processed` with `processed_at`. Respond **200 within the request**; no background tasks.

The same lead row lock is also taken in the dispatch path, so dispatch and webhook for one lead serialise. `AuditRepository.record` must be called only while the lead lock is held in these paths; keep the max+1 sequence, now protected by the lock.

**AC-5** Tests (SQLite unless marked):
- valid signature → processed; tampered body, wrong secret, missing headers, stale timestamp, future timestamp → 401 with zero rows written;
- duplicate identical report → one receipt, one result, one viewing, one suppression, second response 200;
- same `call.id`, different body → `webhook_payload_conflict`, original data unchanged;
- `status-update: ended` before the report → lead still `call_in_progress` until the report; report before `status-update` → final state identical;
- terminal attempt never regresses on a late `status-update: in-progress`;
- unmatched `call.id` → 200, receipt `unmatched`, no lead touched.
- **Postgres-only (`TEST_DATABASE_URL`):** two threads deliver the identical report concurrently → exactly one `QualificationResult`, one processed receipt, both responses 2xx, audit sequences contiguous with no duplicates. Plus: dispatch and webhook for the same lead concurrently → no `IntegrityError` escapes.

### 3.6 Reconciliation (fallback for "no report")

- `POST /api/v1/leads/{id}/sync-call`: if the lead's attempt is non-terminal and older than 15 minutes, call `get_call`; if Vapi reports the call ended, build the same outcome via 3.4 from the call object and process it through the **same** function as the webhook (dedup key `f"{call.id}:end-of-call-report"`, receipt payload hash of the fetched JSON). Younger than 15 minutes → 409 "too early". Fake mode → 409.
- No scheduler in this phase; document that Phase 3 adds a periodic sweep.

**AC-6** Tests: reconciliation completes a stuck lead once; a webhook arriving after reconciliation is a duplicate no-op; < 15 min → 409.

### 3.7 Call artifacts (migration `0003`)

- `call_artifacts`: `id`, `call_attempt_id` (FK, unique), `ended_reason`, `started_at`, `ended_at`, `duration_seconds`, `cost_usd` (Numeric 10,4), `transcript` (Text), `recording_url` (Text, nullable — Vapi-private URL, never a presigned one), `disclosure_version`, `created_at`.
- Add `needs_review` to the lead status CHECK. Keep CHECK constraints and the SQLite/Postgres pattern from Phase 1.
- Transcript is personal data: never in logs, audit payloads, or the `activity` endpoint. Exposed only by `GET /api/v1/leads/{id}/call-artifact` (agency-scoped like other lead routes; phone masked in any echo).

**AC-7** Migration round-trip (SQLite + Postgres) passes through `0003`; artifact endpoint returns the transcript and recording URL; activity endpoint contains neither.

### 3.8 Guard and runtime

- `assert_call_allowed` unchanged in order and semantics; live checks now apply to `call_provider_mode == "vapi"`. Remove the Phase 1 test-only "forced live" hack and test against real `"vapi"` mode with a mocked transport.
- `GET /api/v1/runtime` adds `call_provider_mode` and `live_calls_enabled` only — never ids, keys, or numbers.

**AC-8** All Phase 1 guard tests pass in `"vapi"` mode; demo leads still always use the fake provider even when the app runs in `"vapi"` mode.

### 3.9 Manual smoke script (for the human, not for you)

- `backend/poc/vapi_smoke_call.py`: places **one** call to a number passed as an argument, only if: `CALL_PROVIDER_MODE=vapi`, `LIVE_CALLS_ENABLED=true`, `PORTFOLIO_DEMO_ONLY=false`, the number is in `ALLOWED_CALL_RECIPIENTS`, and the operator types the exact confirmation `CALL <last 4 digits>`. It creates a manual lead with explicit consent fields marked `consent_source="operator_smoke_test"`.
- **You must not run it.** A test verifies it refuses without the confirmation and makes no HTTP request.

## 4. Constraints and non-goals

- **Never place a real call or send any request to api.vapi.ai.** All tests offline with `httpx.MockTransport`. No real keys, ids, or phone numbers anywhere — only `+1202555010X` and obvious placeholders like `vapi-test-key`.
- Do not create or modify anything in the Vapi dashboard; do not run the smoke script; no push, no deploy, no remote DB.
- Backend only; `frontend/` untouched.
- No new dependencies. No background workers, Redis, or schedulers.
- Out of scope (later phases): automatic dispatch on lead intake, retries/backoff for unanswered calls, quiet hours, duplicate-lead detection, WhatsApp/email, calendar booking, CRM push, auth, Darija voice.
- Do not weaken, skip, or delete a Phase 1 test. If a Phase 1 test must change because behaviour intentionally changed, name it and justify it in the report and in `docs/PHASE_2_NOTES.md`.
- Small, reviewable commits on `phase-2-vapi`; no force-push, no history rewrite.

## 5. Execution approach

1. Read `README.md`, `docs/PHASE_1_INVARIANTS.md`, all of `backend/app/`, `backend/tests/conftest.py`, `backend/tests/helpers.py`. Run the suite with and without `TEST_DATABASE_URL`; record both counts.
2. Re-read the four Vapi doc pages linked in section 2; list any difference from this prompt in the report before coding against it.
3. Settings + `TEST_DATABASE_URL` loading + fail-closed startup (3.1).
4. Migration `0003` + `CallArtifact` model (3.7); round-trip on SQLite and Postgres.
5. Disclosure templates + deterministic detection (3.3).
6. Structured-output Pydantic model, schema file, mapping, `endedReason` table (3.4).
7. Vapi provider with MockTransport tests; async dispatch branch; lead row lock in dispatch (3.2).
8. Webhook: verification → dedup → lock → apply, each as its own tested function (3.5).
9. Reconciliation endpoint (3.6).
10. Guard/runtime updates; remove the forced-live hack (3.8).
11. Smoke script with refusal test (3.9).
12. Docs: `docs/PHASE_2_NOTES.md` (Vapi setup checklist for the human — assistant, phone number, structured output from the schema file, HMAC credential, `server.backoffPlan` with `maxRetries >= 3`, server URL; `endedReason` mapping; timestamp-unit decision; any doc differences found), README update.
13. Full verification (section 6).

## 6. Verification requirements

Run and paste real output:

```bash
python -m pytest -q backend/tests                               # with TEST_DATABASE_URL from backend/.env
python -m pytest -q backend/tests -k "webhook or vapi or concurrency or reconcile or disclosure"
python -m pytest -q backend/tests -rs                           # show any skips and reasons
python -m alembic upgrade head && python -m alembic downgrade base && python -m alembic upgrade head   # against leadvoice_test only
grep -rnE "\+[1-9][0-9]{7,14}" backend docs README.md | grep -v "+1202555010"   # expect no matches
grep -rniE "sk_|vapi_[a-z0-9]{20,}|Bearer [A-Za-z0-9]{20,}" backend docs README.md   # expect no matches
python -c "from backend.app.main import app; print(sorted(app.openapi()['paths']))"
```

Also confirm in the report:
- test count before → after; zero skips when `TEST_DATABASE_URL` is set;
- the concurrency tests ran on Postgres (show their names in `-v` output);
- the no-network transport guard is active for the whole suite.

## 7. Final deliverables and reporting

Deliver on branch `phase-2-vapi`: code, migration `0003`, tests and fixtures, `docs/vapi/structured_output_schema.json`, `docs/PHASE_2_NOTES.md`, README update. Do not merge, push, or deploy.

Finish with exactly this report:

```
## Status: PASS | PARTIAL | BLOCKED

### Vapi doc differences found
### Summary of changes
### Files modified / added / removed
### Tests and results
- <command> -> <actual result>
- Before: 167 passed → Now: <n> passed, <k> skipped
### Phase 1 tests changed (name + reason, or "none")
### Risks and limitations
### Human setup checklist (Vapi dashboard + tunnel) — copied from docs/PHASE_2_NOTES.md
### Remaining actions (Phase 3: auto-dispatch on intake, retries/backoff, quiet hours, periodic reconciliation sweep)
```

PASS only if AC-1 … AC-8 are met, the Postgres concurrency tests actually ran, and every command above was run.