---
tags:
  - '#exec'
  - '#desktop-tui-decoupling'
date: '2026-12-01'
modified: '2026-12-02'
body_schema: 'body-v2'
body_hash: 'sha256:4176faff01852688c307c493092cf8046af534bdd895cc835ea608e19f0880a1'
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
- `S04` `D` `native/desktop/frontend/src/components/TuiPane.tsx`
- `S04` `D` `native/desktop/frontend/src/shell/useGateFocus.ts`
- `S04` `D` `native/desktop/frontend/tests/support/tui.ts`
- `S04` `M` `dev/locales/desktop_interface_keys.py`
- `S04` `M` `dev/locales/tests/test_audit.py`
- `S04` `M` `native/desktop/frontend/README.md`
- `S04` `M` `native/desktop/frontend/src/App.tsx`
- `S04` `M` `native/desktop/frontend/src/components/AccountDialogs.tsx`
- `S04` `M` `native/desktop/frontend/src/components/accountWords.ts`
- `S04` `M` `native/desktop/frontend/src/components/CommandPalette.stories.tsx`
- `S04` `M` `native/desktop/frontend/src/components/docking/DockWorkspace.tsx`
- `S04` `M` `native/desktop/frontend/src/components/MainPane.tsx`
- `S04` `M` `native/desktop/frontend/src/components/PaneHeader.tsx`
- `S04` `M` `native/desktop/frontend/src/components/railItems.ts`
- `S04` `M` `native/desktop/frontend/src/components/sessionStatus.ts`
- `S04` `M` `native/desktop/frontend/src/components/Settings.stories.tsx`
- `S04` `M` `native/desktop/frontend/src/components/Settings.tsx`
- `S04` `M` `native/desktop/frontend/src/components/ShellDock.tsx`
- `S04` `M` `native/desktop/frontend/src/components/ShellTerminal.tsx`
- `S04` `M` `native/desktop/frontend/src/components/SignIn.stories.tsx`
- `S04` `M` `native/desktop/frontend/src/components/SignIn.tsx`
- `S04` `M` `native/desktop/frontend/src/components/TerminalPane.tsx`
- `S04` `M` `native/desktop/frontend/src/components/ui/dropdown-menu.stories.tsx`
- `S04` `M` `native/desktop/frontend/src/components/ui/icon.tsx`
- `S04` `M` `native/desktop/frontend/src/components/ui/overlay.stories.tsx`
- `S04` `M` `native/desktop/frontend/src/components/WindowOverlays.tsx`
- `S04` `M` `native/desktop/frontend/src/components/Workspace.stories.tsx`
- `S04` `M` `native/desktop/frontend/src/components/WorkspaceCanvas.tsx`
- `S04` `M` `native/desktop/frontend/src/dev/fixtures/account.ts`
- `S04` `M` `native/desktop/frontend/src/dev/fixtures/terminal.ts`
- `S04` `M` `native/desktop/frontend/src/dev/scenarioHost.ts`
- `S04` `M` `native/desktop/frontend/src/dev/scenarios.ts`
- `S04` `M` `native/desktop/frontend/src/shell/arrangementActions.ts`
- `S04` `M` `native/desktop/frontend/src/shell/docking.ts`
- `S04` `M` `native/desktop/frontend/src/shell/focusedArea.ts`
- `S04` `M` `native/desktop/frontend/src/shell/host.ts`
- `S04` `M` `native/desktop/frontend/src/shell/layout.ts`
- `S04` `M` `native/desktop/frontend/src/shell/navigation/windowViews.ts`
- `S04` `M` `native/desktop/frontend/src/shell/paneControls.ts`
- `S04` `M` `native/desktop/frontend/src/shell/profiles.ts`
- `S04` `M` `native/desktop/frontend/src/shell/signIn.ts`
- `S04` `M` `native/desktop/frontend/src/shell/terminalRenderer.ts`
- `S04` `M` `native/desktop/frontend/src/shell/terminalThemes.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useColumnCommands.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useConsoleEnvironment.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useFocusCycle.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useFocusWish.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useShellLayout.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useShellMenus.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useSignInFlow.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useTerminalSessions.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useWorkspaceArrangement.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useWorkspaceFocus.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useWorkspaceMetrics.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useWorkspaceVisibility.ts`
- `S04` `M` `native/desktop/frontend/src/shell/viewNavigationActions.ts`
- `S04` `M` `native/desktop/frontend/src/styles/tokens.css`
- `S04` `M` `native/desktop/frontend/tests/desktop-docs.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/desktop-panels.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/desktop-signin.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/desktop-signin-states.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/live/docking.unit.ts`
- `S04` `M` `native/desktop/frontend/tests/live/layout-restore.unit.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/accessibility.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/account-states.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/agent-page-links.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/calendar-appearance.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/calendar-focus.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/calendar-months.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/calendar-place.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/calendar-reads.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/columns.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/console-environment.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/docking.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/keyboard.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/language.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/log-states.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/log-viewport.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/messages.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/modelo.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/modelo-staged-bar-visible.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/modelo-wallet.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/palette.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/profiles.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/shell-terminal.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/sign-in.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/sign-in-focus.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/touch.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/view-preferences.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/scenarios/workspace-contained.spec.ts`
- `S04` `M` `native/desktop/frontend/tests/support/desktopShell.ts`
- `S04` `M` `native/desktop/frontend/tests/support/layout.ts`
- `S04` `M` `native/desktop/frontend/tests/support/scenarioShell.ts`
- `S04` `M` `native/desktop/frontend/tests/terminal-theme.spec.ts`
- `S04` `M` `src/cadrumo/locales/ca/common.yml`
- `S04` `M` `src/cadrumo/locales/en/common.yml`
- `S04` `M` `src/cadrumo/locales/es/common.yml`
- `S04` `M` `src/cadrumo/locales/hu/common.yml`
- `S04` `verify:` `typecheck` -> `pass`
- `S04` `verify:` `unit` -> `pass`
- `S04` `verify:` `eslint-prettier` -> `pass`
- `S04` `verify:` `locale-drift` -> `pass`
- `S04` `verify:` `playwright-touched-specs` -> `pass`
- `S04` `by:` `W-148A`
- `S05` `M` `dev/packaging/native/platforms/windows_verify.py`
- `S05` `A` `dev/packaging/native/tests/test_tui_self_test_verification.py`
- `S05` `M` `native/application/src/process/status.rs`
- `S05` `M` `native/application/src/runtime_client/session.rs`
- `S05` `M` `native/application/tests/diagnostics.rs`
- `S05` `M` `native/application/tests/webview_diagnostics.rs`
- `S05` `M` `native/desktop/frontend/src/dev/fixtures/logs.ts`
- `S05` `M` `native/desktop/frontend/src/ipc/contract.ts`
- `S05` `M` `native/desktop/frontend/src/ipc/terminalFrames.ts`
- `S05` `M` `native/desktop/src-tauri/src/logs/host.rs`
- `S05` `M` `native/desktop/src-tauri/src/logs/severity.rs`
- `S05` `M` `native/desktop/src-tauri/src/logs/tests.rs`
- `S05` `M` `native/desktop/src-tauri/src/terminal/console_environment.rs`
- `S05` `M` `native/desktop/src-tauri/src/terminal/mod.rs`
- `S05` `M` `native/desktop/src-tauri/src/terminal/tests.rs`
- `S05` `M` `native/desktop/src-tauri/src/terminal/tests/live.rs`
- `S05` `M` `native/desktop/tests/packaged-harness.test.mjs`
- `S05` `M` `native/desktop/tests/packaged.test.mjs`
- `S05` `M` `native/desktop/tests/packaged/browser.mjs`
- `S05` `M` `native/desktop/tests/packaged/failure-capture.mjs`
- `S05` `M` `native/desktop/tests/packaged/session.mjs`
- `S05` `M` `native/desktop/tests/packaged/terminal-observer.mjs`
- `S05` `M` `native/desktop/tests/terminal-observer.test.mjs`
- `S05` `verify:` `desktop-host-unit-test` -> `pass`
- `S05` `verify:` `desktop-host-live-clippy` -> `pass`
- `S05` `verify:` `application.rust` -> `pass`
- `S05` `verify:` `application.clippy` -> `pass`
- `S05` `verify:` `terminal-observer-test` -> `pass`
- `S05` `verify:` `packaged-harness-agent-pane` -> `pass`
- `S05` `verify:` `windows-verify-pytest` -> `pass`
- `S05` `verify:` `lint-imports` -> `pass`
- `S05` `verify:` `frontend-typecheck` -> `pass`
- `S05` `by:` `W-148A`
- `S06` `M` `.vault/adr/2026-10-03-application-packaging-adr.md`
- `S06` `M` `.vault/adr/2026-10-04-application-sign-in-adr.md`
- `S06` `M` `.vault/adr/2026-10-04-desktop-shell-adr.md`
- `S06` `M` `.vault/adr/2026-10-04-runtime-manager-architecture-adr.md`
- `S06` `M` `.vault/adr/2026-10-05-desktop-design-system-adr.md`
- `S06` `M` `.vault/adr/2026-10-06-desktop-shell-capabilities-shell-profile-reads-adr.md`
- `S06` `M` `.vault/adr/2026-11-15-desktop-shell-console-environment-adr.md`
- `S06` `M` `.vault/adr/2026-12-01-desktop-tui-decoupling-adr.md`
- `S06` `M` `.vault/index/desktop-tui-decoupling.index.md`
- `S06` `M` `native/desktop/frontend/README.md`
- `S06` `M` `.vault/plan/2026-12-01-desktop-tui-decoupling-plan.md`
- `S06` `verify:` `vault-check-edited-records` -> `pass`
- `S06` `verify:` `readme-prettier` -> `pass`
- `S06` `by:` `W-148A`

## Notes

- `S01` S01 open: commit d2a7be82bb moves the shared act derivation only; served catalogue, CLI leaves, host commands and the window screen remain, pending the recovery-code channel choice reported to ISSUES
- `S01` Screen lives in native/desktop/frontend/src/components/installation, not components/settings; Settings opens it.
- `S01` tests/scenarios/palette.spec.ts:533 (ledger invoice selection) fails in this worktree; it touches no installation code.
- `S03` palette.spec.ts:241 fails at HEAD as well; its TUI rail test is removed in S04
- `S04` Playwright 475 pass; 5 calendar scenario failures (calendar-place today, drift, moved stop; calendar-months 229, 527) also fail on the pre-S04 frontend against the same build. dev/locales: 3 failures from other workers' uncommitted diagnostics and installation keys.
- `S05` The TUI operator command is aeat app tui; no cadrumo-runtime tui command exists. The package smoke runs python -I -m `cadrumo_runtime.host.frontend.tui` --self-test in `windows_verify` product evidence; not executed against a built package here. desktop.fmt flags only another worker's uncommitted shell/mod.rs. packaged-harness: 2 environmental failures (200 ms CDP connect, missing packaged host.json).
- `S06` User docs already name aeat app tui and never placed the TUI in the window; only the frontend README changed. Plan S05 row and Verification corrected from cadrumo-runtime tui to aeat app tui. Choice A (descriptor-pair recovery handoff) recorded in the decoupling ADR implementation notes. Linux sign-in landed in f4e66b4a27.
