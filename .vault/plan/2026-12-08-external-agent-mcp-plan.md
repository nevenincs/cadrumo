---
tags:
  - '#plan'
  - '#external-agent-mcp'
date: '2026-12-08'
tier: L2
related:
  - '[[2026-12-08-external-agent-mcp-adr]]'
  - '[[2026-10-04-application-distribution-adr]]'
  - '[[2026-10-07-application-distribution-windows-versioned-msi-adr]]'
  - '[[2026-10-04-runtime-manager-architecture-adr]]'
  - '[[2026-10-08-runtime-manager-architecture-linux-placement-adr]]'
  - '[[2026-12-01-runtime-manager-architecture-linux-session-binding-adr]]'
modified: '2026-12-10'
body_schema: body-v2
body_hash: 'sha256:d09bf47e36a8323a98e6ce43dfab0f6b52b7a4dd54532d795ddd56279ac2be56'
---

<!-- RETIRED: P04, P05, P06, P07, P07a, P08, P09, P10, P11, P12, S08, S10, S11, S13, S14, S16, S17, S19, S21, S26, S27, S29, S30, S31, S32, S34, S36, S37, S38, S40, S41, S42, S43, S45, S46, S47, S48, S49, S50, S51, S52, S53, S54, S55, S56, S57, S58, S59, S60, S61, S62, S63, S64, S65, S66, S68, S69, S70, S71, S73, S74, S75, S76, S77, S78, S79, S80, S81, S82, S83, S84, S85, S92, S93, S94, S95, S96, S97 -->

# `external-agent-mcp` plan

An agent outside Cadrumo connects to the running desktop application with an API key.

## Description

Approved 2026-12-08 by the operator, on the binding architecture review. Cut down on 2026-12-10 on the operator's instruction: code first, the shortest way to an agent outside Cadrumo connecting to the running desktop application, and a plan an executor can act on.

Governing decision: `2026-12-08-external-agent-mcp-adr`. This plan now builds only its first deliverable and changes none of its constraints.

Goal: with the desktop application running and the switch on, an MCP client outside Cadrumo connects over HTTP with a key the person copied, and reads and writes that key's profile.

How it works:

- The desktop application starts `cadrumo-mcp` in HTTP mode as its child and vouches for it to the runtime. The door lives as long as the desktop and listens only while the switch is on.
- A person adds a key in Settings and copies it, or a ready-made client configuration.
- The client sends the key as a bearer on every request. The door passes it to the runtime, which verifies it and admits a session for the key's profile.

Deferred to a follow-on plan, written after `S98` passes. All of it stays required by the record before the merge into `dev`:

- Key expiry and the clock, the end-one-session act, request limits, uniform refusal timing, key redaction, decision records.
- Reachability conditions, the installer's firewall offer, installable Linux packages.
- Edit-activity facts and the overlay.
- The agent service on Linux and macOS, and the console on the internal agent path.
- Deletion of the old key paths, the lock-down move and the purge.
- The verification cases, the pruning of records and rules, the packaged acceptance and the merge.

Rules for every Step: work stays on `feature/mcp` and nothing lands in `dev` until the operator says; code is written for Windows, Linux and macOS; a schema change regenerates the contract manifest in the same commit; window text is locale keys through `dev.locales`; the window renders served facts and generated types only; no real taxpayer data and no machine, host or address in any committed file.

## Steps

### Phase `P01` - the screen lock out of access, contracts and policy

Complete. Took the system screen lock out of access and added the contracts, the key-session policy and the person-act policy table that the door builds on.

- [x] `P01.S87` - Rewrite the governance text that mandates screen-lock behaviour, before any code changes, as the first application of the outcomes of c.46: in the rule `04-external-integrations-and-local-runtime` replace the sentence on observing desktop locking by the statement that a system screen lock has no bearing on access, in the rule source and in its copy under the `cadrumo-start` references, then run `vaultspec-core sync` after a `--dry-run` preview; rewrite the screen-lock sentences of the nine records c.46 names for the screen lock (`2026-09-26-mcp-purpose-authentication-profile-access-adr`, `2026-09-26-mcp-purpose-authentication-adr`, `2026-10-04-application-sign-in-adr`, `2026-12-01-runtime-manager-architecture-linux-session-binding-adr`, `2026-10-16-idle-churn-adr`, `2026-10-04-runtime-manager-architecture-adr`, `2026-10-04-runtime-manager-architecture-supervisor-contract-adr`, `2026-10-22-startup-performance-authority-observation-adr`, `2026-12-01-desktop-tui-decoupling-adr`) through the vault edit verb, each with its one dated line; every other stale sentence of those records and rules stays with `S77` and `S78`; `.vaultspec/rules/04-external-integrations-and-local-runtime.md, .vaultspec/skills/cadrumo-start/references/04-external-integrations-and-local-runtime.md, .vault/adr/ (the records c.46 names for the screen lock)`.
- [x] `P01.S88` - Remove the screen lock as an input to access (c.51), in one change so that the tree type-checks on its commit: delete `OsLockState`, `OsLoginContext.lock_state` and `.unlocked`, the refusal code `OS_LOCKED` with its word, its precondition and its locale key, and the screen-lock branch of the old key refusal; reduce the originating-login check to a login that is present and active; turn the lock-down observation into a logout observation that revokes only on positive logout evidence, always with `OS_SESSION_UNAVAILABLE`, and make the login selector, the saved-sign-in sweep, the sign-in status and the session login observation follow it, so that an unknown state neither refuses a session nor reads as absence; drop the lock from the sign-in change tuple and base the unreported-login interval on whether logout is pushed; filter lock and unlock out of the Windows session notifications and keep logon and logoff; delete the Windows lock derivation, the macOS console-lock reader and the GNOME Shell lock producer with its data, its packaging module, their tests and their wheel-content and import-load entries; derive Linux unattended eligibility from the verified logind session; remove the screen-lock toggle of the old grant from the TUI requester, the TUI inventory and the command-line text with their two locale keys, leaving the stored field unread until `S55` deletes it; drop the lock argument from every fixture; regenerate the contract manifest and the generated types in the same commit; logout revocation, Cadrumo's own session lock, the profile lock-down and idle and absolute expiry are kept; `src/cadrumo/application/user_profile/access_contracts.py, src/cadrumo_client/contracts/access_refusals.py, src/cadrumo_client/contracts/session_policy.py, src/cadrumo/application/user_profile/access_refusal_words.py, src/cadrumo/application/user_profile/access_refusal_preconditions.py, src/cadrumo_runtime/host/profile_host.py, src/cadrumo_runtime/host/profile_lock_observation.py (renamed), src/cadrumo_runtime/host/profile_connections.py, src/cadrumo_runtime/host/login_inventory_reading.py, src/cadrumo_runtime/host/sign_in_sweep.py, src/cadrumo_runtime/host/sign_in_status.py, src/cadrumo_runtime/application/session_login_observation.py, src/cadrumo_runtime/adapters/windows_session_notifications.py, src/cadrumo_runtime/adapters/windows_login.py, src/cadrumo_runtime/adapters/linux_login.py, src/cadrumo_runtime/adapters/macos_login.py, src/cadrumo_runtime/adapters/linux_gnome_lock.py and macos_console.py (deleted), src/cadrumo_runtime/_data/gnome_login/ (deleted), src/cadrumo_runtime/host/frontend/tui/ (requester and inventory), src/cadrumo_runtime/commands/runtime_access_management.py, dev/packaging/linux_gnome_installation.py (deleted), dev/quality/metadata/ (regenerated), src/cadrumo/locales/ (through dev.locales)`.
- [x] `P01.S89` - Remove the `os_locked` token from the desktop host's session-ending codes and from the agent service's refusal mapping, correct the supervisor's stop-cause comment so that a lock there means the profile lock-down only, and rebuild the generated contract types; the agent service's stop follows sign-in presence, which no longer moves at a screen lock, so no native behaviour is added; `native/desktop/src-tauri/src/agent/person/native.rs, native/desktop/src-tauri/src/agent/supervisor.rs, src/cadrumo_agent_service/providers/persistence/store.py`.
- [x] `P01.S90` - Remove the screen lock from the product documents: delete the technical article on GNOME login observation with its index entry through its owner, rewrite the lock sentences of the articles on local runtime clients and on the TUI access workbench, and correct the native contract's sentence on the login witness to say active only; `docs/technical/articles/, native/CONTRACT.md`.
- [x] `P01.S91` - Add the screen-lock gate: a source check over `src/` and `native/`, by filesystem inclusion policy and without Git, that rejects the removed contract names, kept as a list in the gate and matched as whole names so that the kept `profile_lock_state` and the profile lock-down do not hit (`OsLockState`, the login context's `lock_state`, `OS_LOCKED`, `os_locked` and `originating_lock_unknown`; `allow_os_lock` is not in the list until `S55` deletes the stored field and adds the name), and each system's screen-lock observation interfaces used as an input (the Windows session lock and unlock notification codes anywhere but in the filter that discards them, the macOS console and session screen-lock keys, and on Linux the screen-saver and screen-shield bus interfaces and the login manager's locked hint), shown to fail on a fixture that reintroduces one; `dev/quality/tests/ (new screen-lock gate test)`.
- [x] `P01.S01` - Add the door peer class, the application-attach, door-registration and connection-ticket frames, the key-verification frame with the per-request secret, the switch record contract (on, bind, address, port, revision), the key states usable and expired, the clock state, the denial and refusal codes, the typed decision record with the origin fact of a service-tree session, and the service descriptor's attribution field (the console helper's package path and digest; optional, empty, and read by no admission) in `service_access.py`; this Step only adds, and the `api_key` login method stays in the contract until `S53`; `src/cadrumo_client/contracts/profile_access.py, src/cadrumo_client/contracts/access_refusals.py, src/cadrumo_client/contracts/service_access.py, src/cadrumo/application/user_profile/access_contracts.py`.
- [x] `P01.S02` - Implement the conditions of a key-admitted session in session policy as c.11 states them, on a policy that has had no screen-lock input since `S88`; keep the lock-down check for `HUMAN` and service-tree sessions and do not evaluate it for a key-admitted session; the `automation_enabled`, grant-lock, unattended and login-grade conditions of the old session kinds are never evaluated for a key-admitted session and stay for those kinds until `S55` deletes them with the kinds; `src/cadrumo_client/contracts/session_policy.py`.
- [x] `P01.S03` - Add the "all eligible operations" scope mode, and replace the label-keyed person-act wall by one policy table decided on session kind and verified peer class, converting the three sites that read `frontend`; the key, switch, bind, port, clock and session acts are refused for every kind but a `HUMAN` session on the verified desktop; `src/cadrumo/application/user_profile/access_policy.py, src/cadrumo/application/user_profile/operation_access_policy.py, src/cadrumo/application/operations/person_acts.py, src/cadrumo_runtime/host/profile_connection_operations.py, src/cadrumo_runtime/host/profile_connection_person_acts.py`.
- [x] `P01.S04` - Delete `SessionAuthorityDelegation.delegate()` and move its tests to the production `attend` entry; `src/cadrumo_runtime/application/session_authority_delegation.py`.
- [x] `P01.S86` - Build the door ladder: the development desktop stand-in, which attaches, spawns and registers the real door exactly as the host does, a real runtime on a synthetic profile pair and a marked development root, and the ladder probe, which enumerates the closed rung catalogue of Verification with the real `mcp` SDK client in both protocol eras and with plain HTTP requests for the refusals below the MCP layer, reports `pass`, `fail`, `not_reachable` (decided by probing the product, never from a list of Steps: a rung's capability is the conjunction of every part its pass condition needs, each part detected from the product, so that the rung stays `not_reachable` until the last part exists, and a part that joins a rung later is a sub-check with a detection of its own) or `not_run` for each rung as JSON, and fails when any rung named in `--expect-green` is not `pass`; the service-tree probe for K1 on Windows, which starts the real agent service under the stand-in's signed-in state and asserts that its hosted tool server is admitted as a service-tree session and that a tool server started outside the tree is refused, so that K1 is probed at every Step from this one on and not first at `S60`; the external-agent probe driver for the Claude Code command line in print mode and its transcript assertions, which read tool calls and tool results only; the harness takes the system as a parameter and runs the same catalogue on Windows, Linux and macOS; the probe reads no vault file and names no Step; `dev/mcp_eval/door_ladder/, dev/mcp_eval/tests/`.

### Phase `P02` - first connection

Runtime, keys and door. Done when an MCP client outside Cadrumo connects to the door with a key made by the real add act and reads and writes that key's profile.

- [x] `P02.S05` - Admit the desktop application on a sessionless attach, verified by the existing desktop-window evidence, and hold its process identity; `src/cadrumo_runtime/host/desktop_holder_identity.py, src/cadrumo_runtime/host/profile_connection_admission.py`.
- [ ] `P02.S06` - Accept the door's registration on that attach, admit its further connections by one-time ticket, and revoke the door class and its sessions when the attach closes; include the development form for a package without installed descriptors on a marked development root; `src/cadrumo_runtime/host/ (new door-admission module), src/cadrumo_runtime/application/development_root.py`.
- [ ] `P02.S07` - Add the switch record (on, bind, port), default off, changed only by the signed-in person on the desktop; `src/cadrumo_runtime/application/ (new module)`.
- [x] `P02.S12` - Build the key store: key form, verifier, an encrypted copy the signed-in person can read again, and lookup by key id with nobody signed in, on the Credential Manager, the Secret Service and the login keychain; `src/cadrumo/adapters/persistence/storage/custody/ (key-store modules), src/cadrumo/application/user_profile/api_key_store_port.py`.
- [ ] `P02.S15` - Register add, list, display and remove as operations of the signed-in person, return the key only on a one-shot secret reply to the desktop, and regenerate the contract manifest; `src/cadrumo/application/user_profile/ (new key-administration module), src/cadrumo/entrypoints/operation_composition.py, src/cadrumo_client/transport/frame_io.py, src/cadrumo_runtime/host/ (reply path)`.
- [ ] `P02.S09` - Verify a presented key on a door connection on every request, in constant time, admit the key session for its profile, and retire it on switch off, door loss and key removal; `src/cadrumo_runtime/host/profile_host.py, src/cadrumo_runtime/host/profile_connection_sessions.py, src/cadrumo_runtime/application/session_authority_admission.py`.
- [ ] `P02.S20` - Add the HTTP mode of `cadrumo-mcp`: start from the desktop's pipe, register with the runtime, listen on the configured bind and port while the switch is on, and exit when the pipe closes; `src/cadrumo_mcp/mcp/main.py, src/cadrumo_mcp/mcp/http_door.py, src/cadrumo_mcp/mcp/runtime_admission.py`.
- [ ] `P02.S28` - Serve MCP over HTTP with a bearer key on every request: route each request to its key's runtime session, pass the secret for verification and never keep it, and answer 401 without a valid key; `src/cadrumo_mcp/mcp/http_door.py, src/cadrumo_mcp/mcp/runtime_adapter.py`.

### Phase `P03` - the running desktop application

The same connection from the real application: the desktop starts the door, and a person switches it on, adds a key and copies a configuration. Done when `S98` passes.

- [ ] `P03.S33` - Attach from the desktop host, start the door as a contained child with the registration secret on its standard input, register it, and stop it when the application exits; `native/desktop/src-tauri/src/ (new external_agents module), native/desktop/src-tauri/src/agent/runner.rs, native/desktop/src-tauri/src/app.rs`.
- [ ] `P03.S39` - Add the door's packaged entry and service descriptor to the layout of every platform; `dev/packaging/native/service_descriptors.py, native/package-layout.json, native/platforms/`.
- [ ] `P03.S35` - Add token-checked desktop commands for the key acts and for switch, bind and port, decoded from generated contract types, holding a key only in a zeroized buffer; `native/desktop/src-tauri/src/shell/agent_access/mod.rs, native/desktop/src-tauri/src/shell/agent_access/wire.rs`.
- [ ] `P03.S18` - Render ready-made Claude Code, Codex and Cursor configurations in the backend from the key and an address, delivered only on the secret reply; `src/cadrumo/application/user_profile/ (new module)`.
- [ ] `P03.S44` - Build the external-applications settings section: switch, bind, port, door state, and add, list, display, copy and remove of keys and configurations, with its wording as locale keys in es, ca, en and hu through `dev.locales`; `native/desktop/frontend/src/components/settings/AgentAccess.tsx, native/desktop/frontend/src/shell/agentAccess.ts, src/cadrumo/locales/ (through dev.locales)`.
- [ ] `P03.S98` - Demonstrate the goal: with the desktop application running and the switch on, Claude Code started outside Cadrumo connects with the copied configuration, lists the tools, reads profile data and makes one change on a synthetic profile; `dev/mcp_eval/door_ladder/ (run only)`.

## Parallelization

Three chains run side by side in `P02` and meet at `S28`:

- Runtime: `S05`, `S06`, `S07`, then `S09` once `S12` exists. Owns `src/cadrumo_runtime/`.
- Keys: `S12`, `S15`, then `S18`. Owns `src/cadrumo/application/user_profile/` and the custody directory.
- Door: `S20` once `S06` exists, then `S28` once `S09` and `S15` exist. Owns `src/cadrumo_mcp/`.

Desktop, which owns `native/` and `dev/packaging/native/`: `S39` at once; `S33` once `S06` and `S20` exist; `S35` once `S15` and `S07` exist; `S44` once `S35` and `S18` exist; then `S98`.

The contract manifest and the locale catalogues have one writer at a time.

## Verification

A Step closes on its commit, on lint, format and type checks of the files it touched, and on focused tests in the owning `tests/` directory for the behaviour it adds. Nothing more.

The door ladder of `S86` is run when `P02` closes and when `P03` closes. It gates no single Step.

The plan is complete when `S98` passes on Windows with the real desktop application. Linux and macOS are run when hosts are supplied and are reported as not run until then.
