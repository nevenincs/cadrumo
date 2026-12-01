---
tags:
  - '#exec'
  - '#desktop-tui-decoupling'
date: '2026-12-01'
modified: '2026-12-01'
body_schema: 'body-v2'
body_hash: 'sha256:83e829cdf95ed2a08955fac3325fa3f757671e21d248e53bd8618d3276b99692'
related:
  - "[[2026-12-01-desktop-tui-decoupling-plan]]"
---

<!-- Machine-owned, whole file: `vaultspec-core vault exec log` creates it
     on first use and appends every row; never hand-edit it. Add no
     frontmatter fields. Wiki-links belong in `related:` only.

     ONE ledger per plan, the only execution artifact. Each row's first
     column names its Step. -->

# `desktop-tui-decoupling` ledger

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

- `S01` `R` `src/cadrumo/entrypoints/tui/installation/acts.py` -> `src/cadrumo/entrypoints/installation/acts.py`
- `S01` `R` `src/cadrumo/entrypoints/tui/installation/door.py` -> `src/cadrumo/entrypoints/installation/door.py`
- `S01` `R` `src/cadrumo/entrypoints/tui/installation/rendering.py` -> `src/cadrumo/entrypoints/installation/presentation.py`
- `S01` `R` `src/cadrumo/entrypoints/tui/installation/texts.py` -> `src/cadrumo/entrypoints/installation/texts.py`
- `S01` `A` `src/cadrumo/entrypoints/installation/__init__.py`
- `S01` `M` `src/cadrumo/entrypoints/tui/installation/act_screen.py`
- `S01` `M` `src/cadrumo/entrypoints/tui/installation/destination.py`
- `S01` `M` `src/cadrumo/core/errors/registry/entrypoints.py`
- `S01` `M` `dev/quality/metadata/import_load_targets.json`
- `S01` `verify:` `pytest -m '' installation and TUI installation tests` -> `pass`
- `S01` `verify:` `lint-imports` -> `pass`
- `S01` `verify:` `ty touched files` -> `pass`
- `S01` `by:` `W-148A`
- `S01` `A` `dev/desktop_installation_fixture.py`
- `S01` `A` `native/desktop/frontend/scripts/installation_contract.py`
- `S01` `A` `native/desktop/frontend/scripts/installation-contract.mjs`
- `S01` `A` `native/desktop/frontend/src/components/installation/InstallationDialog.stories.tsx`
- `S01` `A` `native/desktop/frontend/src/components/installation/InstallationDialog.tsx`
- `S01` `A` `native/desktop/frontend/src/dev/installationFixture.ts`
- `S01` `A` `native/desktop/frontend/src/shell/installation.ts`
- `S01` `A` `native/desktop/frontend/src/shell/installationContract.ts`
- `S01` `A` `native/desktop/frontend/src/shell/installationHostContract.ts`
- `S01` `A` `native/desktop/frontend/tests/scenarios/installation.spec.ts`
- `S01` `A` `native/desktop/src-tauri/src/shell/installation/exchange.rs`
- `S01` `A` `native/desktop/src-tauri/src/shell/installation/installation.schema.json`
- `S01` `A` `native/desktop/src-tauri/src/shell/installation/mod.rs`
- `S01` `A` `native/desktop/src-tauri/src/shell/installation/request.rs`
- `S01` `A` `native/desktop/src-tauri/src/shell/installation/window_schema.rs`
- `S01` `A` `native/platform/src/inherited_pipe.rs`
- `S01` `A` `src/cadrumo/entrypoints/cli/config/installation_cli.py`
- `S01` `A` `src/cadrumo/entrypoints/cli/config/installation_command_specs.py`
- `S01` `A` `src/cadrumo/entrypoints/cli/config/tests/test_installation_cli.py`
- `S01` `A` `src/cadrumo/entrypoints/installation/served.py`
- `S01` `A` `src/cadrumo/entrypoints/installation/tests/test_served.py`
- `S01` `A` `src/cadrumo_runtime/host/tests/frontend/installation/__init__.py`
- `S01` `A` `src/cadrumo_runtime/host/tests/frontend/installation/test_served_installation_acts.py`
- `S01` `M` `.importlinter`
- `S01` `M` `dev/fixture_projections/registry.py`
- `S01` `M` `dev/quality/metadata/application_entrypoint_modules.json`
- `S01` `M` `dev/quality/metadata/import_load_targets.cadrumo.json`
- `S01` `M` `dev/quality/metadata/import_load_targets.dev.json`
- `S01` `M` `native/desktop/frontend/package.json`
- `S01` `M` `native/desktop/frontend/scripts/host_contract.py`
- `S01` `M` `native/desktop/frontend/src/App.tsx`
- `S01` `M` `native/desktop/frontend/src/components/Settings.tsx`
- `S01` `M` `native/desktop/frontend/src/components/WindowOverlays.tsx`
- `S01` `M` `native/desktop/frontend/src/dev/main.tsx`
- `S01` `M` `native/desktop/frontend/src/dev/scenarioHost.ts`
- `S01` `M` `native/desktop/frontend/src/ipc/contract.ts`
- `S01` `M` `native/desktop/frontend/src/shell/host.ts`
- `S01` `M` `native/desktop/frontend/src/shell/navigation/windowViews.ts`
- `S01` `M` `native/desktop/frontend/src/shell/tauriHost.ts`
- `S01` `M` `native/desktop/frontend/src/shell/useWindowOverlays.ts`
- `S01` `M` `native/desktop/frontend/src/shell/windowViewApplication.ts`
- `S01` `M` `native/desktop/frontend/tests/scenarios/agent-page-links.spec.ts`
- `S01` `M` `native/desktop/src-tauri/src/app.rs`
- `S01` `M` `native/desktop/src-tauri/src/shell/mod.rs`
- `S01` `M` `native/platform/src/lib.rs`
- `S01` `M` `src/cadrumo/application/operator_surface/contract.py`
- `S01` `M` `src/cadrumo/entrypoints/cli/bootstrap_exempt.py`
- `S01` `M` `src/cadrumo/entrypoints/cli/command_operation_table.py`
- `S01` `M` `src/cadrumo/entrypoints/cli/config/command_specs.py`
- `S01` `M` `src/cadrumo/entrypoints/cli/config/tests/test_misc_command_specs.py`
- `S01` `M` `src/cadrumo/entrypoints/cli/tests/test_profile_authentication_contract.py`
- `S01` `M` `src/cadrumo/locales/ca/cli.yml`
- `S01` `M` `src/cadrumo/locales/en/cli.yml`
- `S01` `M` `src/cadrumo/locales/es/cli.yml`
- `S01` `M` `src/cadrumo/locales/hu/cli.yml`
- `S01` `M` `src/cadrumo_client/commands/recovery_handover.py`
- `S01` `M` `src/cadrumo_client/contracts/navigation.toml`
- `S01` `M` `src/cadrumo_client/contracts/tests/test_navigation_register.py`
- `S01` `M` `src/cadrumo_mcp/mcp/tests/test_emitted_view_links.py`
- `S01` `M` `src/cadrumo_mcp/mcp/tests/test_views_tool.py`
- `S01` `M` `src/cadrumo_runtime/commands/recovery.py`
- `S01` `verify:` `uv run --no-sync pytest -q src/cadrumo/entrypoints/installation src/cadrumo/entrypoints/cli/config/tests/test_installation_cli.py` -> `pass`
- `S01` `verify:` `uv run --no-sync pytest -q -m '' src/cadrumo_mcp/mcp/tests/test_views_tool.py src/cadrumo_mcp/mcp/tests/test_emitted_view_links.py src/cadrumo_client/contracts/tests` -> `pass`
- `S01` `verify:` `uv run --no-sync lint-imports --config .importlinter --no-cache` -> `pass`
- `S01` `verify:` `cmake --build build/windows-x64 --config Debug --target desktop-host-unit-test` -> `pass`
- `S01` `verify:` `cmake --build build/windows-x64 --config Debug --target desktop-host-unit-clippy` -> `pass`
- `S01` `verify:` `node scripts/typecheck.mjs; eslint .` -> `pass`
- `S01` `verify:` `npx playwright test tests/scenarios/installation.spec.ts tests/scenarios/agent-page-links.spec.ts` -> `pass`
- `S03` `M` `src/cadrumo_client/contracts/navigation.toml`
- `S03` `M` `src/cadrumo_client/contracts/tests/navigation_shipped_views.json`
- `S03` `M` `src/cadrumo_client/contracts/tests/test_navigation_register.py`
- `S03` `M` `src/cadrumo/locales/ca/common.yml`
- `S03` `M` `src/cadrumo/locales/en/common.yml`
- `S03` `M` `src/cadrumo/locales/es/common.yml`
- `S03` `M` `src/cadrumo/locales/hu/common.yml`
- `S03` `M` `dev/locales/tests/test_search_initialism_aliases.py`
- `S03` `M` `native/desktop/frontend/src/App.tsx`
- `S03` `M` `native/desktop/frontend/src/shell/navigation/windowViews.ts`
- `S03` `M` `native/desktop/frontend/src/shell/windowViewApplication.ts`
- `S03` `M` `native/desktop/frontend/src/dev/agentFixtureTriggers.ts`
- `S03` `M` `native/desktop/frontend/tests/scenarios/agent-page-links.spec.ts`
- `S03` `M` `native/desktop/frontend/tests/scenarios/navigation-guards.spec.ts`
- `S03` `M` `native/desktop/frontend/tests/scenarios/navigation-register.spec.ts`
- `S03` `M` `native/desktop/tests/ux/agent-view-links.test.mjs`
- `S03` `verify:` `pytest-src/cadrumo_client/contracts/tests` -> `pass`
- `S03` `verify:` `pytest-dev/locales/tests` -> `pass`
- `S03` `verify:` `node-scripts/typecheck.mjs` -> `pass`
- `S03` `verify:` `playwright-agent-page-links+navigation-register+navigation-guards` -> `pass`
- `S03` `by:` `W-148A`

## Notes

- `S01` S01 open: commit d2a7be82bb moves the shared act derivation only; served catalogue, CLI leaves, host commands and the window screen remain, pending the recovery-code channel choice reported to ISSUES
- `S01` Screen lives in native/desktop/frontend/src/components/installation, not components/settings; Settings opens it.
- `S01` tests/scenarios/palette.spec.ts:533 (ledger invoice selection) fails in this worktree; it touches no installation code.
- `S03` palette.spec.ts:241 fails at HEAD as well; its TUI rail test is removed in S04
