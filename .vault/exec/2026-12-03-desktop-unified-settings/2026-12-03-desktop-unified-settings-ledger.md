---
tags:
  - '#exec'
  - '#desktop-unified-settings'
date: '2026-12-03'
modified: '2026-12-03'
body_schema: 'body-v2'
body_hash: 'sha256:b5a72cddcf565a4e1caa2631ea91eb9d20ffda01116e25785a9b4b510053adc8'
related:
  - "[[2026-12-03-desktop-unified-settings-plan]]"
---

<!-- Machine-owned, whole file: `vaultspec-core vault exec log` creates it
     on first use and appends every row; never hand-edit it. Add no
     frontmatter fields. Wiki-links belong in `related:` only.

     ONE ledger per plan, the only execution artifact. Each row's first
     column names its Step. -->

# `desktop-unified-settings` ledger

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

- `S01` `M` `native/desktop/frontend/src/App.tsx`
- `S01` `M` `native/desktop/frontend/src/components/Settings.stories.tsx`
- `S01` `M` `native/desktop/frontend/src/components/Settings.tsx`
- `S01` `M` `native/desktop/frontend/src/components/WindowOverlays.tsx`
- `S01` `M` `native/desktop/frontend/src/components/railItems.ts`
- `S01` `M` `native/desktop/frontend/src/shell/layout.ts`
- `S01` `M` `native/desktop/frontend/src/shell/useSignInFlow.ts`
- `S01` `M` `native/desktop/frontend/src/shell/useWindowAppearance.ts`
- `S01` `M` `native/desktop/frontend/src/shell/useWindowOverlays.ts`
- `S01` `M` `native/desktop/frontend/src/shell/useWorkspaceArrangement.ts`
- `S01` `M` `native/desktop/frontend/src/shell/windowActions.ts`
- `S01` `M` `native/desktop/frontend/src/styles/base.css`
- `S01` `M` `native/desktop/frontend/src/styles/theme.css`
- `S01` `M` `native/desktop/frontend/src/styles/tokens.css`
- `S01` `A` `native/desktop/frontend/src/shell/SettingsContext.tsx`
- `S01` `A` `native/desktop/frontend/src/shell/settingsNavigation.ts`
- `S01` `A` `native/desktop/frontend/tests/live/settings-navigation.unit.ts`
- `S01` `A` `native/desktop/frontend/tests/live/settings-preferences.unit.ts`
- `S01` `verify:` `scoped ESLint and Prettier` -> `pass`
- `S01` `verify:` `node navigation/preference/layout/style tests (28 tests)` -> `pass`
- `S01` `verify:` `15-root TypeScript import graph (0 diagnostics)` -> `pass`
- `S01` `verify:` `strict controller TypeScript` -> `pass`
- `S01` `verify:` `CMake frontend-generated and desktop-window-fixtures` -> `pass`
- `S01` `by:` `gpt-6.1-sol-high`
- `S02` `M` `.vault/adr/2026-10-04-desktop-shell-adr.md`
- `S02` `M` `.vault/adr/2026-10-05-desktop-design-system-adr.md`
- `S02` `M` `dev/locales/desktop_interface_keys.py`
- `S02` `M` `dev/locales/signal_spelling_reviewed_words_ca.py`
- `S02` `M` `dev/locales/signal_spelling_reviewed_words_en.py`
- `S02` `M` `dev/locales/signal_spelling_reviewed_words_es.py`
- `S02` `M` `dev/locales/signal_spelling_reviewed_words_hu.py`
- `S02` `A` `dev/locales/tests/test_bundled_font_spelling.py`
- `S02` `M` `native/desktop/frontend/src/App.tsx`
- `S02` `M` `native/desktop/frontend/src/components/Settings.stories.tsx`
- `S02` `M` `native/desktop/frontend/src/components/Settings.tsx`
- `S02` `A` `native/desktop/frontend/src/components/settings/PreferenceSections.tsx`
- `S02` `A` `native/desktop/frontend/src/components/settings/SettingsNavigation.tsx`
- `S02` `A` `native/desktop/frontend/src/shell/settingsPreferences.ts`
- `S02` `A` `native/desktop/frontend/src/shell/settingsSearch.ts`
- `S02` `M` `native/desktop/frontend/src/shell/useWindowAppearance.ts`
- `S02` `M` `native/desktop/frontend/src/shell/windowActions.ts`
- `S02` `M` `native/desktop/frontend/src/styles/tokens.css`
- `S02` `A` `native/desktop/frontend/tests/live/settings-search.unit.ts`
- `S02` `M` `src/cadrumo/locales/ca/common.yml`
- `S02` `M` `src/cadrumo/locales/en/common.yml`
- `S02` `M` `src/cadrumo/locales/es/common.yml`
- `S02` `M` `src/cadrumo/locales/hu/common.yml`
- `S02` `verify:` `scoped ESLint Prettier configured import-graph types and Ruff ty` -> `pass`
- `S02` `verify:` `node settings-search and stylesheet tests (9 tests)` -> `pass`
- `S02` `verify:` `pytest bundled-font spelling actual dictionaries (6 tests)` -> `pass`
- `S02` `verify:` `live Storybook Playwright font scale reset OS search no-results Spanish and Hungarian checks` -> `pass`
- `S02` `verify:` `just check-locales` -> `fail`
- `S02` `by:` `gpt-6.1-sol-medium`
- `S03` `M` `native/desktop/frontend/src/App.tsx`
- `S03` `M` `native/desktop/frontend/src/components/AgentColumn.tsx`
- `S03` `M` `native/desktop/frontend/src/components/AgentPane.tsx`
- `S03` `M` `native/desktop/frontend/src/components/ShellDock.tsx`
- `S03` `M` `native/desktop/frontend/src/components/WindowOverlays.tsx`
- `S03` `M` `native/desktop/frontend/src/components/agent/AgentSettingsPanel.tsx`
- `S03` `M` `native/desktop/frontend/src/components/agent/AgentSettingsPopover.tsx`
- `S03` `M` `native/desktop/frontend/src/components/agent/agentColumnView.ts`
- `S03` `M` `native/desktop/frontend/src/components/settings/AgentAccess.tsx`
- `S03` `M` `native/desktop/frontend/src/components/settings/LocalModels.tsx`
- `S03` `M` `native/desktop/frontend/src/components/settings/ProviderSettings.tsx`
- `S03` `M` `native/desktop/frontend/src/components/settings/TaskAssignments.tsx`
- `S03` `M` `native/desktop/frontend/src/shell/useReadingModelPicker.ts`
- `S03` `A` `native/desktop/frontend/src/components/agent/AgentSettingsDestination.tsx`
- `S03` `verify:` `scoped Prettier ESLint and 14-root TypeScript import graph` -> `pass`
- `S03` `verify:` `real-App Agent parity across 16 distinct scenarios with resolved reruns` -> `pass`
- `S03` `by:` `gpt-6.1-sol-high`
- `S04` `M` `dev/locales/desktop_interface_keys.py`
- `S04` `M` `native/desktop/frontend/src/App.tsx`
- `S04` `M` `native/desktop/frontend/src/components/WindowOverlays.tsx`
- `S04` `M` `native/desktop/frontend/src/components/installation/InstallationDialog.tsx`
- `S04` `M` `native/desktop/frontend/src/components/setup/ProvisioningPanel.tsx`
- `S04` `M` `native/desktop/frontend/src/shell/provisioning.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useWindowOverlays.ts`
- `S04` `M` `native/desktop/frontend/src/shell/useWindowSetup.ts`
- `S04` `M` `src/cadrumo/locales/ca/common.yml`
- `S04` `M` `src/cadrumo/locales/en/common.yml`
- `S04` `M` `src/cadrumo/locales/es/common.yml`
- `S04` `M` `src/cadrumo/locales/hu/common.yml`
- `S04` `A` `native/desktop/frontend/src/components/installation/InstallationContent.tsx`
- `S04` `A` `native/desktop/frontend/src/components/setup/ProvisioningContent.tsx`
- `S04` `A` `native/desktop/frontend/src/shell/useInstallation.ts`
- `S04` `verify:` `scoped ESLint Prettier configured TypeScript import graph (0 diagnostics)` -> `pass`
- `S04` `verify:` `latest immutable installation setup guard search reader locale scenarios (24 cases)` -> `pass`
- `S04` `verify:` `applicable unchanged setup action scenarios (49 cases)` -> `pass`
- `S04` `verify:` `canonical chrome generation and four-locale focused Settings spelling (6 tests)` -> `pass`
- `S04` `by:` `gpt-6.1-sol-high`

## Notes

- `S02` Broad locale scan reported 180 aggregate findings; introduced Settings font/spelling observations resolved with focused actual-dictionary coverage in four locales. Broader inventory attribution and integrated gate remain S06 work; no broad pass claimed. App follow-system call-site hunk staged with its changed hook; remaining Agent composition belongs to S03.
- `S03` Initial three scenario failures resolved: two obsolete modal selectors migrated in temporary parity copies and real task-picker outside-dismissal fixed. Permanent scenario migration is S05; destination LayerContainer and native hosting remain S06.
- `S04` Native owned-window/remount acceptance remains S06 after clean pushed dependency; no native proof claimed. Permanent scenario/story migration and obsolete wrapper retirement remain S05.
