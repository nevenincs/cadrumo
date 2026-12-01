---
tags:
  - '#reference'
  - '#desktop-tui-decoupling'
date: '2026-12-01'
modified: '2026-12-01'
body_schema: 'body-v2'
body_hash: 'sha256:d42cdf253c38ccdee06de5ce73c604c055919a0b9046084f5defc01a76f769eb'
related: []
---

# `desktop-tui-decoupling` reference: `Where the desktop reaches the TUI, and the installation acts it would lose`

Read-only map of the desktop code that starts, shows or links to the embedded TUI, and of the capabilities that reach the desktop only through it. Sources: the desktop frontend, the Tauri host, the navigation register and the TUI installation area, read on 2026-12-01.

## Summary

- **Pane and rail.** The rail item `tui` with dock pane `tui` is declared at `native/desktop/frontend/src/components/railItems.ts:336-347`; `tuiVisible` is threaded through the same file (`railItems.ts:35`, `railItems.ts:74`). The pane itself is `native/desktop/frontend/src/components/TuiPane.tsx`, docked by `native/desktop/frontend/src/components/ShellDock.tsx`.
- **Shortcut and commands.** `showTui` is `native/desktop/frontend/src/shell/useColumnCommands.ts:47`; the `Mod+Shift+T` binding is `native/desktop/frontend/src/shell/viewNavigationActions.ts:227` (`KeyT`).
- **Agent and palette door.** The navigation register declares element `terminal` for the window at `src/cadrumo_client/contracts/navigation.toml:181-184`; a link to it calls `showTui()` at `native/desktop/frontend/src/shell/windowViewApplication.ts:48`. The register's `retired` list is append-only (`navigation.toml:24-28`).
- **Host process.** The host terminal kind `Kind::Tui` starts `python -I -m cadrumo_runtime.host.frontend.tui` (`native/desktop/src-tauri/src/terminal/mod.rs:45`, `mod.rs:50`, `mod.rs:83-91`, process role `ProcessRole::Tui`).
- **Tests.** 21 window specs under `native/desktop/frontend/tests/` call `showTui`, many only to obtain a focus target.
- **Linux sign-in.** The desktop's own sign-in is offered only on Windows and macOS: `supported()` is `cfg!(any(windows, target_os = "macos"))` at `native/desktop/src-tauri/src/shell/sign_in/mod.rs:1059-1061`. On Linux the person signs in inside the TUI pane.
- **Installation acts.** The runtime's sessionless acts are declared once in `INSTALLATION_ACT_CONTRACTS` (`src/cadrumo_client/contracts/installation_requests.py:729`), over the closed `InstallationAct` enumeration (`installation_requests.py:88-108`): storage inventory, check, init and reclaim; profile list and create; reset start, status and resume; archive inspect, import-prepare and import; recovery enrol and disable; repair report, logs and profile; report verify. Each contract states whether the act changes records, takes a passphrase secret, delivers a secret (recovery code) and which act reads its outcome.
- **Their only interactive offer.** `src/cadrumo/entrypoints/tui/installation/acts.py:305` derives every act's form from the table; `act_screen.py:324-347` previews a changing act, asks once for confirmation and only then sends `confirmed=True`; `recovery_handover.py:50-73` shows a delivered recovery code and returns the person's typed read-back. Outcome wording is `rendering.py` (`present_outcome`) over the `tui.installation.*` keys in the four `common.yml` catalogues.
- **Register state.** The `installation` element is declared with no surface (`navigation.toml:128-134`) because the desktop shell keeps installation administration out of the window.
- **Existing desktop pattern for sessionless acts.** The host runs closed, token-checked helper commands that start the canonical CLI with `--format json` and secrets on standard input (`native/desktop/src-tauri/src/shell/sign_in/mod.rs:945-977`); the helper lane is `native/desktop/src-tauri/src/shell/sign_in/process.rs`, which passes one secret and closes standard input.
- **CLI coverage.** The CLI already exposes most acts as commands (`config storage`, `config repair`, `config profile archive`, `config profile recovery`, `config reset`; see `src/cadrumo/entrypoints/cli/command_operation_table.py:379-469`), but only the reset commands send installation acts through `src/cadrumo/entrypoints/cli/operation_installation.py`.
