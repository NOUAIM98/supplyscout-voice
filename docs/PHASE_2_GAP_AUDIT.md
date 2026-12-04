# Phase 2 gap audit (Step 0 of Phase 2.1)

Audited at commit `f5823f5` on `phase-2-vapi`, before any Phase 2.1 change.

## Source of the Phase 2 acceptance criteria

The Phase 2.1 prompt refers to `PHASE_2_CODEX_PROMPT.md` (AC-1 … AC-8). **That file is not in
the repository, the working tree or this machine's user folders.** Phase 2 was built from
the Phase 2 section of `docs/leadvoice-architecture.html` ("Acceptance for Phase 2", six
bullets). The AC rows below use those six bullets, numbered AC-1 … AC-6 in page order.
AC-7 and AC-8 have no recoverable text and are listed as such rather than invented. Spec
sections 3.3, 3.6 and 3.7 are taken from the Phase 2.1 prompt's own description (G3, G6, G4).

Status key: **met** · **partial** · **missing**. "→ G#" names the Phase 2.1 item that closes it.

## Acceptance criteria

| Row | Requirement | Current code (file:line) | Status | Closes |
|---|---|---|---|---|
| AC-1 | `call_provider_mode="vapi"` works only when every live guard passes; pilot allowlist stays on | `backend/app/providers/calls/guard.py:52-83`; factory `backend/app/providers/calls/factory.py:11-22`; tests `backend/tests/test_vapi_provider.py:133` | met (factory check lacks structured-output id) | G2 |
| AC-2 | Bad signature → 401, nothing stored. Replay → one result, one audit trail | Shared secret `backend/app/api/webhooks.py:60-65`; replay `webhooks.py:96-104`; tests `test_vapi_webhook.py:47`, `:120` | partial: no signature, a static secret header | G1 |
| AC-3 | Unknown call id → receipt stored, ignored, no crash | `backend/app/api/webhooks.py:113-116`; test `test_vapi_webhook.py:158` | met | G5 extends (attach to `dispatch_unknown`) |
| AC-4 | Two webhooks for one lead at once → one wins (row lock + unique audit sequence) | Receipt unique key `webhooks.py:96-104`; lead lock `webhooks.py:117-119`; test `test_vapi_webhook.py:140` simulates the loser on SQLite only | partial: lock never exercised on Postgres | G7 |
| AC-5 | Transcript never in logs or audit; only structured fields kept | `webhooks.py:96-109` logs status only; test `test_vapi_webhook.py:271` | met for logs/audit. The newer spec 3.7 wants the transcript **stored** in `call_artifacts` | G4 |
| AC-6 | Recorded fictional payloads, no live call in CI | `backend/tests/fixtures/vapi/*.json`, `httpx.MockTransport` in `backend/tests/vapi_helpers.py` | partial: fixtures use the assumed `analysis.structuredData` shape, not the canonical `artifact.structuredOutputs` shape | G2 |
| AC-7 | (no recoverable text) | — | spec unavailable | — |
| AC-8 | (no recoverable text) | — | spec unavailable | — |

## Reported deviations (items 1–9)

| Row | Requirement | Current code (file:line) | Status | Closes |
|---|---|---|---|---|
| D-1 | HMAC: `x-signature` = hex HMAC-SHA256 of `f"{x-timestamp}.{raw_body}"`, timestamp window | `backend/app/api/webhooks.py:60-65` compares `x-vapi-secret`; setting `config.py:44` | missing | G1 |
| D-2 | Request/payload shapes from verified Vapi facts | Request `vapi.py:95-112` sends unverified `metadata`; parser `vapi.py:115-170` reads `analysis.structuredData` / `analysis.summary` (legacy) | partial | G2, G3, G5 |
| D-3 | `call_artifacts` table + `GET /api/v1/leads/{id}/call-artifact` (spec 3.7) | none | missing | G4 |
| D-4 | Create-call timeout must not lose the real call | `backend/app/agent/nodes.py:88-94` marks any exception `call_dispatch_failed` → lead `call_failed`; late webhook then `ignored` (`webhooks.py:125-129`) | missing | G5 |
| D-5 | Startup requires structured-output id; results from `artifact.structuredOutputs[id].result` | factory `factory.py:11-19` has no such setting; parser `vapi.py:142` | missing | G2 |
| D-6 | Disclosure computed deterministically from the first assistant turn (spec 3.3) | `vapi.py:41-43`, `:152-157` take `ai_disclosure_delivered` from model output | missing | G3 |
| D-7 | Reconciliation `POST /api/v1/leads/{id}/sync-call` (spec 3.6) | none | missing | G6 |
| D-8 | Zero skips with `TEST_DATABASE_URL`; Postgres concurrency verified | Skip is `backend/tests/test_migrations.py:38` (reads `os.environ`, so the value in `backend/.env` is ignored). It is the Postgres migration round-trip, not a concurrency test; no Postgres concurrency test exists | missing | G7 |
| D-9 | Report in the required format | Phase 2 report was free-form | missing | final report |

## Kept as-is (per the Phase 2.1 prompt)

Conftest logger re-enable and the live-capture privacy assertion; one receipt per call
(`provider_event_id = f"{call_id}:end-of-call-report"`); lead row lock; the
`receive_call_result` resume node; mapping that never guesses values.

## Resolution (Phase 2.1)

| Row | Closed by | Commit |
|---|---|---|
| AC-1, D-5 | G2: `VAPI_STRUCTURED_OUTPUT_ID` in the fail-closed startup check | `75805f0` |
| AC-2, D-1 | G1: HMAC-SHA256 over `f"{x-timestamp}.{raw_body}"`, skew window, shared secret removed | `f33af0a` |
| AC-3 | G5 extends it: unknown id attaches to exactly one recent `dispatch_unknown` attempt | `1df1f4a` |
| AC-4, D-8 | G7: `TEST_DATABASE_URL` read via settings; two Postgres concurrency tests; dispatch holds the lead lock | `a0d3f03` |
| AC-5, D-3 | G4: `call_artifacts` + `GET /leads/{id}/call-artifact`; never in logs, audit or activity | `85f3b0b` |
| AC-6, D-2 | G2/G3/G5: canonical fixture shape, `artifact.structuredOutputs`, no `metadata` | `75805f0` |
| D-4 | G5: `dispatch_unknown` | `1df1f4a` |
| D-6 | G3: disclosure from the first assistant turn, versioned templates | `75805f0` |
| D-7 | G6: `POST /leads/{id}/sync-call` | `90fe5b6` |
| D-9 | Phase 2.1 report uses the required format | — |
