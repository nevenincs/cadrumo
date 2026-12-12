---
tags:
  - '#adr'
  - '#desktop-tui-decoupling'
date: '2026-12-01'
modified: '2026-12-08'
body_schema: 'body-v2'
body_hash: 'sha256:c6cb21741c280a5a64bc31c3c285c4aa736daf606197d4d0e1a499926bd05856'
related:
  - "[[2026-10-04-desktop-shell-adr]]"
  - "[[2026-10-04-application-sign-in-adr]]"
  - "[[2026-10-05-desktop-design-system-adr]]"
  - "[[2026-10-03-application-packaging-adr]]"
  - "[[2026-10-04-runtime-manager-architecture-adr]]"
  - "[[2026-11-15-desktop-shell-console-environment-adr]]"
  - "[[2026-10-06-desktop-shell-capabilities-shell-profile-reads-adr]]"
  - '[[2026-12-01-desktop-tui-decoupling-reference]]'
---

# `desktop-tui-decoupling` adr: `The desktop never starts the TUI: an Instalación screen and a Linux desktop sign-in replace the embedded pane` | (**status:** `accepted`)

Accepted by the operator on 2026-12-01. Basis: the operator's ruling and three answers quoted under Considerations, given in the session that commissioned this record and relayed by ISSUES. The answers approve the ruling, the sequence and the amendments listed under Constraints; the Implementation hypotheses are execution detail within them.

## Problem Statement

The desktop embeds the Textual TUI in a terminal pane ("Espacio de trabajo"), with a rail button, `Mod+Shift+T`, an agent and palette link (register element `terminal`) and a host terminal kind that starts `cadrumo_runtime.host.frontend.tui`. The operator ruled that the TUI is internal and must never trigger from the desktop. Two capabilities reach the person on the desktop only through that pane today: the sessionless installation acts, and sign-in on Linux, where the desktop's own sign-in is not offered (`native/desktop/src-tauri/src/shell/sign_in/mod.rs:1059`). Removing the pane first would leave both without a desktop door.

## Considerations

- Operator ruling, 2026-12-01, verbatim: "TUI really is meant to be internal and not user facing (when using the cli only tui makes sense but it should never trigger when operating the desktop UX in tauri)."
- Operator answers, 2026-12-01, verbatim labels: removal "Remove, Linux sign-in first"; installation acts "Desktop Settings screen"; console "Allow it".
- The installation acts are the runtime's sessionless door, declared once in `INSTALLATION_ACT_CONTRACTS` (`src/cadrumo_client/contracts/installation_requests.py:729`). The only interactive offer of them is `src/cadrumo/entrypoints/tui/installation/`, which derives every form from that table (`acts.py:4`).
- `2026-10-06-desktop-shell-capabilities-shell-profile-reads-adr` (amendment 2026-11-20) leaves the register's `installation` element without a surface because `2026-10-04-desktop-shell-adr` keeps installation administration out of the shell.
- The desktop already runs sessionless, credential-bearing acts as closed, token-checked host commands that start the canonical CLI with secrets on standard input (`2026-10-04-desktop-shell-adr`, password change; `2026-10-04-application-sign-in-adr`, profile creation through a runtime installation act).
- Standing operator orders: surfaces render backend only; labels, states and refusals are served by Python; contract types are generated, never hand-copied.
- The read-only impact map of the removal lists the pane, rail item, actions, layouts, about 40 window specs, the register element, the host terminal kind and the packaged checks.

## Considered options

- **Remove the pane now and leave installation acts and Linux sign-in to the CLI:** rejected by the operator's "Remove, Linux sign-in first" and "Desktop Settings screen".
- **Keep the pane but never open it by default:** rejected by the ruling; the TUI must never trigger from the desktop.
- **Replace the doors first, then remove the pane (chosen):** a Settings, Instalación screen and a Linux desktop sign-in land before any removal; the CLI is the only installation door in the meantime.

## Constraints

1. The desktop never starts, shows, focuses or links to the TUI, and never reacts to it. A person may start the TUI by hand in the console pane; that is a command they type, and the app never issues it.
2. The TUI stays a CLI interface (`cadrumo-runtime tui`, `src/cadrumo/entrypoints/tui`, `src/cadrumo_runtime/host/frontend/tui`), unchanged by this decision, and keeps a packaged smoke check on the CLI side.
3. Sequence: (a) the Settings, Instalación screen and (b) a Linux desktop sign-in land first; then (c) the agent and palette `terminal` door closes, its register element retired append-only so old links refuse cleanly; then (d) the pane leaves the frontend; then (e) the host's `Kind::Tui` and the window's packaged TUI checks go; then (f) documentation and README follow.
4. The Instalación screen offers every act the runtime's installation table serves, derived from that table and served by Python: act list, families, form members, labels, previews, outcomes and refusals. The window and the host hold no installation logic or wording of their own and keep no copy of the table.
5. A changing act is previewed and runs only after the person's explicit confirmation, as the runtime requires (`confirmed`). A passphrase reaches the act only through the host's secret channel (raw command body, helper standard input) and is wiped after use. A recovery code is shown once and installed only after the person types it back; it never enters window storage, logs, diagnostics or arguments.
6. Every control on the screen either acts or shows why it cannot, and each act is logged by the host with its act name and outcome, never a value.
7. Amendments, applied by the plan's documentation Step:
   - `2026-10-04-desktop-shell-adr`: the main area holds the documentation and pages, not the TUI; terminal kinds are `console` and `python`; `Mod+Shift+T` and the TUI rail button are retired; the close prompt keyed to a TUI interaction is retired; the shell offers the sessionless installation acts on a Settings, Instalación screen through closed host commands, an exception to "no runtime control" limited to that table.
   - `2026-10-06-desktop-shell-capabilities-shell-profile-reads-adr`: the `installation` element gains its surface, the Instalación screen.
   - `2026-10-04-application-sign-in-adr`: the desktop sign-in is offered on Linux; the desktop never hands sign-in or `PROFILE_LOCKED` resume to a TUI.
   - `2026-10-05-desktop-design-system-adr`: the sign-in dialog opens whenever the active profile has no live sign-in, not when "the TUI pane would otherwise start"; the rail order drops the TUI item.
   - `2026-10-03-application-packaging-adr`: `cadrumo.exe` presents no TUI; the TUI remains a console interface, checked by a CLI-side packaged smoke.
   - `2026-10-04-runtime-manager-architecture-adr`: "Approval prompts belong to the TUI" reads "Approval prompts belong to the frontend that submitted the operation; the desktop answers its own and never hands one to a TUI."
   - `2026-11-15-desktop-shell-console-environment-adr`: the `tui` kind is removed; the `console` kind's environment is unchanged.

## Implementation

We will add the Instalación screen and the Linux desktop sign-in, then remove the embedded pane and every desktop door to the TUI, in the sequence of Constraint 3, under `2026-12-01-desktop-tui-decoupling-plan`.

Implementation hypotheses, which may change within the constraints:

- The act catalogue and outcome presentation that the TUI derives today move out of `src/cadrumo/entrypoints/tui/installation/` into a frontend-neutral owner shared by the TUI and a CLI leaf; the desktop host runs that leaf as a closed helper command, as it runs password change, and passes its served JSON to the window unchanged.
- The recovery-code read-back uses a two-step helper exchange: the helper delivers the code once, the window shows it, and the person's typed copy returns through the host's raw body and the helper's standard input.
- The Linux sign-in uses the observer that `2026-10-04-application-sign-in-adr` requires before a positively observed sign-in is claimed.

## Rationale

Replacing the doors before removing the pane keeps every capability the operator wants on the desktop reachable at every point of the sequence, and the CLI covers the gap. Deriving the screen from the runtime's own table keeps one owner for each act, as the TUI already does, so an act the runtime gains appears on both without a second declaration. Reusing the helper-command pattern adds no new runtime door and no new authority in the window.

## Consequences

- The desktop has no embedded TUI; Linux persons sign in through the desktop, and installation work has a desktop screen.
- About 40 window specs that use the TUI pane as a focus target are rewritten; saved layouts that name the pane degrade to the default.
- Sign-in staleness: the pane's exit no longer re-reads the sign-in status; external CLI sign-outs must reach the window through runtime cues.
- Reconsider if the Linux sign-in cannot positively observe login, or if an installation act cannot be expressed through a served, confirmation-gated form.

## Implementation notes 2026-12-02

Recorded by Step `S06` of `2026-12-01-desktop-tui-decoupling-plan`. These correct execution detail; the constraints are unchanged.

- The TUI's command is `aeat app tui`. No `cadrumo-runtime tui` command exists; Constraint 2 names the same TUI.
- The recovery-code read-back hypothesis was replaced (choice A). The command line hands the code over on its existing descriptor pair, which moved to the client package so both executables share one preflight. The host passes the helper two inherited pipes: the code arrives once on the first, the window shows it, and the person's typed copy goes back on the second, or the host closes it to decline. The copy never travels on the helper's standard input.
- The CLI-side packaged smoke runs in Windows package verification: it starts the module `aeat app tui` launches with its headless self-test flag and requires exit 0.

Rewritten 2026-12-08 under `2026-12-08-external-agent-mcp-adr` (constraints 46 and 51), accepted on the operator's ruling of 2026-12-08 that a system screen lock has no bearing on access.
