---
tags:
  - '#plan'
  - '#desktop-tui-decoupling'
date: '2026-12-01'
tier: L1
related:
  - '[[2026-12-01-desktop-tui-decoupling-adr]]'
modified: '2026-12-02'
body_schema: body-v2
body_hash: 'sha256:fa1559bbf5505ffd40fa4fad5c2e4b186b74500df0a4a17553ac6090bc95d6e7'
---

# `desktop-tui-decoupling` plan

## Description

Approved 2026-12-01. Basis: the operator's ruling of 2026-12-01 and the answers "Remove, Linux sign-in first", "Desktop Settings screen" and "Allow it", recorded with the governing decision `2026-12-01-desktop-tui-decoupling-adr` (accepted on those answers).

Make the desktop independent of the TUI. First give the two capabilities that reach the desktop only through the embedded TUI pane their own desktop doors: a Settings, Instalación screen for the sessionless installation acts (S01) and a Linux desktop sign-in (S02). Then close the agent and palette `terminal` door (S03), remove the pane from the frontend (S04), remove the host's TUI terminal kind with a CLI-side packaged smoke of the TUI (S05), and update documentation and the amended ADRs (S06). The CLI TUI itself is unchanged. Decision coverage: `2026-12-01-desktop-tui-decoupling-adr` governs every Step; it lists the amendments S06 applies.

## Steps

- [x] `S01` - Add a desktop Settings, Instalación screen that offers every installation act from the served catalogue, with preview, confirmation, secret channel and recovery-code read-back; `native/desktop/frontend/src/components/settings, native/desktop/src-tauri/src/shell/installation, src/cadrumo/entrypoints (served installation catalogue and outcome presentation)`.
- [ ] `S02` - Add a Linux desktop sign-in so the desktop sign-in is offered on Linux (owned by W-148B, a parallel worker); `native/desktop/src-tauri/src/shell/sign_in`.
- [x] `S03` - Close the agent and palette terminal door: retire the navigation register element append-only, drop its window views and locale keys; `src/cadrumo/_data navigation.toml, native/desktop/frontend/src/shell/windowViewApplication.ts`.
- [x] `S04` - Remove the embedded TUI pane from the frontend: pane, rail item, Mod+Shift+T, actions, layout migration, focus fallbacks, locale keys and rewritten specs; `native/desktop/frontend/src/components/TuiPane.tsx, ShellDock.tsx, railItems.ts, shell/useColumnCommands.ts, tests`.
- [x] `S05` - Remove Kind::Tui from the Tauri host and the packaged TUI checks, and add a CLI-side packaged smoke of aeat app tui (corrected 2026-12-02: no cadrumo-runtime tui command exists); `native/desktop/src-tauri/src/terminal/mod.rs, packaged acceptance checks`.
- [x] `S06` - Update docs, README and apply the ADR amendments the decoupling ADR lists; `docs, README.md, .vault/adr`.

## Parallelization

S01 and S02 run in parallel: S01 is owned by W-148A and S02 by W-148B, a parallel worker, with disjoint write scopes (S01: the installation screen, its host commands and the served installation catalogue; S02: `native/desktop/src-tauri/src/shell/sign_in`). S03, S04 and S05 run in order and start only after S01 and S02 have landed. S06 follows S05.

## Verification

- S01: the Instalación screen lists every act of `INSTALLATION_ACT_CONTRACTS` from the served catalogue; its Storybook story and Playwright scenario specs pass; Python tests cover the served catalogue and outcome presentation; tsc, ruff, ty and `lint-imports` pass; host unit tests pass where this worktree's build tree exists.
- S02: a Linux desktop sign-in signs in and out on a synthetic profile.
- S03 to S05: no desktop path starts the TUI; window specs pass without the pane; the CLI-side packaged smoke starts the module `aeat app tui` launches, in its headless self-test, and requires exit 0.
- The plan is complete when every Step is closed and the final review passes.
