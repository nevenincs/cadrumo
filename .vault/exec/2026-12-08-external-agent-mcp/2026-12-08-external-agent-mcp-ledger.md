---
tags:
  - '#exec'
  - '#external-agent-mcp'
date: '2026-12-08'
modified: '2026-12-08'
body_schema: 'body-v2'
body_hash: 'sha256:a7b10504873e503680d56229e21a90aeff5207e18bf852f86709620ce2ec79b8'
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

## Notes

- `S88` Locale tests: 9 failures, none on keys or code this Step touches; style and format failures are in untouched ledger and modelo files; the import gate's one load failure is `dev.measure.encrypted_list_seek` missing sqlcipher3. All pre-existing.
- `S88` 29 CLI and runtime tests fail identically on the unchanged HEAD tree; pre-existing, not caused by this Step.
- `S88` Linux-only and macOS-only native tests were not run on this Windows host.
- `S88` Discovery ran without semantic search; vaultspec-rag was unavailable.
