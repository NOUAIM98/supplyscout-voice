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

## Original spec check (Phase 2 follow-up)

The original spec is now in the repo (`docs/prompts/PHASE_2_CODEX_PROMPT.md`, added in
`7a81fdf`). The rows above were built from the architecture page because it was missing at
the time. This section re-checks the actual AC-1 … AC-8 and spec sections 3.3, 3.4, 3.5,
3.8 and 3.9. It was checked against `7a81fdf` (end of Phase 2.1).

Status key:
- **met**: already true at `7a81fdf`.
- **missing → fixed**: absent at `7a81fdf`; this follow-up closes it with the test named.
- **deviation**: intentionally different from the spec, with the reason given.

### Items called out in the follow-up prompt

| Item | Code (file:line) | Test | Status |
|---|---|---|---|
| Demo leads always fake in vapi mode; no test-only forced-live hack (AC-8) | `backend/app/providers/calls/guard.py:52` (`is_demo_lead` → `demo_lead_live_provider`) | `test_call_guard.py::test_demo_lead_never_reaches_live_provider`, `test_vapi_provider.py::test_demo_lead_never_uses_vapi_even_in_vapi_mode`, `::test_demo_lead_blocked_if_handed_a_vapi_provider` | guard **met**. The hack was **missing → fixed**: `live_settings()` forced the invalid mode `"live-test"` with `object.__setattr__`. It now builds a real validated `Settings(call_provider_mode="vapi")` (`backend/tests/test_call_guard.py`), and `git grep "live-test\|object.__setattr__" -- backend` finds nothing |
| A status-update never regresses a terminal attempt | `backend/app/api/webhooks.py:167` `handle_status_update`, `:238` `_apply_status_update` (record-only; `TERMINAL_ATTEMPT_STATUSES` `:65`, `:250`) | `test_vapi_webhook.py::test_late_status_update_never_regresses_a_terminal_attempt`, `::test_status_update_ended_before_report_does_not_finish_the_call`, `::test_report_and_status_update_in_either_order_give_identical_state`, `::test_status_update_is_recorded_once_and_changes_nothing` | **missing → fixed** (status-update used to be ignored and not stored) |
| Same call.id, different payload hash → 200 + audit `webhook_payload_conflict`, original unchanged | `backend/app/api/webhooks.py:184` `insert_receipt` (compares `payload_hash` after the unique-key collision; sync receipts `sync_*` `:210`, `:225`) | `test_vapi_webhook.py::test_same_call_id_with_different_body_is_a_conflict`, `test_concurrency_postgres.py::test_concurrent_conflicting_reports_apply_one_and_audit_the_other`, `test_sync_call.py::test_sync_call_completes_stuck_lead_once` (sync → webhook is still `duplicate`) | **missing → fixed** (was `duplicate`, no audit) |
| Body > 1 MB → 413 | `backend/app/api/webhooks.py:60` `MAX_BODY_BYTES = 1_000_000`; checks `:87` (Content-Length), `:90` (raw) | `test_vapi_webhook.py::test_body_just_over_one_megabyte_is_413_and_one_megabyte_is_accepted`, `::test_oversized_body_is_rejected` | **missing → fixed** (the limit was 2 MiB) |
| Suite-wide guard failing any non-mocked HTTP request | `backend/tests/conftest.py:58` autouse `network_guard` (patches `httpx.HTTPTransport`/`AsyncHTTPTransport` and non-loopback `socket.connect`) | `test_network_guard.py::test_network_guard_blocks_real_httpx_request`, `::test_network_guard_blocks_external_socket`, `::test_network_guard_blocks_unmocked_vapi_provider`, `::test_mock_transport_still_works` | **missing → fixed** (the guard was opt-in `no_network`) |
| Runtime endpoint exposes only mode + live flag | `backend/app/api/routes.py:45` `get_runtime` | `test_lead_api.py::test_runtime_endpoint_is_safe` (fake mode), `test_spec_followup.py::test_runtime_endpoint_in_vapi_mode_exposes_only_mode_and_flag` | code **met**; the vapi-mode test was **missing → fixed** |
| `backend/poc/vapi_smoke_call.py` refuses without the exact `CALL <last 4>` and makes no HTTP request (3.9) | `backend/poc/vapi_smoke_call.py:32` `refusal`, `:56` `main`, `:70` exact confirmation | `test_vapi_smoke_call.py::test_smoke_refuses_before_prompt` (5 cases), `::test_smoke_refuses_without_exact_confirmation` (7 cases), `::test_smoke_refusal_makes_no_http_request`, `::test_smoke_unknown_agency_refuses_without_dispatch`, `::test_smoke_confirmed_dispatches_through_guard_with_mocked_vapi` (MockTransport only) | **missing → fixed** (the script did not exist; never run against Vapi) |

### AC-1 … AC-8

| AC | Requirement (summary) | Code (file:line) | Test | Status |
|---|---|---|---|---|
| AC-1 | Vapi settings, fail-closed startup, defaults off | `backend/app/config.py`, `backend/app/providers/calls/factory.py` | `test_vapi_provider.py::test_vapi_settings_default_off`, `::test_factory_refuses_vapi_without_required_setting`, `::test_factory_refuses_blank_secret_and_plain_http` | met |
| AC-1 | Setting name `vapi_request_timeout_seconds` | `backend/app/config.py:55` (was `vapi_timeout_seconds`; `.env.example` updated) | `test_spec_followup.py::test_vapi_request_timeout_setting_name` | missing → fixed |
| AC-1 | `TEST_DATABASE_URL` read from `backend/.env` via the settings source, not the OS env | `backend/app/config.py:33`, `backend/tests/postgres.py:24` | `test_spec_followup.py::test_test_database_url_is_read_from_the_env_file_not_the_os_env` | code met; test missing → fixed |
| AC-2 | MockTransport only; request URL, headers, body; no email or consent data | `backend/app/providers/calls/vapi.py` `call_request` | `test_vapi_provider.py::test_call_request_shape_and_pending_result` | met |
| AC-2 | `provider_call_id` persisted before return | `backend/app/agent/nodes.py:121`; lead lock `backend/app/api/routes.py:102` | `test_concurrency_postgres.py::test_concurrent_dispatch_and_webhook_apply_once` | met |
| AC-2 | 4xx / 5xx / missing id → failed, audit `call_dispatch_failed {"reason": code}` | `backend/app/providers/calls/vapi.py:49` `VapiError.code`, `:61`; `backend/app/agent/nodes.py:32`, `:118` | `test_vapi_provider.py::test_vapi_rejection_audits_reason_code_only`, `::test_vapi_unreachable_audits_not_sent` | missing → fixed (the audit had no reason) |
| AC-2 | Timeout → failed | `backend/app/agent/nodes.py` `DispatchOutcomeUnknown` branch | `test_vapi_provider.py::test_vapi_timeout_is_dispatch_unknown_not_failed` | **deviation**: Phase 2.1 G5 keeps a read timeout as `dispatch_unknown`, because the call may exist. A pre-send connect error is `failed` / `not_sent` |
| AC-2 | A second start-qualification makes zero HTTP calls | `backend/app/api/routes.py:102` lead lock + idempotency key | `test_spec_followup.py::test_second_start_qualification_makes_zero_http_requests` | met; test missing → fixed |
| AC-2 | Transport guard on any non-mocked request | `backend/tests/conftest.py:58` | see above | missing → fixed |
| AC-3 | Disclosure computed from the first assistant turn | `backend/app/providers/calls/disclosure.py:97` | `test_disclosure.py::*` | met |
| AC-3 / 3.3 | Templates name `{agency_name}` and say the lead can ask not to be called | `backend/app/providers/calls/disclosure.py:17` (v2), `:34`; `backend/app/providers/calls/vapi.py:176`, `:188` | `test_disclosure.py::test_disclosure_template_names_agency_and_offers_opt_out`, `test_vapi_provider.py::test_call_request_shape_and_pending_result` | missing → fixed (v1 → v2; v1 was never used on a real call) |
| AC-3 | File `backend/app/voice/disclosures.py` | `backend/app/providers/calls/disclosure.py` | — | deviation (path only) |
| AC-4 | Fixtures: hot, warm, cold, opt-out, wrong number, no-answer, null result, unknown enum, unknown endedReason | `backend/tests/fixtures/vapi/` | `test_vapi_fixtures.py::*` | missing → fixed (warm, cold, wrong number, null result, unknown enum and unknown endedReason added; generated from the fake scenarios) |
| AC-4 | Scores equal the Phase 1 fake-provider scores | — | `test_vapi_fixtures.py::test_vapi_fixture_scores_equal_fake_provider` (warm 60, cold 0, no-answer, opt-out, wrong number), `::test_vapi_hot_fixture_scores_equal_fake_provider` (100 hot) | missing → fixed |
| AC-4 | Unknown endedReason → failed; raw value in the audit only if it matches `^[a-z0-9.-]{1,80}$` | `backend/app/agent/nodes.py:30`, `:147` | `test_vapi_webhook.py::test_unknown_ended_reason_fails_and_audits_only_safe_slugs`, `::test_missing_ended_reason_fails_with_empty_payload` | missing → fixed |
| AC-4 / 3.4 | Out-of-enum or wrong type → unknown/None per field | `backend/app/providers/calls/vapi.py:227` `coerce_result`, `:244` `_outcome`; audit `backend/app/api/webhooks.py:322` | `test_vapi_provider.py::test_structured_output_bad_field_is_coerced_and_rest_kept` (16 cases), `::test_structured_output_several_bad_fields_listed_sorted_by_name`, `::test_structured_output_bad_safety_field_needs_review_not_default`, `test_vapi_webhook.py::test_bad_field_is_coerced_audited_by_name_and_rest_scored`, `::test_bad_safety_field_parks_lead_in_needs_review`, `test_vapi_fixtures.py::test_unknown_enum_fixture_is_coerced_and_scored` | missing → fixed by objective 2 (the whole result used to be rejected as `call_result_invalid`). **Deviation**: an unreadable `opt_out_requested`/`wrong_number` goes to `needs_review`, because `false` is not a safe "unknown" |
| AC-4 | File `vapi_mapping.py` | `backend/app/providers/calls/vapi.py` | — | deviation (name only) |
| AC-5 | Duplicate identical report → one receipt, result, viewing, suppression | `backend/app/api/webhooks.py:184` | `test_vapi_webhook.py::test_replay_is_a_noop`, `test_spec_followup.py::test_duplicate_opt_out_report_creates_one_suppression` | met; opt-out test missing → fixed |
| AC-5 | Same id, different body → `webhook_payload_conflict` | see above | see above | missing → fixed |
| AC-5 | status-update ordering and no regression; dedup key `f"{call.id}:status-update:{status}"` | see above | see above | missing → fixed |
| AC-5 | Postgres: audit sequences contiguous, no duplicates | `backend/app/db/repositories.py:99` under the lead lock | `test_concurrency_postgres.py::_assert_audit_contiguous`, used in all three Postgres tests | missing → fixed |
| AC-5 / 3.5 | > 1 MB → 413 | see above | see above | missing → fixed |
| AC-6 | Reconciliation; a webhook after sync is a duplicate no-op | `backend/app/api/routes.py:150` (`source="sync"`) | `test_sync_call.py::*` | met (now also asserts no conflict audit) |
| AC-7 | Round trip; the artifact endpoint returns transcript and recording URL; activity has neither | `backend/app/api/routes.py` call-artifact route | `test_vapi_webhook.py::test_call_artifact_stored_with_result`, `::test_transcript_and_phone_never_logged_audited_or_stored` | met for the transcript; recording-URL check missing → fixed |
| AC-7 | `recording_url` column type Text | `call_artifacts.recording_url` String(500) | `::test_call_artifact_drops_signed_or_plain_http_recording_url` | deviation: URLs over 500 characters are dropped, never truncated |
| AC-8 | Guard tests in vapi mode; no forced-live hack; demo leads always fake | see above | see above | hack missing → fixed; guard met |
| 3.8 | Runtime adds only `call_provider_mode`, `live_calls_enabled` | `backend/app/api/routes.py:45` | see above | met |
| 3.9 | Smoke script | `backend/poc/vapi_smoke_call.py` | see above | missing → fixed |
| — | `docs/PHASE_2_NOTES.md` deliverable | — | — | not an AC; its content lives in `README.md`, `docs/VAPI_ASSISTANT.md` and this file |
