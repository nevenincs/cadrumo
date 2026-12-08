---
tags:
  - '#exec'
  - '#external-agent-mcp'
date: '2026-12-08'
modified: '2026-12-09'
body_schema: 'body-v2'
body_hash: 'sha256:08567474e1b7a5bab428b58886ccb3c9aa5c6ff9235c3839da4472cf18a953cd'
related:
  - "[[2026-12-08-external-agent-mcp-plan]]"
---

<!-- Machine-owned, whole file: `vaultspec-core vault exec log` creates it
     on first use and appends every row; never hand-edit it. Add no
     frontmatter fields. Wiki-links belong in `related:` only.

     ONE ledger per plan, the only execution artifact. Each row's first
     column names its Step. -->

# `external-agent-mcp` ledger

## Changes

<!-- MECHANICAL LOG, append-only, one row per path touched per Step, written
     by `--row`:
       - `S##` `A` `path`   added
       - `S##` `M` `path`   modified
       - `S##` `D` `path`   deleted
       - `S##` `R` `old` -> `new`   renamed
     Paths are repo-relative, in backticks. No prose: the Step row states the
     intent and the commit carries the diff.

     Optional per-Step rows, written by `--verify` and `--by`:
       - `S##` `verify:` `<command>` -> `pass` | `fail`
       - `S##` `by:` `<persona>`

     Rows are appended in Step order and never rewritten. Only rows in this
     section register a Step as covered. `--note` adds a `## Notes` section
     ONLY on exception (data loss, skipped work, a scaffold left in code, a
     persistent failure), one `S##`-prefixed line each; it is otherwise
     omitted. -->

- `S87` `M` `.vaultspec/rules/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.vaultspec/skills/cadrumo-start/references/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.claude/rules/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.claude/skills/cadrumo-start/references/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.agents/rules/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.agents/skills/cadrumo-start/references/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.codex/rules/04-external-integrations-and-local-runtime.md`
- `S87` `M` `.gemini/rules/04-external-integrations-and-local-runtime.md`
- `S87` `M` `GEMINI.md`
- `S87` `M` `.vault/adr/2026-09-26-mcp-purpose-authentication-profile-access-adr.md`
- `S87` `M` `.vault/adr/2026-09-26-mcp-purpose-authentication-adr.md`
- `S87` `M` `.vault/adr/2026-10-04-application-sign-in-adr.md`
- `S87` `M` `.vault/adr/2026-12-01-runtime-manager-architecture-linux-session-binding-adr.md`
- `S87` `M` `.vault/adr/2026-10-16-idle-churn-adr.md`
- `S87` `verify:` `vaultspec-core sync --dry-run preview read: 4 rule copies update` -> `pass`
- `S87` `verify:` `no rule or reference copy holds the desktop-locking sentence (grep)` -> `pass`
- `S87` `verify:` `five records read for a surviving screen-lock sentence that ends, revokes or refuses anything` -> `pass`
- `S87` `verify:` `vaultspec-core vault check all: no finding on touched records` -> `pass`
- `S87` `M` `.vault/adr/2026-10-04-runtime-manager-architecture-adr.md`
- `S87` `M` `.vault/adr/2026-10-04-runtime-manager-architecture-supervisor-contract-adr.md`
- `S87` `M` `.vault/adr/2026-10-22-startup-performance-authority-observation-adr.md`
- `S87` `M` `.vault/adr/2026-12-01-desktop-tui-decoupling-adr.md`
- `S87` `M` `.vault/adr/2026-12-08-external-agent-mcp-adr.md`
- `S87` `M` `.vault/plan/2026-12-08-external-agent-mcp-plan.md`
- `S87` `verify:` `correction of the earlier five-record verify row: application-sign-in still let a positive OS lock end authority; rewritten to positive OS logout` -> `pass`
- `S87` `verify:` `c.46 extended to the screen-lock sentences of runtime-manager-architecture, runtime-manager-architecture-supervisor-contract, startup-performance-authority-observation and desktop-tui-decoupling; each rewritten with its dated line` -> `pass`
- `S87` `verify:` `grep of all 565 accepted ADRs and of .vaultspec rules, skills and agents for screen, OS, desktop, WTS, GNOME and logind lock wording: no sentence lets a screen lock end, revoke, pause or refuse anything` -> `pass`
- `S87` `verify:` `verifier note N4: the 2026-10-22 amendment line restored with its measurement (concurrent session, caller-owned runtime with a batch or service owner logon, whole logon inventory re-read per check, about 0.9 s per profile save) and no screen-lock wording; grep of the record shows only the profile custody lock` -> `pass`
- `S88` `M` `dev/docs/sequences/runtime_fixture.py`
- `S88` `M` `dev/docs/sequences/tests/test_runner.py`
- `S88` `M` `dev/locales/fstring_registry.py`
- `S88` `M` `dev/operation_contract_manifest/tests/test_google_stored_record_reads_external_access.py`
- `S88` `D` `dev/packaging/linux_gnome_installation.py`
- `S88` `D` `dev/packaging/tests/test_gnome_login_observer.py`
- `S88` `D` `dev/packaging/tests/test_linux_gnome_installation.py`
- `S88` `M` `dev/packaging/tests/test_wheel_content_boundary.py`
- `S88` `M` `dev/quality/metadata/import_load_targets.cadrumo_runtime.json`
- `S88` `M` `dev/quality/metadata/import_load_targets.dev.json`
- `S88` `M` `dev/quality/metadata/import_load_targets.json`
- `S88` `M` `dev/runtime_lifecycle/agent_key_proposal.py`
- `S88` `M` `dev/runtime_lifecycle/tests/test_agent_key_proposal.py`
- `S88` `M` `dev/runtime_lifecycle/tests/test_mcp_frontend_session_lock_parity.py`
- `S88` `M` `dev/runtime_lifecycle/tests/test_operation_mcp_surfaces.py`
- `S88` `M` `dev/runtime_lifecycle/tests/test_runtime_automation_grant_lock_parity.py`
- `S88` `M` `dev/runtime_lifecycle/tests/test_tui_operations_destination_native.py`
- `S88` `M` `src/cadrumo/adapters/persistence/storage/custody/tests/enrollment_support.py`
- `S88` `M` `src/cadrumo/application/auth/tests/test_passphrase_operation_access.py`
- `S88` `M` `src/cadrumo/application/auth/tests/test_session_acquire_operation_access.py`
- `S88` `M` `src/cadrumo/application/tests/access_authority_support.py`
- `S88` `M` `src/cadrumo/application/user_profile/access_administration.py`
- `S88` `M` `src/cadrumo/application/user_profile/access_contracts.py`
- `S88` `M` `src/cadrumo/application/user_profile/access_refusal_preconditions.py`
- `S88` `M` `src/cadrumo/application/user_profile/access_refusal_words.py`
- `S88` `M` `src/cadrumo/application/user_profile/tests/test_access_policy.py`
- `S88` `M` `src/cadrumo/application/user_profile/tests/test_access_refusal_door.py`
- `S88` `M` `src/cadrumo/core/storage_taxonomy.py`
- `S88` `M` `src/cadrumo/core/storage_taxonomy_locations.py`
- `S88` `M` `src/cadrumo/core/tests/test_output_dir_state_root.py`
- `S88` `M` `src/cadrumo/core/tests/test_storage_fingerprint_participation_gate.py`
- `S88` `M` `src/cadrumo/locales/ca/common.yml`
- `S88` `M` `src/cadrumo/locales/ca/errors.yml`
- `S88` `M` `src/cadrumo/locales/en/common.yml`
- `S88` `M` `src/cadrumo/locales/en/errors.yml`
- `S88` `M` `src/cadrumo/locales/es/common.yml`
- `S88` `M` `src/cadrumo/locales/es/errors.yml`
- `S88` `M` `src/cadrumo/locales/hu/common.yml`
- `S88` `M` `src/cadrumo/locales/hu/errors.yml`
- `S88` `M` `src/cadrumo_client/contracts/access_refusals.py`
- `S88` `M` `src/cadrumo_client/contracts/login.py`
- `S88` `M` `src/cadrumo_client/contracts/session_policy.py`
- `S88` `D` `src/cadrumo_runtime/_data/gnome_login/extension.js`
- `S88` `D` `src/cadrumo_runtime/_data/gnome_login/metadata.json`
- `S88` `D` `src/cadrumo_runtime/adapters/linux_gnome_lock.py`
- `S88` `M` `src/cadrumo_runtime/adapters/linux_login.py`
- `S88` `M` `src/cadrumo_runtime/adapters/linux_login_models.py`
- `S88` `M` `src/cadrumo_runtime/adapters/linux_logind_bus.py`
- `S88` `M` `src/cadrumo_runtime/adapters/login_policy.py`
- `S88` `D` `src/cadrumo_runtime/adapters/macos_console.py`
- `S88` `M` `src/cadrumo_runtime/adapters/macos_login.py`
- `S88` `D` `src/cadrumo_runtime/adapters/tests/test_linux_gnome_lock.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_linux_login.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_linux_session_binding.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_login_policy.py`
- `S88` `D` `src/cadrumo_runtime/adapters/tests/test_macos_console.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_macos_login.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_posix_login_capture.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_server_idle_wait.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_windows_login.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_windows_login_inventory.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_windows_login_inventory_native.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_windows_session_notifications.py`
- `S88` `M` `src/cadrumo_runtime/adapters/tests/test_worker_progress_delivery.py`
- `S88` `M` `src/cadrumo_runtime/adapters/windows_desktop_observation.py`
- `S88` `M` `src/cadrumo_runtime/adapters/windows_login.py`
- `S88` `M` `src/cadrumo_runtime/adapters/windows_session_notifications.py`
- `S88` `M` `src/cadrumo_runtime/application/session_login_observation.py`
- `S88` `M` `src/cadrumo_runtime/application/tests/session_authority_support.py`
- `S88` `M` `src/cadrumo_runtime/application/tests/test_session_authority.py`
- `S88` `M` `src/cadrumo_runtime/application/tests/test_session_authority_fences.py`
- `S88` `M` `src/cadrumo_runtime/application/tests/test_session_authority_recovery.py`
- `S88` `M` `src/cadrumo_runtime/application/tests/test_session_observation_diagnostics.py`
- `S88` `M` `src/cadrumo_runtime/application/tests/test_session_scope_lease.py`
- `S88` `M` `src/cadrumo_runtime/commands/runtime_access_management.py`
- `S88` `M` `src/cadrumo_runtime/host/bootstrap_delete.py`
- `S88` `M` `src/cadrumo_runtime/host/bootstrap_reset.py`
- `S88` `M` `src/cadrumo_runtime/host/enrollment_offer.py`
- `S88` `M` `src/cadrumo_runtime/host/frontend/tui/profile/automation_inventory_details.py`
- `S88` `M` `src/cadrumo_runtime/host/frontend/tui/secret/automation_requester.py`
- `S88` `M` `src/cadrumo_runtime/host/frontend/tui/secret/automation_requester_contracts.py`
- `S88` `M` `src/cadrumo_runtime/host/frontend/tui/secret/automation_requester_draft.py`
- `S88` `M` `src/cadrumo_runtime/host/installation_door.py`
- `S88` `M` `src/cadrumo_runtime/host/login_inventory_reading.py`
- `S88` `M` `src/cadrumo_runtime/host/main.py`
- `S88` `M` `src/cadrumo_runtime/host/notice_observation.py`
- `S88` `M` `src/cadrumo_runtime/host/profile_connection_access.py`
- `S88` `M` `src/cadrumo_runtime/host/profile_connection_admission.py`
- `S88` `M` `src/cadrumo_runtime/host/profile_connections.py`
- `S88` `M` `src/cadrumo_runtime/host/profile_host.py`
- `S88` `R` `src/cadrumo_runtime/host/profile_lock_observation.py` -> `src/cadrumo_runtime/host/profile_logout_observation.py`
- `S88` `M` `src/cadrumo_runtime/host/sign_in_status.py`
- `S88` `M` `src/cadrumo_runtime/host/sign_in_sweep.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/frontend/cli/config/tests/isolated_storage_fixture.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/frontend/cli/config/tests/test_runtime_login.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/frontend/cli/portable_human_cli_runtime.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/frontend/cli/test_runtime_installation.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/frontend/tui/entrypoints/tui/operations/tests/test_runtime_controller.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/frontend/tui/profile/test_automation_inventory.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/installation_runtime.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/served_runtime.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_bootstrap_delete.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_bootstrap_reset.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_connection_cues.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_enrollment_lifecycle.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_exit_reasons.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_frontend_client.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_installation_door.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_installation_runtime.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_lifecycle_notices.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_lifecycle_wake.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_login_lifecycle.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_login_observation.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_login_scope_binding.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_profile_binding_retirement.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_profile_connections.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_profile_guard_report.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_receipt_login.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_response_scope.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_sign_in_status.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_submission_commit_admission.py`
- `S88` `M` `src/cadrumo_runtime/host/tests/test_worker_loss_receipt.py`
- `S88` `verify:` `uv run --no-sync python -m dev.quality.types --full` -> `pass`
- `S88` `verify:` `uv run --no-sync lint-imports --config .importlinter --no-cache` -> `pass`
- `S88` `verify:` `uv run --no-sync python -m dev.operation_contract_manifest.generate --check` -> `pass`
- `S88` `verify:` `pytest focused runtime, client, user_profile, auth, custody, storage taxonomy, docs sequence runner, wheel content` -> `pass`
- `S88` `verify:` `pytest dev/locales/tests src/cadrumo/locales` -> `fail`
- `S88` `verify:` `just check-style` -> `fail`
- `S88` `verify:` `just check-format` -> `fail`
- `S88` `verify:` `just check-import-boundaries` -> `fail`
- `S89` `M` `native/desktop/src-tauri/src/agent/person/native.rs`
- `S89` `M` `native/desktop/src-tauri/src/agent/supervisor.rs`
- `S89` `M` `native/desktop/src-tauri/src/agent/supervisor/tests/live.rs`
- `S89` `M` `src/cadrumo_agent_service/providers/persistence/store.py`
- `S89` `M` `src/cadrumo_runtime/host/installation_door.py`
- `S89` `M` `src/cadrumo_runtime/adapters/macos_login.py`
- `S89` `M` `src/cadrumo_runtime/host/tests/test_receipt_login.py`
- `S89` `verify:` `grep os_locked over src, native, dev (excluding build output)` -> `pass`
- `S89` `verify:` `cmake --build --preset debug --target desktop-host-unit-test (1186 passed, 0 failed)` -> `pass`
- `S89` `verify:` `desktop-host-unit-test filtered to agent::supervisor (44 passed, includes a_sign_in_that_stays_present_keeps_the_service_and_its_tree_read_after_read)` -> `pass`
- `S89` `verify:` `pytest -m '' src/cadrumo_agent_service (1395 passed; the 16 tests needing the agent checkout and hosted root rerun with both set: 16 passed)` -> `pass`
- `S89` `verify:` `pytest -m '' src/cadrumo_runtime/host/tests/test_receipt_login.py (6 passed: sign_out, logout, lock_down legs)` -> `pass`
- `S89` `verify:` `mutation: logout revocation reason changed to authentication_required fails test_receipt_login at the reason assertion` -> `pass`
- `S89` `verify:` `ruff check and ruff format --check on touched Python files` -> `pass`
- `S89` `verify:` `rustfmt --check --edition 2024 on touched Rust files` -> `pass`
- `S89` `verify:` `uv run --no-sync python -m dev.quality.types` -> `fail`
- `S86` `A` `dev/mcp_eval/door_ladder/__init__.py`
- `S86` `A` `dev/mcp_eval/door_ladder/__main__.py`
- `S86` `A` `dev/mcp_eval/door_ladder/agent_probe.py`
- `S86` `A` `dev/mcp_eval/door_ladder/catalogue.py`
- `S86` `A` `dev/mcp_eval/door_ladder/door_client.py`
- `S86` `A` `dev/mcp_eval/door_ladder/evaluation.py`
- `S86` `A` `dev/mcp_eval/door_ladder/harness.py`
- `S86` `A` `dev/mcp_eval/door_ladder/key_requester.py`
- `S86` `A` `dev/mcp_eval/door_ladder/ladder.py`
- `S86` `A` `dev/mcp_eval/door_ladder/parts.py`
- `S86` `A` `dev/mcp_eval/door_ladder/planted_defect.py`
- `S86` `A` `dev/mcp_eval/door_ladder/probe.py`
- `S86` `A` `dev/mcp_eval/door_ladder/product_facts.py`
- `S86` `A` `dev/mcp_eval/door_ladder/service_tree.py`
- `S86` `A` `dev/mcp_eval/door_ladder/stand_in_launcher.py`
- `S86` `A` `dev/mcp_eval/door_ladder/stand_in_provider.py`
- `S86` `A` `dev/mcp_eval/door_ladder/verdicts.py`
- `S86` `A` `dev/mcp_eval/tests/test_door_ladder_evaluation.py`
- `S86` `A` `dev/mcp_eval/tests/test_door_ladder_transcripts.py`
- `S86` `A` `dev/mcp_eval/tests/test_door_ladder_tree.py`
- `S86` `verify:` `pytest dev/mcp_eval/tests/test_door_ladder_evaluation.py dev/mcp_eval/tests/test_door_ladder_transcripts.py dev/mcp_eval/tests/test_door_ladder_tree.py -m 'unit or integration'` -> `pass`
- `S86` `M` `dev/mcp_eval/door_ladder/verdicts.py`
- `S86` `M` `dev/mcp_eval/door_ladder/ladder.py`
- `S86` `M` `dev/mcp_eval/tests/test_door_ladder_evaluation.py`
- `S90` `D` `docs/technical/articles/198-gnome-native-login-observation.md`
- `S90` `M` `docs/technical/articles/005-local-runtime-clients-and-native-os-bindings.md`
- `S90` `M` `docs/technical/articles/174-installed-runtime-profile-host-and-worker-authority.md`
- `S90` `M` `docs/technical/articles/183-runtime-tui-access-workbench-and-secret-entry-flows.md`
- `S90` `M` `docs/technical/articles/catalogue.md`
- `S90` `M` `docs/technical/architecture.md`
- `S90` `M` `docs/technical/reading-guide.md`
- `S90` `M` `docs/technical/manifest.json`
- `S90` `M` `docs/technical/topics/bundled-knowledge-and-localization.md`
- `S90` `M` `docs/technical/topics/external-integrations-and-local-runtime.md`
- `S90` `M` `native/CONTRACT.md`
- `S90` `M` `native/manager/src/macos/activity.rs`
- `S90` `M` `native/manager/src/macos/login.rs`
- `S90` `verify:` `uv run --no-sync python -m dev.docs.build --single-page technical` -> `pass`
- `S90` `verify:` `screen-lock wording grep over docs, native/CONTRACT.md and READMEs` -> `pass`
- `S90` `verify:` `rustfmt --edition 2024 --check native/manager/src/macos/activity.rs native/manager/src/macos/login.rs` -> `pass`
- `S91` `A` `dev/quality/tests/test_no_screen_lock_input.py`
- `S91` `verify:` `pytest dev/quality/tests/test_no_screen_lock_input.py (33: tree passes; each name and interface fixture fails; allow_os_lock, profile_lock_state, discard filter, lock-down, own session lock, manager instance lock pass)` -> `pass`
- `S91` `verify:` `ruff check, ruff format --check, ty, pyrefly on the new file` -> `pass`
- `S91` `verify:` `pytest no_git_cli, year_literals, lint_scope, production_scan_surface` -> `pass`
- `S90` `M` `docs/technical/articles/007-windows-login-process-containment-and-worker-authority.md`
- `S90` `verify:` `rustfmt --edition 2024 --check native/manager/src/macos/login.rs native/manager/src/macos/activity.rs` -> `pass`
- `S91` `M` `dev/quality/tests/test_no_screen_lock_input.py`
- `S91` `verify:` `pytest dev/quality/tests/test_no_screen_lock_input.py (45: review fixes F2 and F3; lock_state string key, getattr and TS lockState fail; acquisition_lock.py passes; discard filter else, elif, one-code-twice and widened test fail)` -> `pass`
- `S91` `verify:` `ruff check, ruff format --check, ty, pyrefly, basedpyright on the gate; pytest test_no_git_cli` -> `pass`
- `S01` `M` `src/cadrumo_client/contracts/service_access.py`
- `S01` `M` `src/cadrumo_client/contracts/profile_access.py`
- `S01` `M` `src/cadrumo_client/contracts/access_refusals.py`
- `S01` `M` `src/cadrumo/application/user_profile/access_contracts.py`
- `S01` `M` `src/cadrumo/application/user_profile/access_refusal_words.py`
- `S01` `M` `src/cadrumo/application/user_profile/access_refusal_preconditions.py`
- `S01` `M` `src/cadrumo/locales/ca/errors.yml`
- `S01` `M` `src/cadrumo/locales/en/errors.yml`
- `S01` `M` `src/cadrumo/locales/es/errors.yml`
- `S01` `M` `src/cadrumo/locales/hu/errors.yml`
- `S01` `M` `src/cadrumo_runtime/adapters/server_connection_handling.py`
- `S01` `M` `src/cadrumo_runtime/adapters/tests/test_server.py`
- `S01` `M` `src/cadrumo/application/user_profile/tests/test_access_refusal_door.py`
- `S01` `A` `src/cadrumo/application/user_profile/tests/test_key_state_contracts.py`
- `S01` `A` `src/cadrumo_client/contracts/tests/test_door_access.py`
- `S01` `A` `src/cadrumo_client/contracts/tests/test_access_decision_records.py`
- `S01` `verify:` `pytest test_door_access, test_access_decision_records, test_key_state_contracts (110: round trip and malformed refusal of every added part; absent, removed, wrong-secret and expired keys get one outward answer)` -> `pass`
- `S01` `verify:` `pytest test_access_refusal_door, test_access_refusal_words (249)` -> `pass`
- `S01` `verify:` `pytest test_server door frames (5: each door frame still ends only its connection with INVALID_FRAME)` -> `pass`
- `S01` `verify:` `pytest -n 8 src/cadrumo_client src/cadrumo/application/user_profile src/cadrumo_mcp dev/quality/tests/test_no_screen_lock_input.py src/cadrumo/locales dev/locales/tests (6076 passed, 10 failed)` -> `fail`
- `S01` `verify:` `pytest src/cadrumo_runtime/adapters/tests (836 passed, 1 failed)` -> `fail`
- `S01` `verify:` `pytest dev/quality/tests/test_no_screen_lock_input.py (45)` -> `pass`
- `S01` `verify:` `uv run --no-sync python -m dev.quality.types --full (7 diagnostics, all pre-existing, none in a touched file)` -> `pass`
- `S01` `verify:` `uv run --no-sync python -m dev.operation_contract_manifest.generate --check (no operation schema changed)` -> `pass`
- `S01` `verify:` `uv run --no-sync lint-imports --config .importlinter --no-cache (31 kept)` -> `pass`
- `S01` `verify:` `just check-import-boundaries (2 hard findings in dev/mcp_eval/door_ladder and stale dev load metadata)` -> `fail`
- `S01` `verify:` `ruff check and ruff format --check on touched Python files` -> `pass`
- `S01` `verify:` `python -m dev.mcp_eval.door_ladder (windows, harness: R01-R20 not_reachable, none fail; registration, ticket and key-verification parts now detected; R21-R23 and K1-K3 not_run without a package or starter)` -> `pass`
- `S02` `M` `src/cadrumo_client/contracts/session_policy.py`
- `S02` `A` `src/cadrumo_client/contracts/tests/test_key_session_policy.py`
- `S02` `verify:` `pytest src/cadrumo_client/contracts/tests/test_key_session_policy.py (37 passed)` -> `pass`
- `S02` `verify:` `pytest user_profile/tests, cadrumo_client/contracts/tests, cadrumo_runtime/application/tests, dev/quality/tests/test_no_screen_lock_input.py (2198 passed)` -> `pass`
- `S02` `verify:` `python -m dev.quality.types --full (exit 0; 7 advisory diagnostics, none in touched files)` -> `pass`
- `S02` `verify:` `lint-imports --config .importlinter --no-cache (31 kept, 0 broken)` -> `pass`
- `S02` `verify:` `ruff check and ruff format --check on touched files` -> `pass`
- `S02` `verify:` `python -m dev.operation_contract_manifest.generate --check (matches)` -> `pass`
- `S02` `verify:` `python -m dev.mcp_eval.door_ladder (exit 0; 26 rungs: 20 not_reachable, 6 not_run; no expect-green set, ladder Step not closed)` -> `pass`
- `S01` `M` `src/cadrumo_client/contracts/tests/test_door_access.py`
- `S01` `verify:` `uv run --no-sync pytest src/cadrumo_client/contracts/tests (699 passed, correction)` -> `pass`
- `S01` `verify:` `uv run --no-sync python -m dev.quality.types --full (exit 0, same 7 pre-existing advisories, correction)` -> `pass`
- `S01` `verify:` `uv run --no-sync python -m dev.operation_contract_manifest.generate --check (correction)` -> `pass`

## Notes

- `S88` Locale tests: 9 failures, none on keys or code this Step touches; style and format failures are in untouched ledger and modelo files; the import gate's one load failure is `dev.measure.encrypted_list_seek` missing sqlcipher3. All pre-existing.
- `S88` 29 CLI and runtime tests fail identically on the unchanged HEAD tree; pre-existing, not caused by this Step.
- `S88` Linux-only and macOS-only native tests were not run on this Windows host.
- `S88` Discovery ran without semantic search; vaultspec-rag was unavailable.
- `S89` Type harness: 9 diagnostics, all in files this Step does not touch `(dev/mcp_eval/door_ladder,` dev/registry tests, dev/measure, state projection test, ledger list operation); none in a touched file.
- `S89` No generated contract type or contract manifest carried the token, so nothing was regenerated.
- `S89` The supervisor's single input, sign-in presence, is proven through the real runtime in Python across a delivered Windows lock and unlock notification (presence stays PRESENT, sessions live), sign-out, logout (reason `OS_SESSION_UNAVAILABLE,` kind revoked) and the profile lock-down (reason and kind `profile_locked);` the supervisor's response to that input is proven through real launcher processes in Rust (present read after read keeps the tree; leaving present stops it). The end-to-end case spanning a packaged runtime, the real agent service and a real system lock is S60's, run against a package.
- `S89` Corrections of S88 folded in: installation door docstring says an active login; macOS session wording names unattended eligibility only; the logout leg now asserts the delivered retirement reason and an unknown observation delivers nothing.
- `S89` The 16 agent service tests that need `CADRUMO_DEV_AGENT_CHECKOUT` or `CADRUMO_DEV_AGENT_HOSTED_ROOT` fail without them; environmental, not caused by this Step.
- `S89` Linux-only and macOS-only tests were not run on this Windows host. Discovery ran without semantic search; vaultspec-rag was unavailable.
- `S88` Test disposition, deleted: `src/cadrumo_runtime/adapters/tests/test_macos_console.py` (18 tests), `src/cadrumo_runtime/adapters/tests/test_linux_gnome_lock.py` (10), `dev/packaging/tests/test_linux_gnome_installation.py` (7), `dev/packaging/tests/test_gnome_login_observer.py` (5), `test_wheel_content_boundary::test_wheel_ships_exact_local_runtime_assets,` `test_macos_login::test_active_session_propagates_console_lock_state` and `::test_inactive_session_never_observes_console,` `test_installation_door::test_a_verified_login_with_no_lock_surface_is_admitted;` each tested only a removed lock observer or lock input.
- `S88` Test disposition, rewritten from lock to logout: `src/cadrumo_runtime/host/tests/test_receipt_login.py,` `test_worker_loss_receipt.py,` `test_connection_cues.py,` `test_installation_door.py,` `test_installation_runtime.py,` `test_lifecycle_notices.py,` `test_login_observation.py,` `test_lifecycle_wake.py,` `test_sign_in_status.py;` `src/cadrumo_runtime/application/tests/test_session_authority_recovery.py;` `dev/docs/sequences/tests/test_runner.py;` `src/cadrumo_runtime/adapters/tests/test_linux_login.py,` `test_macos_login.py,` `test_windows_login.py,` `test_windows_login_inventory.py,` `test_windows_login_inventory_native.py.`
- `S88` Test disposition, inverted to assert a lock changes nothing: `src/cadrumo/application/user_profile/tests/test_access_policy.py,` `test_access_refusal_door.py;` `src/cadrumo_runtime/application/tests/test_session_authority.py;` `src/cadrumo_runtime/adapters/tests/test_windows_session_notifications.py.` Every other test file in the commit only dropped the lock argument from a fixture or constructor.
- `S88` Pre-existing failures and why each is unrelated: 9 to 10 locale test failures concern desktop settings, justificante import, invoice and ledger keys, modelo reconciliation field keys and casilla translation, none a key this Step removed, and parity shows no missing or extra lock key; check-style and check-format failures are in untouched ledger and modelo files; the import gate's one load failure is `dev.measure.encrypted_list_seek` missing sqlcipher3, a module newer than the previous metadata regeneration; `test_sign_in_status` setup failures come from the Windows capsule durability fence (MoveFileExW write-through, errno 5), vary between runs and pass on rerun; the 29 CLI and runtime failures fail identically on the unchanged parent tree.
- `S90` The technical collection is English-only and has no index generator; catalogue, topic toctree, counts and manifest entry were edited directly.
- `S91` Closed before S86: the goal ladder gate does not yet apply to this close.
- `S91` `lock_state` is matched as a Python identifier only, the login context's field; the AEAT acquisition lock's diagnostic key `'lock_state'` is string data and stays.
- `S91` The test surface is not scanned: runtime tests post the Windows lock codes to prove they are discarded.
- `S90` S90 review follow-up: comments and docs only
- `S91` Review F2: `lock_state` and lockState are now matched as whole names in any form; only `src/cadrumo/application/auth/acquisition_lock.py` may say `lock_state` (the AEAT acquisition lock's state key).
- `S91` Review F3: the discard filter's allowance is read from the syntax tree: only the int constant definitions and one not-in test naming both distinct codes with no else or elif pass.
- `S91` Review F1, known limit: the removed Windows reader took the lock from the WTSINFOEX session flags; the gate guards that only by the removed names, and the runtime behaviour tests own the property. Production code unchanged.
- `S01` Files forced by the contract beyond the Step's four: refusal words, refusal recovery classification and its test, four errors catalogues through dev.locales set-batch, and a runtime dispatch guard with its test that keeps the door frames refused with `INVALID_FRAME` until later Steps serve them (the unions now parse them).
- `S01` Pre-existing failures, not caused by this Step: 10 locale tests (justificante keys, ledger and invoice extras, desktop chrome, casilla orthography, finding facts), none on a key this Step added; `test_server::test_connection_identity_and_disconnect_are_independent` expects an AccessRefusal field set that lacks `holder_started_at` and `holder_releases_by;` check-import-boundaries hard findings in `dev/mcp_eval/door_ladder` probe.py and `product_facts.py` and stale dev import-load metadata.
- `S01` Naming choices where the ADR leaves names open: PeerClass.DOOR; frames `application_attach,` `door_registration` `(process_id,` `process_born),` `door_connect` (credential registration|ticket), `door_ticket,` `key_verification` `(key_id,` optional `session_id);` replies `application_attached,` `door_registered,` `door_connected,` `door_ticket_issued` (announces a runtime-to-door secret frame), `key_verified;` DoorSwitch (on, bind, address, port 1024-65535 per c.21, revision); KeyState, ClockState, KeyStoreState; KeyVerificationOutcome with `door_answer;` AccessDecisionRecord with DoorGateFacts and ServiceTreeOrigin; ConsoleHelperAttribution `(package_path,` `image_digest);` `DOOR_ADMISSION_SECRET_VALIDITY` 30 s and `DOOR_ADMISSION_SECRET_BYTES` 32.
- `S01` Discovery ran without semantic search; vaultspec-rag was unavailable. Linux-only and macOS-only tests were not run on this Windows host.
- `S02` A key with no expiry cannot be expressed by `AccessAllowed.expires_at` or `KeyVerified.expires_at,` both required instants; the key-session policy returns its own KeySessionAllowed with `key_expires_at` None for such a key, and the wire field needs correcting before the runtime serves key verification.
- `S02` The per-operation scope condition is the optional `requested_scope` argument; wiring it at private submission is left to the runtime Steps.
- `S01` Correction (ADR c.11/c.14): `KeyVerified.expires_at` became `key_expires_at,` the key's own expiry, optional (None = key with no expiry), matching KeySessionAllowed; a key-admitted session has no lease. AccessAllowed unchanged: key sessions are decided as KeySessionAllowed, AccessAllowed serves only the existing lineage kinds.
