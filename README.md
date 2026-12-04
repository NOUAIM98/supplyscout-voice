# LeadVoice

> Speed-to-lead for real-estate agencies: an AI voice assistant calls a new enquiry,
> qualifies it, and hands the agent a deterministic, explainable score.

*Working name — replace before launch.* LeadVoice is a remodel of the SupplyScout Voice
backend (FastAPI + LangGraph). SupplyScout called many suppliers and ranked quotes
across them; LeadVoice calls **one lead** and scores that lead on an absolute scale.

**Status:** Phase 1 (lead domain, fake provider) and Phase 2 (Vapi adapter + call-result
webhook) are built. Live calls stay off until you configure Vapi *and* pass every live
guard (see [Vapi (Phase 2)](#vapi-phase-2)). The `frontend/` folder is still the
SupplyScout UI and is stale until Phase 5. `ARCHITECTURE.md` and `MVP.md`
describe the SupplyScout era.

## Workflow

1. A lead arrives (`POST /api/v1/leads`, or `POST /api/v1/demo/leads` for fictional demo leads)
   with **consent evidence** (given, text version, capture time, source).
2. An explicit trigger (`POST /api/v1/leads/{id}/start-qualification`) runs the LangGraph workflow.
   Automatic triggering on intake is Phase 3.
3. `check_call_allowed` — the fail-closed call guard (below). Blocked → `blocked`, no call attempt.
4. `dispatch_qualification_call` — one idempotent attempt (`leadvoice:qualification:{lead_id}`),
   with optional bounded RAG context.
   With Vapi the call is asynchronous: the lead waits in `call_in_progress` until the
   end-of-call webhook resumes the graph at `receive_call_result`.
5. `store_qualification` → `score_lead` — deterministic rubric (`backend/app/domain/scoring.py`).
6. `request_viewing` when the lead asked for one, then `complete`.

Statuses: `lead_received → call_queued → call_in_progress → qualified | unreached | call_failed
→ viewing_requested → completed`, plus terminal `blocked`, `opted_out` and `needs_review`
(Vapi call connected but no structured output: a human reviews the call artifact).

The graph is re-entered per HTTP call; state is rebuilt from the database and routed from
`START`. Calling `start-qualification` again is a no-op: no second attempt, no second result.

## Scoring (v1)

| Factor | Points |
|---|---|
| Timeline | 0–3 mo 30 · 3–6 mo 20 · 6–12 mo 10 · 12+ / unknown 0 |
| Financing | cash 25 · pre-approved 25 · needs mortgage 10 · unknown 0 |
| Budget | confirmed & overlaps listing (or no listing range) 20 · confirmed, no overlap 5 · unknown / currency mismatch 0 |
| Area stated | ≥1 area 10 |
| Decision maker | yes 5 |
| Viewing requested | yes 10 |

Bands (first match wins): opt-out → `do_not_contact`; wrong number → `invalid`; not reached
→ `unreached`; ≥70 `hot`; 40–69 `warm`; <40 `cold`. Unknown always scores 0 with an explicit
"unknown" reason — nothing is inferred, and no LLM is involved in scoring.

## Safety

The call guard (`backend/app/providers/calls/guard.py`) checks, in order:

1. Demo leads never reach a live provider.
2. Live mode only: `PORTFOLIO_DEMO_ONLY=false`, a live provider selected, `LIVE_CALLS_ENABLED=true`.
3. Phone is E.164.
4. Consent given **and** consent capture time and text version recorded.
5. Lead not opted out and phone not on the agency's suppression list.
6. Live mode only: lead country in `ALLOWED_CALL_COUNTRIES` (empty by default → nothing allowed).
7. Live mode only, outside production: phone in `ALLOWED_CALL_RECIPIENTS` (pilot allowlist).

Checks 3–5 also apply to the fake provider, so the tests exercise the real gate. A blocked
call creates no `CallAttempt` and records a `call_blocked` audit event holding only the reason code.

Also:

- An opt-out during a call adds a per-agency `SuppressionEntry` and sets `opted_out_at`;
  later leads with that phone at that agency are blocked.
- A reached call where the AI disclosure was not delivered is stored and scored, flagged
  (`compliance_flag_ai_disclosure_missing`), and creates **no** viewing.
- Audit payloads, logs and the activity feed never contain raw phone numbers, emails, names
  or transcripts. Lead responses return the phone masked.
- `PORTFOLIO_DEMO_ONLY=true` by default: only fictional demo leads are readable.
- RAG is `disabled` by default. Retrieved context is framed as data, not authority: unknown
  stays unknown, and the assistant never commits on the agency's behalf.

## Fake provider scenarios

Demo leads only accept fictional `+1202555010X` numbers. The last digit selects the scenario:

| Number | Outcome | Final status | Band |
|---|---|---|---|
| `+12025550101` | cash, 0–3 months, budget fits, 2 areas, decision maker, viewing requested | `completed` (+ viewing) | hot (100) |
| `+12025550102` | needs mortgage, 3–6 months, budget confirmed, 1 area | `completed` | warm (60) |
| `+12025550103` | 12+ months, unknown financing | `completed` | cold (0) |
| `+12025550104` | no answer | `unreached` | unreached |
| `+12025550105` | opt-out during call | `opted_out` | do_not_contact |
| `+12025550106` | wrong number | `completed` | invalid |
| `+12025550107` | AI disclosure **not** delivered (provider bug fixture) | `qualified` (flagged, no viewing) | hot |
| any other | call failed | `call_failed` | — |

### What is simulated

With the fake provider, everything about the call. There is no ElevenLabs, WhatsApp, email,
calendar, CRM or Facebook integration. Viewing slots are free text from the (fake) call; an
agent confirms them. No retries, quiet hours, duplicate-lead handling or auth yet (Phase 3+).

## API

`GET /health`, `GET /api/v1/runtime`, `POST /api/v1/leads`, `POST /api/v1/demo/leads`,
`GET /api/v1/leads/{id}`, `POST /api/v1/leads/{id}/start-qualification`,
`GET /api/v1/leads/{id}/{workflow|activity|call-attempts|qualification|viewing|call-artifact}`,
`POST /api/v1/leads/{id}/sync-call`, `POST /api/v1/webhooks/vapi` (Vapi only; HMAC-signed).

Every lead route accepts an optional `agency_id` query parameter; a mismatch returns 404.

## Vapi (Phase 2 + 2.1)

`CALL_PROVIDER_MODE=vapi` selects `backend/app/providers/calls/vapi.py`. The app refuses to
start in that mode unless `VAPI_API_KEY`, `VAPI_ASSISTANT_ID`, `VAPI_PHONE_NUMBER_ID`,
`VAPI_STRUCTURED_OUTPUT_ID` and `VAPI_WEBHOOK_HMAC_SECRET` are set and `VAPI_BASE_URL` is
https. Even then a call is placed only when every guard passes: `PORTFOLIO_DEMO_ONLY=false`,
`LIVE_CALLS_ENABLED=true`, the lead's country in `ALLOWED_CALL_COUNTRIES`, and (outside
`APP_ENV=production`) the number in `ALLOWED_CALL_RECIPIENTS`. Demo leads always use the
fake provider.

Flow: `start-qualification` locks the lead row and calls `POST https://api.vapi.ai/call`
(with the versioned disclosure as `firstMessage`) → attempt `in_progress` with Vapi's call
id, lead `call_in_progress` → Vapi posts `end-of-call-report` → HMAC checked → receipt
deduplicated → lead locked → result read from `artifact.structuredOutputs` → graph resumed
→ call artifact stored in the same transaction.

**Webhook signature.** `x-signature` must be hex HMAC-SHA256 of
`f"{x-timestamp}.{raw body}"` with `VAPI_WEBHOOK_HMAC_SECRET`, checked on the raw bytes
before JSON parsing, in constant time. `x-timestamp` may be Unix seconds or milliseconds
(values ≥ 10^11 are read as milliseconds) and must be within
`VAPI_WEBHOOK_MAX_SKEW_SECONDS` (default 900) of now; keep that above the total retry delay
of `server.backoffPlan`, because retries reuse the original timestamp.

| Webhook case | Response | Effect |
|---|---|---|
| no HMAC secret configured | 503 | nothing stored |
| body over 1 MB (1,000,000 bytes) | 413 | nothing stored, nothing parsed |
| bad / missing signature or timestamp, stale or future timestamp | 401 | nothing stored |
| other Vapi event types | 200 `ignored` | nothing stored |
| `status-update` | 200 `recorded` (`ignored` once the attempt is terminal) | receipt `f"{call.id}:status-update:{status}"`; never changes the attempt or lead |
| replay or concurrent duplicate (same event, same body hash) | 200 `duplicate` | nothing changes |
| same event, different body hash | 200 `conflict` | audit `webhook_payload_conflict` (event name only); original data unchanged |
| unknown call id, one recent `dispatch_unknown` attempt for that number | 200 `processed` | attached, then as below |
| unknown call id otherwise | 200 `unmatched` | receipt kept |
| lead no longer `call_in_progress` | 200 `ignored` | receipt kept |
| no answer / busy / voicemail | 200 `processed` | `unreached` |
| unknown or error `endedReason` | 200 `processed` | `call_failed`; the raw value is in the audit payload only if it matches `^[a-z0-9.-]{1,80}$` |
| connected, structured output missing or `result: null` | 200 `processed` | `needs_review`, no result |
| connected, a field out of enum / wrong type / out of range | 200 `processed` | that field becomes `unknown`/None (areas `[]`), the rest is stored and scored; audit `structured_output_field_coerced {"fields": [names]}` |
| connected, `opt_out_requested` or `wrong_number` unreadable | 200 `processed` | `needs_review`, no result (no safe default); audits `structured_output_field_coerced` + `structured_output_safety_field_invalid` |
| connected, `result` is not a JSON object | 200 `processed` | `call_failed` (`call_result_invalid`) |
| valid data | 200 `processed` | stored, scored, viewing, completed |

**Disclosure** (`ai_disclosure_delivered`, `recording_notice_delivered`) is computed only
from the first assistant turn in `artifact.messages` against the versioned templates in
`backend/app/providers/calls/disclosure.py`; model output cannot set it.

**Call artifacts.** Ended reason, timing, cost, transcript and the private (non-presigned)
recording URL go to `call_artifacts`, readable at `GET /api/v1/leads/{id}/call-artifact`.
They never appear in logs, audit payloads or `activity`; the receipt keeps only a SHA-256.

**Create-call timeouts.** If the request may have reached Vapi (read timeout, dropped
connection), the attempt becomes `dispatch_unknown` and the lead stays `call_in_progress`;
nothing is retried. A later report with an unknown call id is attached to it when it is the
only such attempt for that number and phone number id, under 30 minutes old. Errors before
sending, 4xx/5xx and a missing id stay `call_failed`, audited as `call_dispatch_failed`
with `{"reason": "not_sent" | "http_4xx" | "http_5xx" | "invalid_response" | "missing_id"}`.

**Reconciliation.** Vapi sends the report once unless `server.backoffPlan` says otherwise.
`POST /api/v1/leads/{id}/sync-call` (attempt older than 15 minutes, with a call id) fetches
`GET /call/{id}` and, if ended, processes it exactly like the webhook with the same dedup
key. `dispatch_unknown` without a call id returns 409 `dispatch_unknown_without_call_id`:
resolving those is the Phase 3 sweep. A sync receipt hashes the fetched call, not a webhook
body, so it is stored as `sync_<status>` and a later webhook for that call is a `duplicate`,
not a `conflict`.

**Operator smoke test** (`backend/poc/vapi_smoke_call.py`, never run by the tests). Places one
real call to a number passed as an argument, only with `CALL_PROVIDER_MODE=vapi`,
`LIVE_CALLS_ENABLED=true`, `PORTFOLIO_DEMO_ONLY=false`, the number in
`ALLOWED_CALL_RECIPIENTS`, and the operator typing exactly `CALL <last 4 digits>`. It creates
a manual lead with `consent_source="operator_smoke_test"` and dispatches through the normal
guarded workflow. Any refusal exits 2 before any database write or HTTP request.

Assistant prompt and setup: `docs/VAPI_ASSISTANT.md`. Structured-output schema:
`docs/vapi/structured_output_schema.json` (generated; a test keeps it in sync). Tests use
fictional payloads in `backend/tests/fixtures/vapi/` through `httpx.MockTransport`; an
autouse guard in `backend/tests/conftest.py` fails any test that makes a non-mocked HTTP
request or opens a non-local socket.

## Local setup

```bash
python -m venv backend/.venv
backend/.venv/Scripts/python -m pip install -r backend/requirements.txt   # Windows path
cp backend/.env.example backend/.env
backend/.venv/Scripts/python -m alembic upgrade head    # creates backend/leadvoice.db
backend/.venv/Scripts/python -m uvicorn backend.app.main:app --reload
```

Try it out (portfolio mode is on by default):

```bash
curl -X POST localhost:8000/api/v1/demo/leads -H "Content-Type: application/json" \
  -d '{"full_name":"Fictional Buyer","phone_e164":"+12025550101","source_ref":"DEMO-LISTING-001","listing_price_min":"420000","listing_price_max":"480000","currency":"USD"}'
curl -X POST localhost:8000/api/v1/leads/<id>/start-qualification
curl localhost:8000/api/v1/leads/<id>/qualification
```

Migrations: `0001_leadvoice_baseline` → `0002_knowledge_chunks` (pgvector on PostgreSQL,
JSON fallback on SQLite; downgrade never drops the `vector` extension) →
`0003_phase2_call_artifacts` (`needs_review` status, `call_artifacts`).

## Verification

```bash
python -m pytest -q backend/tests
```

SQLite in-memory, no network. Set `TEST_DATABASE_URL` in `backend/.env` to a **disposable
local** Postgres (host localhost, database name containing `test`) to also run the Postgres
migration round-trip and the two Postgres concurrency tests; without it they are skipped. `docs/PHASE_1_INVARIANTS.md` maps every
SupplyScout safety test to its LeadVoice replacement.
