# Codex Prompt — Phase 2.1: Close the Phase 2 Spec Gaps

> Repo: https://github.com/NOUAIM98/leadvoice — continue on branch `phase-2-vapi` (not pushed).

## 1. Role

Senior backend engineer finishing Phase 2. You audit your own Phase 2 work against its spec, then close the gaps. Do not restart, replace, or overwrite the existing implementation. Inspect the current worktree and the Phase 2 commits first. Never place a real call or send any request to api.vapi.ai.

## 2. Context and verified current state

- Phase 2 report: 246 passed, 1 skipped, branch `phase-2-vapi`, nothing pushed. `docs/leadvoice-architecture.html` is uncommitted.
- The Phase 2 spec is `PHASE_2_CODEX_PROMPT.md` (acceptance criteria AC-1 … AC-8). The report shows these deviations:
  1. Webhook auth uses a shared secret in `x-vapi-secret`, not the specified HMAC.
  2. Vapi request/payload shapes were written from assumption, not from the facts given in the spec.
  3. Transcript and call details are not stored (spec 3.7 `call_artifacts` table and endpoint).
  4. Create-call timeout marks the lead `call_failed` and **discards the real call's result** when it arrives.
  5. Startup check does not require a structured-output id; unclear whether results are read from `artifact.structuredOutputs`.
  6. Unclear whether AI-disclosure detection is deterministic from the transcript (spec 3.3) or taken from model output.
  7. Unclear whether the reconciliation endpoint (spec 3.6) exists.
  8. 1 test skipped — if it is a Postgres concurrency test, the per-lead lock was never verified (spec requires zero skips with `TEST_DATABASE_URL`).
  9. Report did not use the required format.
- Good work to keep: the conftest logging fix and the privacy test that proves logs are captured; receipt-per-call dedup; lead row lock; `receive_call_result` resume node; mapping that never guesses values.

### Vapi facts — verified from docs.vapi.ai on 2026-11-27. Treat as authoritative; do not substitute assumptions.

- **Webhook verification (HMAC custom credential):** defaults are algorithm `sha256`, hex encoding, signature header `x-signature`, timestamp header `x-timestamp`. **Signed content = the timestamp and the raw body joined by a dot: `f"{timestamp}.{raw_body}"`.** Compute from raw bytes before JSON parsing; compare in constant time; reject timestamps outside a window longer than total retry delay (retries reuse the original timestamp). Source: https://docs.vapi.ai/server-url/end-of-call-report
- **End-of-call report fields:** `message.type == "end-of-call-report"`, `endedReason`, `startedAt`, `endedAt` (ISO 8601), `cost`, `costs`, `message.call.id` (use for dedup), `artifact.transcript` (plain text), `artifact.messages` (turns with timing), `artifact.recordingUrl` (private, needs API key), `presigned*Url` fields (temporary — never store), `artifact.structuredOutputs` keyed by structured-output id → `{"name": ..., "result": ...}`, where `result` may be `null` if extraction failed. `analysis` is legacy and empty unless configured.
- **Delivery:** no event id; duplicates and byte-identical retries happen; order vs `status-update` is not guaranteed; default is a single attempt (retries only via `server.backoffPlan`); calls that never connect still get a report; calls that fail before starting may get none.
- **status-update:** `message.status` ∈ `scheduled|queued|ringing|in-progress|forwarding|ended`.
- **Create call:** `POST https://api.vapi.ai/call`, bearer private key, body `assistantId`, `phoneNumberId`, `customer.number`, `assistantOverrides` (with `variableValues`). Response includes the call `id`. **Not verified:** a request-level `metadata` field — do not depend on it.

Canonical fixture shape (use for tests; extend fields, don't rename):

```json
{"message": {
  "type": "end-of-call-report",
  "endedReason": "customer-ended-call",
  "startedAt": "2026-11-27T10:00:00.000Z",
  "endedAt": "2026-11-27T10:03:12.000Z",
  "cost": 0.21,
  "call": {"id": "call_fixture_001", "phoneNumberId": "pn_test", "customer": {"number": "+12025550101"}},
  "artifact": {
    "transcript": "AI: ... User: ...",
    "messages": [{"role": "assistant", "message": "<disclosure text>"}, {"role": "user", "message": "..."}],
    "recordingUrl": "https://storage.vapi.example/rec_fixture_001.wav",
    "structuredOutputs": {"so_test": {"name": "lead_qualification", "result": {"reached": "yes", "timeline": "0_3_months"}}}
  }
}}
```

## 3. Objective and acceptance criteria

**Step 0 — Gap audit first (no code changes):** produce `docs/PHASE_2_GAP_AUDIT.md`, a table with one row per Phase 2 AC (AC-1 … AC-8) and per item 1–9 above: *spec requirement → current code (file:line) → met / partial / missing*. Every later change must reference a row.

Then close these gaps:

**G1 — HMAC webhook verification.** Replace the `x-vapi-secret` check with HMAC exactly as in the facts above. Setting `vapi_webhook_hmac_secret`; keep the 503-when-unconfigured and 401-with-zero-writes behaviour. Timestamp window `vapi_webhook_max_skew_seconds` (default 900); accept seconds or milliseconds (detect by magnitude, document). Remove the shared-secret path entirely (one method, no fallback).
*AC:* valid signature → processed; tampered body, wrong secret, missing either header, stale and future timestamps → 401 with zero rows; signature computed over raw bytes (test with a body whose re-serialised JSON differs from the raw bytes).

**G2 — Structured outputs path.** Read `message.artifact.structuredOutputs[settings.vapi_structured_output_id].result`; add `vapi_structured_output_id` to the fail-closed startup check. Generate `docs/vapi/structured_output_schema.json` from the same Pydantic model the parser validates with; a test asserts the file equals the generated schema. Update `docs/VAPI_ASSISTANT.md` to point to it. Missing id or `result: null` on a connected call → no `QualificationResult`, lead `needs_review`, audit `structured_output_missing` (add `needs_review` to the status CHECK in migration `0003`).
*AC:* fixture tests for present / null / missing id / unknown enum values.

**G3 — Deterministic disclosure.** `ai_disclosure_delivered` and `recording_notice_delivered` are computed only from the **first assistant turn** in `artifact.messages` (case-folded, whitespace-collapsed, punctuation-stripped) containing the language's required key phrases from repo-versioned templates (`en`, `fr`, `ar`; `DISCLOSURE_VERSION = "v1"`; Arabic marked `# needs native review`). The create-call request sends that template as `assistantOverrides.firstMessage`. Any model-reported disclosure value is ignored.
*AC:* first turn matches → true; disclosure only in a later turn → false; no messages → false; one test per language.

**G4 — Call artifacts (migration `0003`).** Table `call_artifacts`: `call_attempt_id` (FK, unique), `ended_reason`, `started_at`, `ended_at`, `duration_seconds`, `cost_usd` Numeric(10,4), `transcript` Text, `recording_url` (non-presigned only), `disclosure_version`, `created_at`. Written in the same transaction as the result. Never in logs, audit payloads, or `activity`. New endpoint `GET /api/v1/leads/{id}/call-artifact`, agency-scoped like other lead routes.
*AC:* round-trip `0003` on SQLite and Postgres; endpoint returns transcript; activity and captured logs contain no transcript text and no phone number (reuse the fixed privacy test).

**G5 — Timeout must not lose a real call.** Create-call timeout or connection error after the request was sent → attempt status `dispatch_unknown`, lead stays `call_in_progress`, audit `call_dispatch_unknown`. A clear 4xx/5xx response or missing `id` → `failed` as now. When a webhook arrives with an unknown `call.id`, try to attach it: exactly **one** attempt in `dispatch_unknown` whose lead phone equals `call.customer.number`, `call.phoneNumberId` equals the configured phone number id, created within the last 30 minutes → store `provider_call_id` on it and process normally. Zero or several candidates → receipt `unmatched`, nothing applied. Attaching happens under the lead row lock.
*AC:* timeout then webhook → lead completes once; two `dispatch_unknown` candidates → unmatched; older than 30 min → unmatched; a second `start-qualification` on a `dispatch_unknown` lead places no call.

**G6 — Reconciliation.** If missing, add `POST /api/v1/leads/{id}/sync-call` per spec 3.6 (attempt non-terminal with a `provider_call_id` and older than 15 min → `GET /call/{id}`; ended → process through the same function as the webhook with dedup key `f"{call.id}:end-of-call-report"`; < 15 min → 409; fake mode → 409). `dispatch_unknown` without a `provider_call_id` → 409 with reason, documented as a Phase 3 sweep item.
*AC:* stuck lead completes once; later webhook is a duplicate no-op.

**G7 — Postgres concurrency actually runs.** `test_database_url` loaded via the settings class so `backend/.env` works. With it set: **0 skipped**. The two concurrency tests from spec AC-5 (identical report twice concurrently; dispatch + webhook concurrently) run on Postgres and pass.
*AC:* `-rs` shows no skips; `-v` output lists both concurrency tests as passed.

**G8 — Architecture doc.** Update `docs/leadvoice-architecture.html` to the final Phase 2 design (HMAC, structured outputs, call artifacts, `dispatch_unknown`, reconciliation). Check it contains no keys, ids, or real numbers, then commit it.

## 4. Constraints and non-goals

- No real calls, no network, no Vapi dashboard changes, no push, no deploy, no remote DB. Only `+1202555010X` numbers and placeholder ids (`pn_test`, `so_test`, `call_fixture_*`).
- No new dependencies; backend only; `frontend/` untouched.
- Do not weaken, skip, or delete tests. If a Phase 1/2 test changes because behaviour intentionally changed (e.g., shared-secret tests replaced by HMAC tests), list it with the reason.
- Out of scope: auto-dispatch on intake, retries, quiet hours, periodic sweep, auth.
- Small commits on `phase-2-vapi`, each naming the G-item it closes.

## 5. Execution approach

1. Read the Phase 2 diff (`git log main..phase-2-vapi`), `docs/VAPI_ASSISTANT.md`, README Vapi section. Run the suite with `-rs` and record which test is skipped and why.
2. Write `docs/PHASE_2_GAP_AUDIT.md` (Step 0). Commit it alone.
3. G7 first (so the Postgres tests run for everything after), then G1, G2, G3, G4, G5, G6, G8.
4. After each G-item, run the full suite.

## 6. Verification requirements

Run with `TEST_DATABASE_URL` in `backend/.env` only (not in the shell), and paste real output:

```bash
python -m pytest -q backend/tests -rs
python -m pytest -v backend/tests -k "concurren"
python -m pytest -q backend/tests -k "hmac or signature or structured or disclosure or artifact or dispatch_unknown or sync_call"
python -m alembic upgrade head && python -m alembic downgrade base && python -m alembic upgrade head   # leadvoice_test only
grep -rnE "\+[1-9][0-9]{7,14}" backend docs README.md | grep -v "+1202555010"
grep -rni "x-vapi-secret" backend    # expect no matches
```

## 7. Final deliverables and reporting

Branch `phase-2-vapi`: gap audit, fixes, migration `0003`, schema file, updated docs, committed architecture HTML. Do not merge, push, or deploy.

Report in exactly this format:

```
## Status: PASS | PARTIAL | BLOCKED

### Gap audit summary (rows that were partial/missing → now)
### Summary of changes (by G-item)
### Files modified / added / removed
### Tests and results
- <command> -> <actual result>
- Before: 246 passed, 1 skipped → Now: <n> passed, 0 skipped
### Tests changed or removed (name + reason)
### Assumptions still unverified against a real call
### Risks and limitations
### Human setup checklist (Vapi dashboard: assistant, phone number, structured output from schema file, HMAC credential, server.backoffPlan maxRetries >= 3, server URL)
```

PASS only if G1–G8 are met, 0 tests are skipped with `TEST_DATABASE_URL` set, and the concurrency tests ran on Postgres.