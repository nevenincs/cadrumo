---
tags:
  - '#adr'
  - '#runtime-manager-architecture'
date: '2026-10-04'
modified: '2026-12-08'
body_schema: 'body-v2'
body_hash: 'sha256:3e51a35a2a6454efe2b570f2f57df38a39dd5b3a7a56750c7b0fc7548b871369'
related:
  - "[[2026-10-04-runtime-manager-architecture-requirements-research]]"
  - "[[2026-10-03-runtime-manager-architecture-research]]"
  - "[[2026-10-03-runtime-without-service-manager-adr]]"
  - "[[2026-09-26-mcp-purpose-authentication-adr]]"
  - "[[2026-09-26-mcp-purpose-authentication-profile-access-adr]]"
  - "[[2026-10-03-application-packaging-adr]]"
  - "[[2026-10-04-application-distribution-adr]]"
  - "[[2026-10-04-desktop-shell-adr]]"
  - '[[2026-10-04-runtime-manager-architecture-supervisor-contract-adr]]'
  - '[[2026-10-03-application-packaging-interpreter-foundation-adr]]'
  - '[[2026-08-03-canonical-storage-management-adr]]'
  - '[[2026-10-03-runtime-without-service-manager-scope-removal-audit]]'
  - '[[2026-10-04-canonical-environment-adr]]'
  - '[[2026-10-04-application-sign-in-adr]]'
  - '[[2026-10-08-canonical-environment-darwin-transport-adr]]'
  - '[[2026-10-08-runtime-manager-architecture-linux-placement-adr]]'
  - '[[2026-12-01-runtime-manager-architecture-linux-session-binding-adr]]'
---

# `runtime-manager-architecture` adr: `Per-user runtime manager` | (**status:** `accepted`)

## Problem Statement

The CLI, the TUI and the MCP servers do nothing without a running runtime, and nothing in the product starts one, so an MCP host has nothing to connect to. `2026-10-03-runtime-without-service-manager-adr` removed an unprincipled ad hoc launcher and deferred launch and management policy to application provisioning.

On 2026-10-04 the operator ruled:
- Runtime management is a definite target.
- The manager owns the runtime's lifecycle. That includes crashes, degradation, and stale or mismatched versions.
- There is no legitimate reason to stop the runtime unless it is defective, and in that case the manager controls it.
- Start at sign-in is on by default. An all-users install applies it to all users; a this-user install applies it to that user only.
- The runtime starts together with the manager.
- Versions install side by side, and the manager owns the cutover.

This record decides the installed topology. The runtime-side contract is `2026-10-04-runtime-manager-architecture-supervisor-contract-adr`.

## Considerations

- The evidence is in `2026-10-04-runtime-manager-architecture-requirements-research`. Sessions, services and tasks are covered in `2026-10-03-runtime-manager-architecture-research`.
- `2026-09-26-mcp-purpose-authentication-adr` binds the runtime to:
  - the user's interactive desktop logon
  - no elevation and no stored password
  - one owner per OS user and storage root
  - separate admission, autostart and authorization
- Today an installed build's storage root falls back to the working directory. `2026-10-04-canonical-environment-adr` (proposed) removes that fallback and gives each channel its own default root.
- Windows job membership is inherited.
- Windows and Linux allow about 5 s at session end, and logind has no logout inhibitor.
- Several sessions of one user share one endpoint, and admission binds every peer to the runtime's own desktop.
- The installer formats as built today do not keep an in-use version on disk across an upgrade:
  - a CPack MSI major upgrade removes the old product first
  - a single DEB/RPM package removes files the new version no longer ships
  - a sealed macOS bundle cannot hold extra versions
- CPack builds one scope per MSI.
- macOS signing is unavailable, and stock GNOME has no tray host.
- `native/platform` owns roots and child environments. It builds only on Windows (`2026-10-03-application-packaging-interpreter-foundation-adr`).

## Considered options

- **A separate per-user manager image, started at sign-in, coupled to the runtime and decoupled from every UI:** chosen. Prior art under the same constraints has this shape.
- **`cadrumo.exe` started as a windowless `--background` instance:** rejected for three reasons:
  - Termination targeting, startup approval and macOS login items identify the process by its image.
  - The process would carry the webview dependency and crash surface for its whole life.
  - macOS needs a separate helper bundle anyway.
  - `cadrumo.exe` with arguments is a headless CLI pass-through, a client that never manages the runtime.
- **The desktop window owns the runtime:** rejected. Closing the window ends service for MCP hosts, and the operator rejects lifecycle coupling.
- **Clients spawn the runtime on demand:** rejected. The runtime would join the client's job and die with it.
- **The runtime starts at sign-in with no manager:** rejected. Nothing would recover crashes, hangs or version changes.
- **Upgrade by stopping and replacing in place:** rejected by the operator.
- **SCM service or SYSTEM broker:** rejected on the 10-03 evidence and by the operator.

## Constraints

**Identity and privilege.**
- The manager is a separate image, `cadrumo-manager`: no webview, GUI subsystem on Windows, `supportedOS` manifest.
- It runs as the signed-in user in that user's interactive session.
- It refuses a full UAC-elevated token, session 0 and non-interactive logons.
- It does not run inside a job it does not own. It tries one escape and otherwise refuses visibly.
- It launches the runtime with an allow-list environment that has no `CADRUMO_*` overrides, except the fixed-clock launch slot that only a manager core compiled with the `native-automation` feature fills (`2026-11-13-desktop-test-host-clock-adr`). It manages only the canonical default root. A root or authority selected by an environment override stays developer-owned and unmanaged.

**Lifecycle ownership.**
- The runtime starts when the manager starts.
- The manager is the only product component that stops the runtime. It does so to:
  - restart after a crash, hang or defect, including a user-chosen Restart remedy
  - quit, which stops both
  - end the session
  - cut over to a new version
- Clients never start, stop or supervise the runtime. Any stop the manager did not initiate is restarted with backoff, unless the session is ending.
- Stop is not an access control; the profile lock is.
- There is no standalone "Stop runtime" in the tray.

**Sessions.**
- There is one runtime per OS user and storage root, and one manager per logon session.
- The session lock and the manager IPC name do not depend on image or scope.
- Only the launching manager, or its successor at cutover, signals the runtime. Adoption and signalling are limited to a runtime in the manager's own session; managers in other sessions only observe through a process handle.
- When the runtime exits, a manager in an active, not disconnected, session may start it. It must first take the per-user start claim. A held claim means "starting elsewhere": no other manager starts a runtime while it is held.
- Quit suppresses automatic starts until the same user signs in again or starts the runtime manually.
- The start claim is a kernel-released lock under the storage root's `.runtime/`, using the custody local lock, so a crashed holder never blocks future starts. The Quit marker is an owner-only record beside it, written with the hardened custody record primitives.
- The Rust manager's implementation of that lock, the record I/O and the record grammar is generated from, or conformance-tested against, the Python owners through the contract generator. It keeps the cross-version stability promise that the stop signals carry.
- Only the managed default root is supervised. Developer and test roots stay developer-owned.

**Authority.**
- The manager holds no profile, session, grant, credential, custody or tax-data authority, and opens no profile connection.
- Approval prompts belong to the TUI. Application sign-in follows `2026-10-04-application-sign-in-adr`; the manager hosts neither.

**Placement and adoption.**
- The runtime is never a descendant of a frontend, and never in a job the manager does not own. A manager crash does not kill it.
- The manager adopts a running runtime only when all of these hold:
  - the server image is a runtime inside a complete installed version
  - it is not elevated
  - its boot record matches the server's pid and creation time and reports native admission
  - its version does not carry this user's failed-version marker
- A foreign runtime is shown to the user and never stopped.

**Login start.**
- The installed package registers login start in its installation scope and removes it on uninstall.
- It is on by default. Each user can turn it off for their own account from the tray. The opt-out lives under the user data root `U`, and the installer never writes user data.
- A machine has at most one scope registered for a given account:
  - the installer refuses a second scope where the other is present
  - if both are nevertheless found, the this-user installation takes precedence: the all-users manager checks for it before taking the session lock and stands down for that account
- Excluded: SCM services, system daemons, units that need an enable step the product cannot perform, and pre-login execution.

**Versions.**
- The product never removes or replaces files of a version that a process is using. Removal by an external package manager is detected and handled as a crash followed by cutover.
- A version is complete only once its package manifest verifies, and, when signing exists, its signature too. Versions are ordered by manifest version. Version selection never picks an older version than the newest complete one. Restoring the version that was running after a failed cutover is exempt.
- At most one desktop GUI instance runs per user at a time, across versions, through a single-instance lock owned by the desktop shell.
  - The lock is per user and keyed by the identity family (`md.neve.cadrumo` plus channel), never by install path or version.
  - A second launch hands its activation to the running instance and exits `0`.
  - The headless CLI pass-through (`cadrumo.exe` with arguments) never takes or contends for the lock.
  - Per-user state shared across versions, such as the WebView2 user-data folder, is therefore never opened by two versions at once.
- The manager cuts the runtime over to the newest complete version, and never adopts a runtime of an unknown version. A version whose cutover failed is recorded per user and not retried until a newer version appears or the user chooses Retry.
- Obsolete versions are removed only once unused:
  - for this-user installs, by the manager, through the package manager (for example uninstalling that version's product), never by deleting directories
  - for all-users installs, by the next elevated install, repair or uninstall. That run skips in-use versions and does not close their processes.
- Uninstall never forces down running sessions. It removes the registrations and the version-independent entry point. Running managers detect the entry point's removal and quit gracefully. In-use version directories are removed by delete-at-reboot or by the next elevated maintenance run.

**Prerequisites.** These must be met before the manager ships.
- **Canonical locations.** Storage, log and other locations come from the single canonical, config-driven location definition that the operator directed on 2026-10-04. The Python product, the Rust host and manager, the runtime and the frontend all consume it programmatically, including its process-environment overrides. That definition is `2026-10-04-canonical-environment-adr`. The manager consumes its `strict` profile: it pins the resolved root and never re-resolves it. The manager invents no location: it consumes canonical root resolution and, on Darwin, the owner-level native transport-base query specified in the 2026-10-08 exception below. The default root must not depend on the working directory, must be the same for every installed version, and must specify creation and permissions. Every surface must resolve the same root from any working directory and any version. The endpoint, the boot record and the cutover all depend on it.
- **Versioned installs.** A versioned-install decision, owned by the distribution workstream, must provide for each format a layout that meets the Versions constraints and a version-independent entry point for login registration and launchers. Examples: an MSI product per version behind a version-independent bootstrap product; per-version DEB/RPM packages behind a metapackage; separately signed version bundles behind a thin macOS launcher. The same decision must provide dual-scope MSI authoring. It must also provide per-OS discovery of the entry point for versioned components such as the desktop, for example a registry value under the package key, a known path or a LaunchServices bundle id. The manager does not ship for a format until a versioned layout for that format is implemented and passes acceptance.

**Naming and authoring.**
- Every manager-facing name derives from `PRODUCT_IDENTITY` (`src/cadrumo/core/product_identity.py`) through the existing identity projection (`dev/packaging/native/identity.py`, `CADRUMO_ID_*`). Channel suffixes apply exactly as they do to the application today. Installer, plist, desktop-entry and manifest templates never hand-write a name.
- Names follow the established package patterns: kebab-case executables beside `cadrumo-runtime`, reverse-DNS component identifiers under `application_id`, and records in `.runtime/` beside `installation.json` and `installation.lock`.
- Each platform artifact follows that platform's documented convention:
  - a freedesktop desktop-file ID
  - a launchd `Label` equal to the plist file name
  - a Windows AppUserModelID on the Start-menu shortcut
- Stable and preview are separate installation families. The canonical location definition gives each channel its own default storage root, so their runtimes, endpoints and `.runtime/` records never contend. If it cannot, an account may install only one channel.
- Every file name says what owns it and what it holds. A record written by the manager carries the `manager-` prefix. A record written by the runtime does not.
- The table under Implementation is normative for names. Paths within it follow the canonical location definition.

**Test boundary.**
- The supervision core is verified against fixture runtimes in isolated synthetic roots, through a test mode that release builds refuse.
- Registration, tray, session end, job escape, cutover and uninstall are verified only in package acceptance on disposable hosts.
- Development and CI machines never receive login registration.

### 2026-10-09 authorized admission amendment

The user explicitly removed desktop/logon launch-context admission. Earlier requirements to reject Session 0, missing desktop witnesses, or elevated launch contexts are superseded within Windows manager/runtime operation. A verified same-account native process and its actual token logon may authenticate without a desktop. A system screen lock has no bearing on access: sign-in, sessions, keys, the door, hosted agents and consoles follow only Cadrumo's own sign-in, expiry and profile state. Passwords, receipts and approved exact-profile MCP grants remain required. Native peer identity, executable verification, storage ownership, credential revocation and process ownership are unchanged. Runtime recovery follows the owning manager lifetime until explicit stop or session-end, rather than requiring an active WTS desktop. Evidence and implementation: `2026-10-09-runtime-process-lifecycle-plan`.

### 2026-10-10 authorized startup ownership and optional-installation amendment

Accepted under the user's explicit instruction that installation is optional, admin installation supplies a machine-start platform manager, user installation supplies login startup, and every running Cadrumo GUI must establish runtime supervision. This supersedes the earlier exclusions of desktop-owned supervision and Windows SCM hosting for this scope. A boot-time Windows service is a lifecycle broker only: it launches and watches per-user managers using genuine user logon tokens; it never owns profile credentials or runs a taxpayer runtime as SYSTEM. User-only installation retains unprivileged login startup. Cadrumo embeds the existing manager supervision core as a fallback when no installed session manager owns supervision, with the same native ownership lock, runtime start claim, process identity verification, heartbeat/recovery and authenticated client readiness. Existing installed managers retain ownership; a running GUI watches their liveness and takes over after ownership is released. Installation registration, dispatch acknowledgement, a PID or a supervisor ready line alone never establishes application readiness. CLI, TUI and MCP remain connect-only. Build and command acceptance exercise the shipped Cadrumo startup path and fail when supervision or real native IPC readiness fails. No development-host boot/login registration is required to test GUI fallback. Real installed boot/login acceptance remains separately reported until exercised on a disposable host. Detailed prior evidence: 2026-10-09-runtime-process-lifecycle-audit.

## Implementation

We will ship `cadrumo-manager`, a per-user background process started at sign-in. It starts the runtime immediately and keeps it alive through crashes, hangs, session changes and version cutovers, and it shows background-process state in the notification area or menu bar. Windows ships first. Items marked *hypothesis* may change within the constraints. Detailed values and wording belong to the plan.

**Build.** A new crate, `native/manager`, built by the CMake bundle and covered by manifest, verification and signing. As a Rust image it enters the package through a desktop-style platform-mapping declaration, not the `entrypoints` map, which is reserved for `[project.scripts]`. Like the desktop's `cadrumo.exe`, it sits at the version's package root `P`, so its root is its own directory. It links with the hosts' `/DEPENDENTLOADFLAG:0x800` policy. It launches `P/bin/cadrumo-runtime.exe`, whose `sys.executable` stays `P/python.exe`.
- Roots and the child environment come from the canonical location definition, consumed through `native/platform`.
- The installed Python only derives the storage identity and probes the version.
- The desktop's Settings projection moves to `native/application` after desktop-shell S04–S07 land, or at a cut coordinated with the desktop-shell owner. The fixed Python query and S02's storage-root pin move unchanged.

**Supervision.**
- Start the runtime with `--supervised`.
- Await `ready` while the process is alive, up to a ceiling that tolerates first-run scanning.
- On a stale heartbeat: send `stop`, wait for the drain and the watchdog, then terminate. Effects stay `UNKNOWN` for reconciliation.
- Unexpected exits, hangs and outside stops restart with exponential backoff.
- After a witness-loss exit, restart while the manager's own session is active.
- On `VERSION_MISMATCH`, re-probe and relaunch once. Root and elevation refusals stand down with a reason.
- A crash-loop ceiling leads to a failed state with Retry and Open logs.
- Timers are monotonic. The manager holds a process handle for every supervised runtime (a pidfd on Linux, a kqueue watch on macOS).
- Once session end is observed, automatic restarts are suppressed. Session end is detected from the end-session query, `PrepareForShutdown`, will-power-off, or the manager's own SIGTERM.

**Stop delivery.** Constraint: never use `SetConsoleCtrlHandler(NULL, TRUE)` or `CREATE_NEW_PROCESS_GROUP`.
- *Hypothesis* for Windows: keep a handler that returns TRUE installed permanently. Under a lock, attach to the runtime's console, generate Ctrl+C, wait within a bound for delivery, then detach. Start no process while attached.
- POSIX uses SIGTERM through the held handle.

**Session end** (*hypothesis* for the mechanics):
- *Windows:* the manager's own top-level window procedure handles `WM_QUERYENDSESSION`. It sends `session-end` and blocks for up to about 4 s waiting for the runtime to exit.
  - A later `WM_ENDSESSION` with `wParam=FALSE` restarts the runtime.
  - A Restart Manager `ENDSESSION_CLOSEAPP` from an unrelated installer stops both processes. The manager returns at the next sign-in or desktop dispatch. A `RegisterApplicationRestart` relaunch from an elevated installer context is refused by the manager's elevation check.
- *Linux:* sign-out stops the autostart unit. The manager sends `session-end` on SIGTERM.
- *macOS:* the runtime stops only on power-off or logout. Fast user switching is treated like a lock.

**Platform placement** (*hypothesis* for the mechanisms):
- *Windows:*
  - All-users: a quoted `HKLM\...\Run` value. This-user: `HKCU\...\Run`. Both point at the version-independent entry point.
  - The desktop app starts a missing manager through Explorer shell dispatch.
  - Job escape uses breakaway where allowed, otherwise shell dispatch.
- *Linux:*
  - `/etc/xdg/autostart` or `~/.config/autostart`, matching the scope.
  - The runtime is placed in its own cgroup with `systemd-run --user --scope --quiet` and an explicit stop timeout. A probed fallback to `--pipe` is used where the scope move is refused.
  - The tray waits for a StatusNotifier host.
  - Headed Cl@ve in Linux workers is deferred to its owner.
  - Linux waits for the POSIX `native/platform`.
- *macOS:*
  - `SMAppService.agent` with a bundled plist in `Contents/Library/LaunchAgents`, Aqua session type, relaunch only on unsuccessful exit, process group abandoned.
  - The registered agent is the manager itself, or a launcher that execs the versioned manager, so launchd keeps tracking it.
  - No login start until signing exists. The desktop app opens the manager through LaunchServices.

**Version cutover** (*hypothesis*). The old manager, which still holds the channel, orchestrates:
1. It takes the per-user start claim and holds it until step 4 or step 5 completes. The claim is never transferred.
2. It notifies users with connected attended frontends. It then sends `stop-if-idle`, which fences admissions and stops the runtime only if no operation is in flight. Otherwise admissions reopen and the manager waits.
3. It releases its session lock. It then launches the successor manager as its direct child, keeping a process handle, and passes it a one-time cutover designation. The designation exempts only that successor from the held claim, and only for this cutover. The successor reports its runtime's pid over the manager IPC as soon as it launches it.
4. When the successor reports over the manager IPC that its new-version runtime is ready, the old manager releases the claim and exits.
5. If no report arrives within a bound, the old manager terminates the successor and any runtime it started, retakes the session lock, records the failed version, and restarts the version that was running.

An adopted runtime has no heartbeat, so it cuts over only at the user's Restart or at its next restart.

`retry` from a client only asks the manager to re-evaluate. It never bypasses the idle gate. When the deferral runs out, the result is a user notification, not a forced stop.

**Manager IPC.**
- An endpoint qualified by session and owner, with a closed request set: `reveal`, `retry`, and successor readiness from the designated child manager.
- Both sides verify each other's owner and image.
- Clients name the manager in their `UNAVAILABLE` remedy. The MCP adapter does not send requests automatically.
- The desktop app uses `reveal`.

**Tray.** Shows the runtime and the manager.
- Actions: Restart, Open Cadrumo, Open logs, Start at sign-in, Quit.
- Restart and Quit warn when operations are in flight.
- Strings come from the canonical locale catalogues.

**Storage and logs.**
- The opt-out, the manager's own redacted log and the `.runtime/` records live at locations registered in the storage taxonomy (`2026-08-03-canonical-storage-management-adr`).
- The manager stores runtime reason codes, never raw runtime diagnostics.

**Names.** Stable-channel values are shown. Component identifiers are `{channel application_id}.manager`, for example `md.neve.cadrumo.preview.manager`. The user-facing suffix " Background Services" has a single owner in the identity projection, beside " Preview".

| Item | Name | Pattern followed |
| --- | --- | --- |
| Crate / Cargo package | `native/manager` / `cadrumo-manager` | `native/application` → `cadrumo-application` |
| Executable | `P/cadrumo-manager` (`.exe` on Windows), a root-level native image | root-level `cadrumo.exe`; kebab-case like `cadrumo-runtime` |
| Component identifier | `md.neve.cadrumo.manager` (`{application_id}.manager`) | reverse-DNS under `application_id` |
| User-facing name | "CADRUMO Background Services" (`{display_name} Background Services`) | `display_name` |
| Windows version resource | `FileDescription` = user-facing name, `ProductName` = `display_name` | shown in Task Manager's Startup apps |
| Windows Start-menu shortcut | user-facing name, AUMID = component identifier, in the existing `display_name` folder | existing CADRUMO shortcut and AUMID |
| Windows login entry | `Run` value `md.neve.cadrumo.manager`, quoted path to the version-independent entry point | value named by component identifier |
| Windows entry-point discovery | *hypothesis*: `EntryPoint` value under the existing `Software\md.neve.cadrumo` key, final choice delegated to the versioned-install decision | existing `InstallLocation` value |
| Linux autostart entry | `md.neve.cadrumo.manager.desktop` | existing `md.neve.cadrumo.desktop` |
| macOS LaunchAgent | `Contents/Library/LaunchAgents/md.neve.cadrumo.manager.plist`, `Label` = component identifier | launchd label naming |
| Manager log | `cadrumo-manager.log` beside `cadrumo.log` | `cadrumo.log` |
| Manager preference | `manager-preferences.json` in the canonical configuration location | canonical locations |
| Boot record (runtime) | `.runtime/boot.json` | `.runtime/installation.json` |
| Start claim / Quit / failed versions (manager) | `.runtime/manager-start.lock`, `.runtime/manager-quit.json`, `.runtime/manager-failed-versions.json` | `.runtime/installation.lock` |
| Manager IPC endpoint | `\\.\pipe\cadrumo-manager-{owner and session identity}` (owner-only DACL, first-instance), or a `.sock` in the owner-only runtime socket directory on POSIX; installed Darwin's default socket namespace uses the declared external transport anchor and compact name below | runtime endpoint `cadrumo-runtime-{storage_identity}` |

The user-facing name, and whether it is localized, is a *hypothesis* for the operator to confirm. Tray strings come from the locale catalogues.

**Naming hygiene for the plan.** A routine plan step renames `src/cadrumo_client/transport/manager_commands.py`, which only issues worker-containment commands, to `containment_commands.py`. The same step renames `NativeManagerCommand`, `ManagerCommandResult` and `run_manager_command_sync`, and updates `linux_worker_process.py`, `macos_worker_process.py` and their tests atomically. This keeps "manager" unambiguous.

**Acceptance obligations for the plan:**
- fixture supervision: crash, hang, outside stop, witness loss, foreign, stale and forged boot records
- job escape and elevation refusal
- multi-session start claim, handoff and Quit
- session-end settle, cancelled shutdown and teardown restart suppression
- cutover with running processes in several sessions, including rollback, other-session managers held off by the claim, the designated successor's exemption, an old-manager crash between hand-off and readiness (on macOS, whether a child successor survives the agent's exit under launchd)
- coexistence of both scopes
- uninstall residue in both scopes
- no login registration from development builds

Open platform questions are kept in the research record.

## Rationale

The design carries out the operator's rulings: one lifecycle owner, a runtime coupled to it, a sign-in scope that follows the install scope, and cutover owned by the manager. It also satisfies every binding constraint: user identity in the interactive session, no elevation, no tasks or services, a single owner, and independence from every UI and host job.

Letting the old manager orchestrate the cutover keeps the only supervisor channel in charge until the successor is proven. The versioned-install prerequisite keeps the side-by-side ruling honest against what each installer format can actually do. The supervisor contract supplies readiness, hang detection, a stop that works across versions, and identity, without new transport authority. A separate image is what lets the OS, the installer and adoption recognise the manager.

## Consequences

**Benefits:**
- MCP hosts, the CLI and the TUI find a runtime after sign-in.
- Closing a window, terminal or IDE never affects admitted work.
- Crashes, hangs, outside stops, false witness loss and upgrades recover without the user.
- One visible place shows the background processes.

**Accepted costs:**
- One more signed binary.
- Versioned, dual-scope installers that go beyond the CPack defaults.
- Per-platform acceptance on disposable hosts.
- An all-users install keeps a manager and runtime resident for every account that has not opted out.
- Cross-session hosting puts Cl@ve prompts on the owning session's desktop. Logging off the owning session interrupts the other session's admitted work until handoff.
- macOS ships without login start until signing exists, and Linux waits for the POSIX platform crate.
- An adopted runtime lacks hang detection until it next restarts.

**Amendments required once accepted.** Each is proposed together with this record and applied only on approval. The `2026-09-26-mcp-purpose-authentication-adr` amendment text is owned by the supervisor-contract record.
- `2026-10-03-runtime-without-service-manager-adr`, amended. Its removal, development-override and test-lifetime sections stand. Three whole sentences are replaced:
  - "Application bundling, building and provisioning will decide the runtime launch and management policy later."
  - "This decision adds no automatic spawn or replacement manager."
  - "Missing desktop access or an unavailable runtime must be reported, never worked around through OS registration."

  The first two are replaced by: "Management controls on the runtime transport stay excluded. The runtime hosts only the private supervisor contract in `2026-10-04-runtime-manager-architecture-supervisor-contract-adr`. Product lifecycle management, including login registration, belongs to the per-user manager in `2026-10-04-runtime-manager-architecture-adr`."

  The third is replaced by: "Missing desktop access is reported, never bridged through services. An unavailable runtime is the per-user manager's to recover."
- `2026-10-04-application-distribution-adr`. Two sentences are replaced:
  - "Use per-machine native package ownership for MSI/DEB/RPM, Applications-folder bundle installation on macOS, and explicit prefix installation for development/archives." becomes "Offer all-users and this-user installation scopes for MSI/DEB/RPM, Applications-folder bundle installation on macOS, and explicit prefix installation for development/archives. Install versions side by side under a version-independent entry point per `2026-10-04-runtime-manager-architecture-adr`."
  - "No service, runtime autostart or storage migration is introduced" becomes "No service or storage migration is introduced. Login start for the runtime manager is registered in the installation scope." Its acceptance evidence includes the manager on disposable hosts.
- `2026-10-03-application-packaging-adr` (proposed). Provisioning step 5 is answered: a dual-scope, versioned install with a per-session supervisor process, and runtime ownership independent of any window. The on-demand-supervisor hypothesis is retired, and the runtime-control UI moves to the manager.
- `2026-10-03-application-packaging-interpreter-foundation-adr`: an extension note authorizing the manager on the platform crate.
- `2026-10-04-desktop-shell-adr` (proposed), S12: the desktop may start a missing manager by shell dispatch and request `reveal`, and never starts the runtime. Approval prompts belong to the TUI. The desktop shell also owns the cross-version GUI single instance defined under Versions. A newer desktop version launched while an older one is open hands its activation to the open window; the user finishes the switch by closing the old window.
- `2026-10-03-application-core-packaging-plan`: its autostart and supervision exclusion is reconciled through the plan verbs.
- Storage taxonomy: register the opt-out, a `LOG_FILE`-style member for `cadrumo-manager.log`, and the `.runtime/` records `boot.json` and `manager-*` together. The existing `runtime` socket member stays distinct.
- Rule 04 "Runtime lifecycle policy" (owned by the operator). Proposed text: "SCM services and system daemons remain prohibited. The installed per-user runtime manager is the sole product supervisor. The desktop may start it by shell dispatch. Other clients never start, stop or supervise the runtime. Development and CI never register login start, and package acceptance runs on disposable hosts."

**Follow-on decisions** (named, not made):
- Restore per-session peer admission, or state in `2026-09-26-mcp-purpose-authentication-profile-access-adr` that attended-session lifetime follows the runtime's desktop when one user has several sessions.
- How MCP-originated approval requests are surfaced when no TUI is open.
- The versioned-install decision required above.

**Reconsider if:**
- a per-user root independent of the working directory cannot be provided
- enterprise deployments need the all-users install to take precedence over a this-user install
- no installer format can meet the Versions constraints
- `HKLM Run` fails under enterprise policy
- `SMAppService` proves unworkable for unsigned or ad-hoc builds
- unattended agent work needs a runtime before any sign-in

Acceptance would establish decision authority only. None of this is implemented.

### 2026-10-09 authorized desktop provisioning exception

Under the operator's explicit request, the desktop may ensure the manager's scoped native installation before shell dispatch through the shared installer bootstrap and verified companion kit of 2026-10-09-desktop-service-installation-adr. Missing-installation recovery defaults to user scope; machine scope uses native installer elevation. This refines desktop dispatch and login registration: the desktop may provision the manager while the separate interactive manager remains the sole runtime supervisor. Overrides, opt-out, session admission and the prohibition of SCM services/tasks remain unchanged.

## 2026-10-08 accepted Darwin transport location and naming exception

2026-10-08-canonical-environment-darwin-transport-adr refines Canonical locations and the POSIX Manager IPC naming row. For default socket endpoints in installed Darwin mode, the runtime, worker and manager use the canonical owner's public per-user cache anchor and identity-projected product-family directory. The manager filename is `manager-` plus unpadded base64url of the first 16 SHA-256 digest bytes plus `.sock`. The canonical declaration defines the compact JSON domain/version, channel-qualified manager identifier, decimal UID and native-session input grammar and shared vectors. The name remains independent of image, version and install scope; full kernel peer owner/session/image admission remains mandatory.

Stable and preview share only the transient family directory, with distinct endpoint identities. Each process resolves the native transport base once through the canonical owner and retains validated namespace identity; the inherited storage-root pin and strict child environment are unchanged, and no new environment pin is added. Persistent `.runtime/` start claims, Quit/failed-version markers, boot/installation records, logs and preferences stay at their declared locations. Development roots remain root-relative and explicit synthetic/operator socket namespaces retain isolation. Custom installed data roots keep root-derived endpoint identities. Ordinary reclaim/uninstall never removes the shared directory or namespace-lock inodes, and socket cleanup remains incarnation-checked. Per-session ownership must coordinate with the IPC namespace lock; this amendment does not claim that separate integration complete.

Accepted 2026-10-08 under the user's advance authorization to fix defects and code/build all installer/manager work except signing. Identity, supervision, signing, login registration and disposable-host lifecycle acceptance gates are unchanged. This decision establishes the transport remedy, not a completed macOS manager port.

## 2026-10-17 amendment: the manager is a role of the one Cadrumo binary

Accepted 2026-10-17 under `2026-10-17-single-binary-process-tree-adr`, which the operator approved. The manager is no longer a separate `cadrumo-manager` image: it runs as the `cadrumo` binary in its manager role, and the runtime it supervises runs as the same binary in its runtime role. Wherever this record identifies the manager or runtime by image (startup items, quiescence, termination targeting, adoption and diagnostics), identification is by the digest-verified image plus the role argument and exact invocation. Supervision, the session lock, IPC endpoints, login startup, logs and the cutover protocol are unchanged. The machine lifecycle broker service is the same binary in its broker role, so an installed runtime runs in a Cadrumo tree of broker, manager and runtime. The runtime host is only ever started by a manager role or by the supervision core embedded in a running desktop; it never runs outside a Cadrumo tree.

## The manager supervises the local AI server

Under `2026-10-24-rust-component-provisioning-adr` (constraint 12), the manager also supervises the local AI server that the Rust component engine installs: it keeps the server dormant while the local AI is set up and starts it only when the agent service demands it through an admitted manager IPC verb, restarts it after a crash while it is demanded, stops it after 5 minutes holding no model, stops it on exit, at session end and before the engine replaces or removes the program, and contains it so nothing outlives the manager. The server binds one fixed Cadrumo loopback address from the canonical environment definition. The manager still holds no profile or credential authority; the local AI server is installation-wide, public software outside custody.

(Amended 2026-11-11 under `2026-11-07-local-inference-engine-adr`, amendment 2026-11-11, accepted by the coordinator under delegated design authority; before that this read: "it starts it while the local AI is set up, restarts it after a crash, stops it on exit".)

## Amendment 2026-10-31 - the manager manages the environment-selected root

Basis: the user's ruling of 2026-10-30 that Cadrumo has no development-versus-installed (dev/prod) mode and that the storage location is selected only by the environment: an absolute `CADRUMO_STORAGE_ROOT`, otherwise the per-user default for the channel. The user pre-approved ADR changes for the macOS platform bring-up, recorded in the Description of `2026-10-30-macos-platform-plan`. Implemented in commits 212247032d (Python `StorageMode` removal), 0a27935448 (native storage resolves from the environment alone) and 947fa42364 (runtime containment on macOS and Linux).

What changed:

- The manager manages the storage root its environment selects: an absolute `CADRUMO_STORAGE_ROOT` when set, otherwise the per-user default for its channel. `ManagedLocations` (`native/manager/src/supervision/environment.rs`) accepts that root and records whether it is the installed default. It still requires an installed package, proven by its package manifest, and still refuses an authority override. The runtime still starts under the `strict` profile, which pins the resolved root and passes no other override.
- No image is classified as Development or Installed. A Debug manager starts against an environment-selected root in the same way as a release manager. The native `Package` type only locates package files and proves an installed package; it never picks a root.
- On macOS and Linux the supervised runtime starts in a process group of its own, apart from terminal job control, held by a guardian that kills the group when the supervising process ends however it ends. The supervisor releases the group once it has observed the runtime's exit, so a clean drain is unchanged. Windows keeps its job-based containment.

Superseded sentences:

- Identity and privilege: "It manages only the canonical default root. A root or authority selected by an environment override stays developer-owned and unmanaged." now reads: "It manages the root its environment selects, through an installed package. An authority override is refused."
- Sessions: "Only the managed default root is supervised. Developer and test roots stay developer-owned." now reads: "The supervised root is the environment-selected root. One runtime per OS user and storage root still holds."
- Placement and adoption, on macOS and Linux only: "A manager crash does not kill it." now reads: "A supervisor that ends without a drain takes the runtime's process group with it; the next supervisor starts a new runtime." The runtime is still never a descendant of a frontend's job and never in a job the manager does not own.
- 2026-10-08 Darwin section: "For default socket endpoints in installed Darwin mode" now reads "For socket endpoints on Darwin". "Development roots remain root-relative and explicit synthetic/operator socket namespaces retain isolation. Custom installed data roots keep root-derived endpoint identities." now reads: "Every root uses the shared transient directory and keeps its root-derived endpoint identity. A caller that injects an explicit namespace, such as a fixture, keeps that isolation. No environment variable selects a socket directory."

Still open, plan Step `S12` of `2026-10-30-macos-platform-plan`:

- The session lock and the manager IPC identifier are not yet scoped by storage root. A standalone manager and a desktop host on the same override root do not yet recognise each other, and two managers on different roots in one session contend for one lock.
- Windows entry dispatch still refuses an override root (`native/manager/src/installation.rs`), because the strict successor environment clears the root variable. Until `S12` lands, an installed Windows manager reached through entry dispatch manages only the installed default root.

## Amendment 2026-10-31 - session lock and IPC name scoped by storage root

Basis: the user pre-approved ADR changes for the macOS platform bring-up, recorded in the Description of `2026-10-30-macos-platform-plan`; this is its Step `S12`, which closes both items left open by the previous amendment. Implemented in commit a91d83dd6a.

What changed:

- The manager component identifier that names the session lock and the manager IPC endpoint is scoped to the managed storage root: `<application-id>.manager.root.<storage identity>`, where the storage identity is the 64-digit hex digest of the root's physical identity that already names the root's runtime and that the runtime reports in its handshake. The grammar and shared vectors are declared once in `src/cadrumo/core/connection_transport.py` and projected into the native contract. `native/manager/src/session/instance.rs` (`manager_id`) derives the identifier from the root for every supervisor: the standalone manager on macOS and Windows, the desktop-hosted core on macOS and Windows, and the Windows cutover coordinator. The root is created owner-only when absent so that a first start has an identity to claim under.
- Supervisors of one root in one session therefore share one owner whichever path names the root, so a standalone manager and a desktop host on the same root recognise each other. Supervisors of different roots in one session never contend. On macOS the compact manager socket name keeps its digest grammar over the scoped identifier; the Windows session mutex and pipe take the scoped identifier directly. Stable and preview stay separate through the channel-qualified identifier. The Windows desktop host's earlier default-versus-override branch is removed: the default root is scoped like any other.
- Windows entry dispatch admits an operator-selected root. The successor and the cutover child receive the strict host environment plus the root variable when the environment selected the root (`native/platform/src/storage.rs`, `successor_host_environment`); an installed default is still left for the successor to resolve.

Superseded sentences:

- Sessions: "The session lock and the manager IPC name do not depend on image or scope." now reads: "The session lock and the manager IPC name depend on the managed storage root's identity, and not on image or scope."
- Sessions: "There is one runtime per OS user and storage root, and one manager per logon session." now reads: "There is one runtime per OS user and storage root, and one supervising owner per logon session and storage root."
- Amendment 2026-10-31, "Still open": both items are resolved by this amendment.

Unchanged: the per-root start claim under `.runtime/`, the Quit and failed-version markers, peer admission at exact package images, the strict runtime environment and the refusal of an authority override. A caller-owned `--configured-root` runtime takes no manager session lock; single-owner endpoint convergence still keeps a second runtime off its root (`2026-10-12-runtime-manager-architecture-caller-owned-root-adr`). Windows dispatch, cutover and the Windows hosts were changed without being built or run on Windows in this Step.

## Amendment 2026-10-31 - permanent ad-hoc signing and macOS login start

Basis: the user's ruling of 2026-10-31 that Cadrumo, an open-source project, will never hold an Apple Developer ID or any other real code-signing certificate and will never be notarized, and that this was never planned. The ad-hoc identity `-`, with a seal that `codesign --verify --deep --strict` accepts as a build gate, is the permanent macOS distribution signature. The ruling names any real code-signing certificate, so it covers Windows Authenticode equally: Windows images and installers ship without a publisher signature. The user pre-approved ADR changes for the macOS platform bring-up, recorded in the Description of `2026-10-30-macos-platform-plan`; this is its Step `S19`.

Implemented in commits 42c502037f (manager login start) and 74ac6a6943 (contract and release wording).

What changed:

- Login start on macOS is decided on its own merits under rule 04, which gives user installation unprivileged login startup. The current macOS delivery is one bundle dragged into an Applications folder, with no installer to register anything. The installed manager therefore registers the bundle's own Aqua agent, `SMAppService.agent` with the bundled `Contents/Library/LaunchAgents/<manager_id>.plist` of the plist profile above, for its own user (`native/manager/src/macos/login_start.rs`).
- Registration is admitted only when the bundle lies directly in `/Applications` or `~/Applications`, the manager runs on the default storage root, the bundle holds exactly one agent declaration and the system provides `SMAppService`. The default root is required because launchd starts the agent without the operator's environment, so it can only reach the default root. Development, test and CI images never meet these conditions, and tests reach no native registration.
- Start is on by default. Each manager start reconciles registration with the per-user preference: an unregistered agent is registered while start is on, and the agent is removed once the user turns start off. An agent the user disabled in the system's login items is not registered again. The menu's Start at sign-in row is enabled only where registration is admitted. Turning it on registers before storing the preference, so a refusal changes nothing. Turning it off stores the opt-out first, and that alone stops a sign-in start. A refused registration never stops supervision. Removing the bundle takes its registration with it, which is uninstall for this delivery.

Superseded sentences:

- Versions: "A version is complete only once its package manifest verifies, and, when signing exists, its signature too." now reads: "A version is complete only once its package manifest verifies and, on macOS, its bundle seal verifies." No publisher signature is checked.
- Platform placement, macOS: "No login start until signing exists. The desktop app opens the manager through LaunchServices." now reads: "The installed manager registers the bundled agent for its own user as the 2026-10-31 amendment describes. The desktop app opens the manager through LaunchServices."
- Accepted costs: "One more signed binary." now reads "One more sealed binary." "macOS ships without login start until signing exists, and Linux waits for the POSIX platform crate." now reads "Linux waits for the POSIX platform crate."

Unchanged: installed-scope login defaults, the per-user opt-out under the user data root, that installers never write it, and that development builds never register login start. "`SMAppService` proves unworkable for unsigned or ad-hoc builds" stays under Reconsider if, now as an open acceptance question: registration of an ad-hoc sealed agent has not been observed on a disposable Mac. If it fails there, the fallback is a per-user agent under `~/Library/LaunchAgents`, as `2026-10-08-application-distribution-darwin-versioned-installation-adr` proposes, not a wait for signing. Disposable-host acceptance of registration, the first sign-in start, opt-out and bundle removal is still outstanding.

## Amendment 2026-12-01 - Linux placement, session end and the root-scoped Linux socket

Basis: the operator's answer of 2026-12-01, "Design Linux first", relayed by ISSUES. It accepted `2026-10-08-runtime-manager-architecture-linux-placement-adr`, whose Implementation section names the three sentences below, together with `2026-12-01-runtime-manager-architecture-linux-session-binding-adr`. The session-binding record supplies the native login binding that the placement record found missing on the default GNOME profile: a manager or desktop under `user@UID.service` binds to the uid's single active graphical session. ISSUES directed this application on 2026-12-01 (FS-148, FS-151). Implemented in commits f4e66b4a27 (the session binding, the Linux manager main and the desktop host), 685da55d74 (the root-scoped Linux socket).

Superseded sentences:

- Platform placement, Linux: "The runtime is placed in its own cgroup with `systemd-run --user --scope --quiet` and an explicit stop timeout. A probed fallback to `--pipe` is used where the scope move is refused." now reads: "Linux launches the runtime as a direct child in the manager's independently verified native desktop login session, with a separate process group and held-pidfd stop delivery. A systemd placement is eligible only after native runner evidence proves it preserves the same session identity and lifetime guarantees; entering a scope alone is insufficient. Unsupported autostart profiles refuse visibly."
- Placement and adoption: "The runtime is never a descendant of a frontend, and never in a job the manager does not own." gains: "On Linux an OS-owned native login-session cgroup is permitted; frontend-owned or manager-owned units that terminate the runtime when their owner exits are not. A separate runtime cgroup is not mandatory when preserving native session identity requires inherited-session placement."
- Session end, Linux: "sign-out stops the autostart unit. The manager sends `session-end` on SIGTERM." now reads: "The manager observes its own native session ending and native shutdown, suppresses restarts, and sends session-end within the existing drain bound. Installed-runner evidence must cover logout, cancelled shutdown and manager failure; an autostart unit's SIGTERM behavior alone does not establish those guarantees."
- Amendment 2026-10-31, session lock and IPC name: "On macOS the compact manager socket name keeps its digest grammar over the scoped identifier" now reads: "On macOS and Linux the compact manager socket name keeps its digest grammar over the scoped identifier, the owner uid and the native session; on Linux the session is the logind session id." Before this amendment the Linux socket was named by the product identifier and the session alone, so two roots in one session shared it.

What changed besides these sentences: the manager image runs on Linux, as the installed session owner, with no login start and no tray; the desktop hosts the shared manager core on Linux as it does on macOS; and both bind a process under the user manager by the session-binding record.

Unchanged: native same-owner, same-session admission, held pidfds, image and start-identity checks, the runtime's independence from frontend and manager crashes, and the refusal of root, elevated and unsupported identity states. This amendment chooses no libsystemd minimum for the runtime or the manager. Linux activation still needs a disposable graphical runner proving native login and autostart, crash and logout lifetime, two distinct installed releases, package ownership and upgrade and uninstall acceptance. None of that has run.

## Amendment 2026-12-02: approval prompts belong to the submitting frontend

Basis: Constraint 7 of `2026-12-01-desktop-tui-decoupling-adr`, accepted by the operator on 2026-12-01 on the ruling that the TUI is internal and never triggers from the desktop. Applied by Step `S06` of `2026-12-01-desktop-tui-decoupling-plan`.

- "Approval prompts belong to the TUI" now reads "Approval prompts belong to the frontend that submitted the operation; the desktop answers its own and never hands one to a TUI". The same sentence in the `2026-10-04-desktop-shell-adr` amendment list reads the same way.

Rewritten 2026-12-08 under `2026-12-08-external-agent-mcp-adr` (constraints 46 and 51), accepted on the operator's ruling of 2026-12-08 that a system screen lock has no bearing on access.
