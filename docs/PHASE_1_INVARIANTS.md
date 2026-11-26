# Phase 1 — invariant port (SupplyScout → LeadVoice)

Baseline at `d01b8b5`: **108 passed**. This document lists, for every old test, the
invariant it protected and the new test that protects the same (or the LeadVoice
equivalent) invariant. Tests marked **retired** covered CALL-E SDK specifics and
were removed together with `providers/calls/calle.py`; they are named here so the
count difference is fully accounted for.

Gate change: SupplyScout gated calls on *persisted human approval*. LeadVoice gates
on *persisted consent evidence + suppression + E.164 + country/recipient allowlists*.
The gate checks different facts but is not weaker: it is fail-closed, runs before any
`CallAttempt` row is created, and (unlike before) runs for the fake provider too.

## test_phase_a.py

| Old test | Invariant | New home |
|---|---|---|
| test_health_returns_200 | health endpoint 200 | test_lead_api.py::test_health_returns_only_safe_status |
| test_settings_default_to_fake_without_calle_api_key | fake provider by default, no key needed | test_lead_api.py::test_settings_default_to_fake_without_api_key |
| test_fake_provider_performs_no_network_request | fake flow never opens a network socket | test_lead_api.py::test_fake_provider_performs_no_network_request |
| test_create_sourcing_request | intake creates a persisted record | test_lead_api.py::test_manual_lead_create_requires_existing_agency |
| test_approving_quote_calls_returns_three_quotes | explicit trigger produces structured results | test_lead_api.py::test_fake_scenarios_end_to_end |
| test_demo_ranking_is_explainable_and_deterministic | deterministic, explainable output | test_scoring.py::test_scoring_is_deterministic, test_scoring.py::test_reasons_explain_every_factor |
| test_approval_does_not_call_calle_sdk | fake flow never touches a live SDK | test_lead_api.py::test_fake_provider_performs_no_network_request |

## test_phase_b.py

| Old test | Invariant | New home |
|---|---|---|
| test_workflow_pauses_before_quote_approval | workflow never advances without the explicit trigger | test_lead_api.py::test_workflow_waits_for_explicit_start |
| test_quote_approval_ranks_without_selecting | scoring does not take downstream actions by itself | test_lead_workflow.py::test_ai_disclosure_missing_flags_and_creates_no_viewing |
| test_selection_previews_reservation_but_does_not_execute | gated step does not execute a side effect early | test_lead_workflow.py::test_scenario_transitions (viewing only when requested & unflagged) |
| test_reservation_preview_requires_explicit_selection | no skipping ahead | test_lead_workflow.py::test_terminal_statuses_do_not_reenter |
| test_second_approval_completes_fake_reservation | full fake path reaches completed | test_lead_workflow.py::test_scenario_transitions[hot] |
| test_activity_exposes_factual_events_without_sensitive_payloads | activity lists facts, no payloads / PII | test_lead_api.py::test_activity_has_no_sensitive_values |

## test_phase_c1.py

| Old test | Invariant | New home |
|---|---|---|
| test_fake_is_default_and_requires_no_api_key | fake default | test_lead_api.py::test_settings_default_to_fake_without_api_key |
| test_calle_mode_requires_api_key_and_factory_selects_provider | factory selects provider | test_lead_api.py::test_factory_returns_fake_provider |
| test_quote_schema_is_calle_compatible | — | **retired, provider removed** |
| test_create_maps_recipient_schema_metadata_and_stable_idempotency | stable idempotency key | test_lead_workflow.py::test_start_twice_is_noop (key `leadvoice:qualification:{lead_id}`); SDK mapping part **retired** |
| test_french_preflight_payload_is_consent_first_without_sdk_invocation | — | **retired, provider removed** (consent now enforced by guard: test_call_guard.py::test_missing_consent_blocks) |
| test_start_quote_call_executes_create_once | dispatch executes exactly once | test_lead_workflow.py::test_dispatch_executes_exactly_once |
| test_provider_builds_verified_system_trust_http_client | — | **retired, provider removed** |
| test_provider_read_only_goals_path_never_uses_calls_create | — | **retired, provider removed** |
| test_live_poc_requires_exact_manual_confirmation | — | **retired, provider removed** (POC scripts deleted) |
| test_invalid_e164_is_rejected_before_sdk_invocation | invalid E.164 rejected before provider invocation | test_call_guard.py::test_invalid_e164_blocks, test_call_guard.py::test_invalid_e164_rejected_before_provider_invocation |
| test_structured_result_normalizes_and_retains_safe_provider_data | — | **retired, provider removed** |
| test_provider_data_falls_back_to_call_level_terminal_fields | — | **retired, provider removed** |
| test_null_structured_result_preserves_failure_without_guessed_quote | null/garbage result → failure, nothing guessed | test_lead_workflow.py::test_garbage_provider_result_fails_without_guessed_values |
| test_completion_confidence_does_not_change_deterministic_ranking | — | **retired, provider removed** (determinism kept by test_scoring.py::test_scoring_is_deterministic) |
| test_get_and_events_use_stub_only | — | **retired, provider removed** |
| test_reservation_requires_separate_approval_before_sdk_invocation | gate before provider | test_call_guard.py::test_blocked_call_creates_no_attempt_and_audits_reason_only |
| test_stubbed_provider_makes_no_http_request | — | **retired, provider removed** (fake path: test_lead_api.py::test_fake_provider_performs_no_network_request) |

## test_phase_d.py

| Old test | Invariant | New home |
|---|---|---|
| test_request_supplier_and_assignment_persist | intake persists | test_persistence.py::test_lead_and_agency_persist |
| test_quotes_survive_new_session_and_preserve_missing_values | results survive a new session; missing stays unknown | test_persistence.py::test_result_survives_new_session_and_keeps_unknowns |
| test_ranking_reads_persisted_quotes | score read from persisted result | test_persistence.py::test_score_is_persisted_with_version |
| test_selection_and_reservation_status_persist | viewing status persists | test_persistence.py::test_viewing_persists_with_check_constraint |
| test_reservation_still_requires_second_approval | viewing only through the gated path | test_lead_workflow.py::test_ai_disclosure_missing_flags_and_creates_no_viewing |
| test_audit_events_and_call_attempts_are_persisted | audit + attempts persisted | test_persistence.py::test_audit_events_and_call_attempts_persisted |
| test_duplicate_request_supplier_assignment_is_prevented | DB uniqueness of association | test_persistence.py::test_duplicate_suppression_prevented_by_db, test_persistence.py::test_duplicate_qualification_result_prevented_by_db |
| test_duplicate_logical_call_attempt_is_prevented | duplicate logical attempt blocked by DB constraint | test_persistence.py::test_duplicate_logical_call_attempt_prevented_by_db |
| test_full_fake_workflow_persists_without_calle_network | full fake workflow persists without network | test_persistence.py::test_full_fake_workflow_persists_without_network |

## test_phase_e.py

| Old test | Invariant | New home |
|---|---|---|
| test_embeddings_deterministic | deterministic fake embeddings | test_knowledge.py::test_embeddings_deterministic |
| test_chunks_persist_with_model_identity | model identity stored | test_knowledge.py::test_chunks_persist_with_model_identity |
| test_reference_substitution_provenance_and_limit | bounded, provenance-only context, no embeddings leaked | test_knowledge.py::test_listing_specific_provenance_and_limit |
| test_custom_reference_excludes_reference_specific_context_and_has_no_valid_quote | other-listing context excluded | test_knowledge.py::test_other_listing_context_excluded |
| test_configured_top_k (×3) | top-k bounds | test_knowledge.py::test_configured_top_k (×3) |
| test_filters_and_model_isolation | filters + model isolation | test_knowledge.py::test_filters_and_model_isolation |
| test_context_before_preview_and_ids_persist | retrieved ids persisted on the record | test_knowledge.py::test_chunk_ids_persist_on_lead |
| test_rag_ranking_and_unknown_facts_unchanged | RAG never changes facts/score | test_knowledge.py::test_rag_does_not_change_score_or_facts |
| test_preview_does_not_call_even_fake_provider | reading never triggers a call | test_lead_api.py::test_workflow_waits_for_explicit_start |
| test_context_reaches_call_task_without_executing | context reaches the call task, framed as data | test_knowledge.py::test_context_reaches_call_task_as_data |
| test_postgres_boundary_and_ddl | pgvector DDL, Postgres-only repository | test_knowledge.py::test_postgres_boundary_and_ddl |
| test_fake_disabled_in_production | fake RAG refused in production | test_knowledge.py::test_fake_rag_disabled_in_production |
| test_fake_without_api_key | no key needed by default | test_lead_api.py::test_settings_default_to_fake_without_api_key |
| test_reject_live_source_and_bad_embedding | curated-only corpus, embedding validation | test_knowledge.py::test_reject_non_curated_source_and_bad_embedding |
| test_postgres_migration_offline | Postgres offline migration emits extension + vector | test_migrations.py::test_postgres_migration_offline |
| test_alembic_accepts_percent_encoded_database_password | percent-encoded password | test_migrations.py::test_alembic_accepts_percent_encoded_database_password |
| test_sqlite_migration_round_trip | SQLite round-trip | test_migrations.py::test_sqlite_migration_round_trip |
| test_approved_fake_dispatch_receives_preview_context | dispatch receives curated context | test_knowledge.py::test_dispatch_receives_curated_context |

## test_phase_e3.py

| Old test | Invariant | New home |
|---|---|---|
| test_fastembed_provider_returns_valid_384_dimensions | 384-dim FastEmbed | test_knowledge.py::test_fastembed_provider_returns_valid_384_dimensions |
| test_configured_provider_factory | factory | test_knowledge.py::test_configured_provider_factory |
| test_postgres_mode_constructs_real_provider | Postgres mode uses real provider | test_knowledge.py::test_postgres_mode_constructs_real_provider |
| test_postgres_mode_rejects_fake_provider | Postgres rejects fake embeddings | test_knowledge.py::test_postgres_mode_rejects_fake_provider |
| test_production_context_preview_is_safe | production context never leaks embeddings / starts calls | test_knowledge.py::test_production_context_is_safe |
| test_reembedding_is_idempotent_and_preserves_curated_rows | re-embedding idempotent | test_knowledge.py::test_reembedding_is_idempotent_and_preserves_curated_rows |
| test_rag_settings_are_safe_by_default | RAG disabled by default | test_knowledge.py::test_rag_settings_are_safe_by_default |

## test_phase_g1.py

| Old test | Invariant | New home |
|---|---|---|
| test_fake_and_live_guards_default_closed | guards default closed | test_call_guard.py::test_guards_default_closed |
| test_portfolio_mode_blocks_live_calls_before_other_guards | demo-only blocks before other guards | test_call_guard.py::test_portfolio_mode_blocks_live_before_other_checks |
| test_live_guard_fails_closed (×N) | each live precondition fails closed | test_call_guard.py::test_live_provider_not_selected_blocks, ::test_live_calls_disabled_blocks, ::test_country_not_allowed_blocks, ::test_recipient_allowlist_required_outside_production |
| test_guard_rejects_malformed_phone_and_unassigned_supplier | malformed phone rejected | test_call_guard.py::test_invalid_e164_blocks |
| test_guard_requires_persisted_quote_approval | persisted evidence required | test_call_guard.py::test_missing_consent_blocks |
| test_live_disabled_application_dry_run_creates_no_calls | disabled live → no calls | test_lead_workflow.py::test_live_provider_blocked_when_live_disabled_creates_no_calls |
| test_live_dispatch_is_nonblocking_idempotent_and_persists_ids | idempotent, provider id persisted | test_lead_workflow.py::test_start_twice_is_noop |
| test_sync_waits_then_normalizes_once_preserving_unknowns | unknowns preserved | test_persistence.py::test_result_survives_new_session_and_keeps_unknowns |
| test_unknown_provider_status_stays_pending | unknown status stays pending | test_lead_workflow.py::test_unknown_provider_status_stays_pending |
| test_provider_failure_is_persisted_safely | failure persisted | test_lead_workflow.py::test_provider_exception_persisted_without_retry |
| test_ambiguous_dispatch_failure_is_persisted_without_retry | no retry after failure | test_lead_workflow.py::test_provider_exception_persisted_without_retry |
| test_reservation_dispatch_failure_is_logged_safely_without_retry | failure log has no PII | test_lead_workflow.py::test_provider_exception_persisted_without_retry |
| test_reservation_needs_selection_and_separate_approval | gate precedes side effect | test_call_guard.py::test_blocked_call_creates_no_attempt_and_audits_reason_only |
| test_live_reservation_dispatch_and_sync_outcomes (×N) | each outcome stored | test_lead_api.py::test_fake_scenarios_end_to_end (×8) |
| test_runtime_endpoint_is_safe | runtime endpoint exposes only safe flags | test_lead_api.py::test_runtime_endpoint_is_safe |
| test_phone_mask_never_returns_full_recipient | mask never returns full number | test_call_guard.py::test_phone_mask_never_returns_full_number |

## test_phase_g2.py (merged)

| Old test | Invariant | New home |
|---|---|---|
| test_cors_defaults_to_localhost | duplicate of test_cors.py | test_cors.py::test_cors_defaults_to_localhost |
| test_cors_accepts_production_https_origin | https origin accepted | test_cors.py::test_cors_middleware_accepts_production_vercel_origin |
| test_cors_parses_multiple_origins_and_ignores_whitespace | duplicate | test_cors.py::test_cors_parses_multiple_origins_and_strips_whitespace |
| test_cors_rejects_wildcard | duplicate | test_cors.py::test_cors_rejects_wildcard |
| test_health_returns_only_safe_status | health returns only status | test_lead_api.py::test_health_returns_only_safe_status |
| test_embedding_warmup_validates_configured_model | warmup validates model | test_knowledge.py::test_embedding_warmup_validates_configured_model |

## test_selection_immutability.py

| Old test | Invariant | New home |
|---|---|---|
| test_supplier_can_change_during_human_selection | — (no human selection step in LeadVoice) | test_lead_workflow.py::test_result_and_viewing_cannot_be_overwritten (the decision is written exactly once) |
| test_selection_rejected_after_reservation_preview | decision locked after later step | test_lead_workflow.py::test_result_and_viewing_cannot_be_overwritten |
| test_selection_rejected_after_reservation_approval | same | test_lead_workflow.py::test_start_twice_is_noop |
| test_selection_rejected_after_reservation_call_started | same | test_lead_workflow.py::test_terminal_statuses_do_not_reenter |
| test_selection_rejected_after_reservation_confirmed | same | test_persistence.py::test_duplicate_qualification_result_prevented_by_db |
| test_completed_request_selection_change_is_rejected | completed is final | test_lead_workflow.py::test_terminal_statuses_do_not_reenter |

## test_demo_mode.py

| Old test | Invariant | New home |
|---|---|---|
| test_demo_request_completes_while_global_live_calls_are_disabled | demo completes with live disabled | test_demo_leads.py::test_demo_completes_while_live_calls_disabled |
| test_portfolio_mode_rejects_non_demo_api | demo-only rejects non-demo API | test_demo_leads.py::test_portfolio_mode_rejects_non_demo_api |
| test_demo_creation_is_rate_limited | demo creation rate-limited | test_demo_leads.py::test_demo_creation_is_rate_limited |

## test_cors.py

Kept unchanged.

## Retired tests (CALL-E SDK, provider removed) — 11

1. test_phase_c1.py::test_quote_schema_is_calle_compatible
2. test_phase_c1.py::test_create_maps_recipient_schema_metadata_and_stable_idempotency (idempotency part ported)
3. test_phase_c1.py::test_french_preflight_payload_is_consent_first_without_sdk_invocation
4. test_phase_c1.py::test_provider_builds_verified_system_trust_http_client
5. test_phase_c1.py::test_provider_read_only_goals_path_never_uses_calls_create
6. test_phase_c1.py::test_live_poc_requires_exact_manual_confirmation
7. test_phase_c1.py::test_structured_result_normalizes_and_retains_safe_provider_data
8. test_phase_c1.py::test_provider_data_falls_back_to_call_level_terminal_fields
9. test_phase_c1.py::test_completion_confidence_does_not_change_deterministic_ranking
10. test_phase_c1.py::test_get_and_events_use_stub_only
11. test_phase_c1.py::test_stubbed_provider_makes_no_http_request

(11 entries; #2 is counted as retired because its SDK-mapping assertions have no
equivalent, even though its idempotency assertion is ported.) Minimum allowed new
total: 108 − 11 = 97.

## Follow-up: demo agency isolation + audit ordering

- Each demo lead now gets its own `Demo Agency`, so per-agency suppression from one demo
  opt-out no longer blocks later demo leads. The opt-out→blocked invariant is unchanged and
  now exercised with manual leads in one agency:
  test_lead_workflow.py::test_opt_out_creates_one_suppression_and_blocks_next_lead.
  New: test_demo_leads.py::test_demo_opt_out_scenario_is_repeatable;
  test_demo_leads.py::test_demo_uses_seeded_agency_and_records_consent renamed to
  test_demo_creates_fresh_agency_per_lead_and_records_consent.
- `AuditEvent.sequence` (NOT NULL, unique per lead) defines activity order.
  test_lead_api.py::test_activity_has_no_sensitive_values asserts exact order again.
  New: test_persistence.py::test_audit_sequence_is_monotonic_per_lead,
  test_persistence.py::test_duplicate_audit_sequence_prevented_by_db.
