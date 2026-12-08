---
tags:
  - '#adr'
  - '#runtime-manager-architecture'
date: '2026-12-01'
modified: '2026-12-08'
body_schema: 'body-v2'
body_hash: 'sha256:26b8793d6a1118cc64d80a50d1f07a1979f3659cb3bd2848de0bd08ad766a10c'
related:
  - "[[2026-10-08-runtime-manager-architecture-linux-placement-adr]]"
  - "[[2026-10-04-runtime-manager-architecture-adr]]"
  - "[[2026-10-04-application-sign-in-adr]]"
  - "[[2026-12-01-desktop-tui-decoupling-adr]]"
  - "[[2026-10-08-runtime-manager-architecture-linux-placement-research]]"
  - '[[2026-12-01-desktop-tui-decoupling-plan]]'
---

# `runtime-manager-architecture` adr: `Linux session binding through the user manager` | (**status:** `accepted`)

Accepted by the operator on 2026-12-01. Basis: the operator's answer "Design Linux first", relayed by ISSUES, choosing option (a) of the W-148B blocker report: bind a Linux peer to the uid's single active graphical login session, corroborated by the systemd user-manager unit and the boot id, and accept `2026-10-08-runtime-manager-architecture-linux-placement-adr`.

## Problem Statement

Linux admission binds a peer to its login only through `sd_pidfd_get_session`, which resolves a process to a logind session only while its cgroup is under a `session-*.scope`. On the default Ubuntu 24.04 GNOME profile, applications and autostart entries run under `user@UID.service/app.slice`, where that call returns ENODATA (`2026-10-08-runtime-manager-architecture-linux-placement-research`). The desktop window and the manager it hosts are therefore both refused, and Linux has no desktop sign-in. `2026-12-01-desktop-tui-decoupling-adr` requires a Linux desktop sign-in before the embedded TUI pane is removed.

## Considerations

- Admission rests on native evidence, never on an environment session name (`2026-10-04-runtime-manager-architecture-adr`, `2026-10-04-application-sign-in-adr`).
- logind lists every session of a uid with its class, type, remote flag and state; systemd names the system unit of every process, and a process of the user manager runs under `user@UID.service` with a user unit of its own.
- The boot id fences every logind observation against a reboot between reads.
- The Rust manager and the Python runtime each read logind already (`native/manager/src/linux/login.rs`, `src/cadrumo_runtime/adapters/linux_logind_native.py`); a second binding mechanism in either would let them disagree.

## Considered options

- **Session-scope binding only (today):** refuses every default GNOME launch; Linux sign-in stays unavailable. Rejected by the operator.
- **Trust `XDG_SESSION_ID` or another environment value:** any same-uid process can set it. Rejected; it is not native evidence.
- **Bind through the user manager to the uid's single active graphical session (chosen):** native facts only, refuses whenever the binding would be ambiguous.

## Constraints

1. A peer resolves to a login session by one rule, shared by the manager and the runtime. A process whose session lookup names a session keeps that session. A lookup that fails for any reason other than "no session" refuses.
2. A process with no session binds through the user manager only when all of these hold: its owner uid equals the expected owner; its system unit is exactly `user@UID.service` for that uid and it has a user unit; the uid has exactly one local graphical login session (class `user`, type `x11` or `wayland`, not remote, state `active` or `online`); that session's state is `active`; and the boot id read before and after the facts is the same.
3. Refuse when the uid has no such session, more than one, the one session is not active, the peer is outside that uid's user manager, the owner differs, the boot id changes, or any fact cannot be read. Each refusal is a typed reason, and the desktop says it in plain words.
4. No environment variable is evidence for the binding. The process is held by pidfd while its facts are read, and the binding is revalidated by pidfd as today: every revalidation reads the same facts again and must reach the same session.
5. Linux has no lock observation: a system screen lock has no bearing on access. Unattended eligibility comes from the verified logind session to which the peer is bound under this record.
6. `2026-10-08-runtime-manager-architecture-linux-placement-adr` is accepted with this record. The amendment of `2026-10-04-application-sign-in-adr` that offers the desktop sign-in on Linux is listed in `2026-12-01-desktop-tui-decoupling-adr` and applied by its plan; its Platform scope then reads "Linux, where the peer is bound to a login session under this record".

## Implementation

We will implement the rule once per language as a pure decision over native facts, with one shared table of accept and refuse cases that both test suites run. The Rust manager's `Login` and the runtime's `NativeLogin.peer_session` collect the facts and call it. The desktop hosts the shared manager core on Linux as it does on macOS, the manager image runs on Linux, and the desktop offers its own sign-in there.

Implementation hypotheses: the facts come from `sd_pidfd_get_session`, `sd_pidfd_get_owner_uid`, `sd_pidfd_get_unit`, `sd_pidfd_get_user_unit`, the uid's session list and `/proc/sys/kernel/random/boot_id`; the runtime reads session records over the system bus as it does today.

## Rationale

The chosen binding uses only facts the kernel, logind and systemd own, and it refuses exactly where more than one login could be meant. A same-uid process outside the user manager, a remote session or a second graphical login all fall back to refusal, so the binding grants nothing that the scope binding would not have granted on a single-login desktop.

## Consequences

- Linux desktops that place applications under the user manager can sign in from the desktop.
- A person with two graphical logins of the same account cannot sign in from either until one ends; the desktop says why.
- Same-uid processes of the user manager bind to the single graphical login. That is the accepted cost of the design.
- Unproven until a Linux host run: GNOME on Wayland and X11, KDE and other desktops, logout behaviour, and the installed autostart profile.
- Reconsider if a supported desktop runs several graphical sessions of one uid at once, or if logind gains a native per-process binding for user-manager units.

Rewritten 2026-12-08 under `2026-12-08-external-agent-mcp-adr` (constraints 46 and 51), accepted on the operator's ruling of 2026-12-08 that a system screen lock has no bearing on access.
