---
tags:
  - '#adr'
  - '#desktop-shell'
date: '2026-10-04'
modified: '2026-12-03'
body_schema: 'body-v2'
body_hash: 'sha256:28bb96a048e6254711131048d6efa00c7655326ecfd359978045a52d454cdc06'
related:
  - "[[2026-10-04-desktop-shell-reference]]"
  - "[[2026-10-03-application-packaging-adr]]"
  - "[[2026-10-04-application-distribution-adr]]"
  - "[[2026-10-03-runtime-without-service-manager-adr]]"
  - '[[2026-10-03-application-packaging-interpreter-foundation-adr]]'
  - '[[2026-09-26-mcp-purpose-authentication-adr]]'
  - '[[2026-10-04-canonical-environment-adr]]'
  - '[[2026-10-04-runtime-manager-architecture-adr]]'
  - '[[2026-10-04-application-sign-in-adr]]'
  - '[[2026-10-15-language-sync-reference]]'
  - '[[2026-10-27-sede-browser-adr]]'
---
# `desktop-shell` adr: `Desktop shell` | (**status:** `accepted`)

## Problem Statement

The user's 2026-10-04 frontend spec replaces the fullscreen terminal in `cadrumo.exe` with a window built around the bundled user documentation. The docs must be readable, browsable and searchable. The window also gives access to the Cadrumo TUI, a system console and a Python shell, each with the Cadrumo environment, and to the aggregated backend logs. The user refined the layout the same day after reviewing a first prototype, and the record below reflects that layout.

This needs a decision now because it fixes several things at once:

- how documentation is packaged and served under a strict webview CSP
- the IPC and cross-origin message protocols between the shell, the documentation and the Rust host
- the keymap shared with the TUI and the shells
- how far the shell may reach into backend state

Evidence is in `2026-10-04-desktop-shell-reference`.

## Considerations

- The window CSP admits only `'self'`, so documentation, search, fonts, icons and scripts must all be local (`2026-10-04-desktop-shell-reference`).
- The documentation set is about 435 MB in about 63,000 files across four languages. Every file can't be compiled into the binary.
- The documentation runs third-party JavaScript (jQuery, Furo, mermaid, Pagefind). Tauri IPC must stay out of its reach.
- The TUI and the shells own F1 to F10, Ctrl+P, Ctrl+Q, Ctrl+C, Ctrl+K, Escape and plain keys. WebView2 accelerators collide with several of these.
- The shell grants no authority and adds no CLI semantics. Runtime launch, supervision, availability and authentication belong to the runtime and to the per-user runtime manager (`2026-10-04-runtime-manager-architecture-adr`). Runtime management is a required dependency of the desktop application, because MCP clients can't connect otherwise. `2026-10-03-runtime-without-service-manager-adr` is interim, so this record ties its constraint to ownership, not to that record.
- Admitted work is owned by the runtime and survives the client disconnecting (`2026-09-26-mcp-purpose-authentication-adr`). Interaction bearers are local to one process. An operation waiting on review or confirmation from a TUI that has exited settles under the runtime's rules, by refusal or expiry, and a restarted TUI can't answer it.
- The storage root is pinned by the host from the canonical definition in `2026-10-04-canonical-environment-adr`. Children inherit it whatever their working directory.
- The user removed earlier unapproved landing content. Anything outside the spec, the user's layout direction and the additions approved on 2026-10-04 needs the user's approval.
- Localized chrome uses the informal singular. It comes from the canonical locale catalogues, with no parallel translation table.

## Considered options

- **React shell with a cross-origin documentation iframe:** chosen. Terminal sessions survive documentation navigation, docs and TUI can share the main area, overlays such as the palette compose normally, and origin separation is the first layer of keeping documentation scripts from IPC.
- **Documentation as the top-level page, with terminals in native child webviews:** rejected as the primary design, and kept as the contingency if the iframe isolation proof fails. It depends on Tauri's unstable multi-webview feature, nothing can overlay the documentation, and keyboard focus between webviews is fragile.
- **Documentation embedded in `frontendDist`:** rejected. It means 63,000 files compiled into the binary, and a Rust rebuild for every documentation edit.
- **Documentation served from the development docs server (port 8788):** rejected. It isn't a packaged artifact, and dev and package would behave differently.
- **A right-side log flyout with two bottom terminal tabs:** the first prototype. The user replaced it with a single bottom panel that also holds the logs, and moved the TUI next to the docs.

## Constraints

- The documentation origin gets no IPC, plugin or capability. The pinned crates can't enforce this on their own:
  - Tauri 2.12.1 treats every registered custom scheme as a local origin.
  - On Windows, wry injects every initialization script into subframes too, ignoring a main-frame-only flag. Tauri's own internals, IPC script and invoke key therefore reach the documentation frame.
  - The channel fetch command is exempt from the ACL and uses sequential ids.

  The refusal therefore belongs to the application:
  - **Token minting.** The host mints a per-launch token from at least 32 CSPRNG bytes and never logs or persists it.
  - **Self-gated script.** The script carrying the token checks at runtime that it is the top frame on the shell origin. It exposes the token once, through a getter that deletes itself. The shell keeps the token in module scope.
  - **Token checks.** Every app command checks the token in constant time and refuses a mismatch with `invalid_arguments`.
  - **Shell rules.** The shell never posts the token to the iframe or puts it in a URL or storage, and the bridge envelope never carries it.
  - **Channel delivery.** A channel interceptor delivers channel data into the top document only. Nothing waits in the fetch queue.
  - **Documentation CSP.** Every documentation response carries `connect-src 'self'`, which blocks the IPC fetch transport.
  - **No plugin JavaScript.** No plugin JavaScript command is granted to the webview. The opener, clipboard and menu are reached only through token-checked app commands, and the opener's click interception is off.
  - **Adversarial proof.** The packaged end-to-end test proves from inside the documentation frame that invoke, the IPC fetch, postMessage IPC, and fetching or consuming channel data are all refused.
  - **Contingency.** If any delivery is shown, the documentation moves to a separate webview (Tauri multi-webview) in its own decision.
- The host requires a minimum WebView2 runtime that supports iframe and worker request interception and the settings it disables. It probes the runtime at startup and refuses with a typed error. WebView2 settings go through the platform crate.
- Origins are computed at runtime: http or https per the platform's scheme setting, the custom-scheme form on Linux, and the dev server URL in development.
- The frontend bundle contains no location, path, origin or environment variable name. Every runtime value comes from `desktop_environment`. The only build-time inputs are the dev-server host and ports from the canonical definition.
- PTY bytes never enter diagnostics, host logs or the log view. The log view shows host events and Python log records only.
- Nothing remote loads in the webview. External https and mailto links open in the system browser through a host command that revalidates the URL. A well-formed `cadrumo://view/{id}` link opens that view in the window (amendment of 2026-10-24) and never reaches the browser. Every other scheme is refused. The shell acts on a bridge `open-external` only while `navigator.userActivation.isActive`, and under a rate limit.
- The shell never captures F1 to F10, Ctrl+P, Ctrl+Q, Ctrl+C, Ctrl+K, Escape or plain keys while a terminal has focus.
- The log view keeps "available", "missing" and "unreadable" sources distinct from an empty list. It only reads the log and never truncates, rotates or deletes it.
- The log reader expects rotation to be late, skipped or racing, because several processes share one `RotatingFileHandler` file and a rename on Windows fails while another process has the file open. It never infers that a process exited from a file event. It also doesn't assume that profile workers log to this file.
- `source` on a log record is an open enumeration. A later runtime-manager source must not break the shell.
- Terminal output is never dropped. Backpressure pauses the PTY reader instead.
- The shell holds no runtime connection and no runtime authority. It never opens the runtime endpoint, and it shows no runtime availability, authentication request, timeout or control, with these exceptions from `2026-10-04-application-sign-in-adr`:
  - the sign-in view's signed-in state, as `cadrumo-runtime config sign-in-status` reports it
  - that view's typed refusals
  - the manager-start path offered when the runtime is unavailable
  - by that record's amendment of 2026-10-06, the profiles of the sign-in view: their labels and which is selected, as `aeat config profile list` reports them, the profile a sign-in names, and the creation of a profile through the canonical CLI
- Following `2026-10-04-runtime-manager-architecture-adr` (desktop-shell plan S12), the desktop may start a missing `cadrumo-manager` by shell dispatch (Explorer on Windows, LaunchServices on macOS), never as its own child. It may ask the manager to `reveal` its own UI over the manager IPC. It never starts, stops or authenticates the runtime.
- The desktop shell owns the cross-version GUI single instance:
  - The lock is per user, keyed by identity family and channel.
  - A second GUI launch hands its activation to the open window and exits 0.
  - A newer version launched while an older window is open hands activation to that window, and the user finishes the switch by closing the old window.
  - The headless CLI passthrough is exempt.
- The shell hosts the application sign-in view of `2026-10-04-application-sign-in-adr`. It submits only through its dedicated host command, which signs the selected profile in through the window's person hold child and another profile through the canonical CLI login; the shell process holds no session, receipt or credential. The runtime's profile worker still launches the Cl@ve browser, and approval prompts still belong to the TUI.
- The shell never caches, forwards or persists session, lease, receipt or credential material between TUI processes. Restarting a session starts a new process that goes through admission again.
- No shell or host copy says that work completes after a terminal closes or the window closes.
- The host adds no storage-root, log-directory or other Settings variable to its child processes beyond the pinned set `2026-10-04-canonical-environment-adr` declares. The host, every terminal kind and the CLI passthrough resolve the same root whatever their working directory, and a regression test in a relocated packaged layout proves it (desktop-shell plan S02).
- Interactive shells (`console`, `python`) never start inside the storage root. A relative write such as `open("notes.csv", "w")` would otherwise land a plaintext file inside the custody tree. Private data enters that tree only through approved encrypted custody.
- Shell settings are frontend preferences only. They never write product Settings or reach the backend.
- This record replaces these items in `2026-10-03-application-packaging-adr`: the separate Tauri `index.html` landing page, `docs/index.html` exposed through asset integration, and the runtime-control UI listed for desktop integration, which moves to the runtime manager. That record's author reconciles the wording.

Amendment approved 2026-10-07 under the user's environment-readiness instruction: the earlier requirement for console and Python REPL to start in the generic user home is replaced by a dedicated console workspace declared in the canonical storage taxonomy beneath the resolved CADRUMO root. This workspace is for operator-authored scripts and scratch files, not encrypted profile custody. All desktop terminal kinds use this workspace and the same pinned storage/environment and bundled command search path. Standalone command invocations retain the caller's cwd for relative arguments. Authentication still uses native peer verification and the existing profile receipt flow; profile identifiers or credentials are not conveyed through new environment variables. Runtime start/supervision remains with the manager. This amendment also supersedes the home-cwd sentence in the terminal implementation specification below; all other shell authority constraints stand.

Amendment (2026-11-15, under `2026-11-15-desktop-shell-console-environment-adr`, accepted by the operator 2026-11-15 16:59): the `console` kind adds the agent service's console environment for the signed-in profile over the pinned environment, and starts in that environment's working directory when one is given; otherwise it keeps this workspace. The `python` and `tui` kinds are unchanged. The added values name per-profile provider homes, the harness workspace and the tool server registration; they carry no credential, session, receipt or key. Authentication still uses native peer verification and the profile receipt flow, and none of these values grants authority.

### 2026-10-09 authorized scoped installation command

The operator authorizes token-checked manager installation for user/machine scope and missing-installation recovery under 2026-10-09-desktop-service-installation-adr. This extends the shell's manager-start surface to verified native installation followed by shell dispatch of the published manager. Machine scope elevates the installer only. Runtime transport, profile and supervision authority remain excluded.

### 2026-10-10 authorized startup ownership and optional-installation amendment

Accepted under the user's explicit instruction that installation is optional, admin installation supplies a machine-start platform manager, user installation supplies login startup, and every running Cadrumo GUI must establish runtime supervision. This supersedes the earlier exclusions of desktop-owned supervision and Windows SCM hosting for this scope. A boot-time Windows service is a lifecycle broker only: it launches and watches per-user managers using genuine user logon tokens; it never owns profile credentials or runs a taxpayer runtime as SYSTEM. User-only installation retains unprivileged login startup. Cadrumo embeds the existing manager supervision core as a fallback when no installed session manager owns supervision, with the same native ownership lock, runtime start claim, process identity verification, heartbeat/recovery and authenticated client readiness. Existing installed managers retain ownership; a running GUI watches their liveness and takes over after ownership is released. Installation registration, dispatch acknowledgement, a PID or a supervisor ready line alone never establishes application readiness. CLI, TUI and MCP remain connect-only. Build and command acceptance exercise the shipped Cadrumo startup path and fail when supervision or real native IPC readiness fails. No development-host boot/login registration is required to test GUI fallback. Real installed boot/login acceptance remains separately reported until exercised on a disposable host. Detailed prior evidence: 2026-10-09-runtime-process-lifecycle-audit.

### 2026-10-12 desktop without bundled documentation

Operator direction 2026-10-12: the documentation is not a critical component; the Tauri application must be fully functional with or without it, and must understand that the documentation is not bundled and behave accordingly. This amends the window "built around the bundled user documentation" so that the documentation is optional.

- The package manifest's `user_docs` statement governs the documentation state; file presence alone never decides. `bundled: false` is reported as `notBundled`. A bundled tree, media-type table or documentation policy that cannot be admitted, or a manifest with no statement, is recorded as a diagnostic failure and reported as `unavailable`. None of these refuses the launch.
- Whenever no documentation is served, the host registers the documentation scheme so that it refuses every request under the closed policy, and `desktop_environment` reports the state instead of an origin and languages. Admission of a served tree keeps its existing checks. The WebView2 interface requirement and every shell authority constraint above still apply.
- The shell keeps every other function unchanged: the TUI, console and Python terminals, logs, calendar, sign-in, manager start, settings and palette actions. The documentation pane states that this copy was built without the documentation, or that it could not be opened, instead of loading a frame; documentation search and the documentation language list are empty. The adversarial isolation proof applies whenever documentation is bundled.

### 2026-10-12 sign-in view on every loss of sign-in

The owner ruled first-hand on 2026-10-12 that Cadrumo is a GUI application with only one active, signed-in profile, and that the shell shows the sign-in screen when the profile sign-in times out, goes inactive, or no profile exists (`2026-10-12-mcp-parity-agent-inside-the-signed-in-profile-adr`). This amends when the sign-in view of `2026-10-04-application-sign-in-adr` is shown. Before, it was shown only before the TUI pane starts while the active profile has no live sign-in.

- The shell withholds the TUI and shows the sign-in view whenever the sign-in expires by its idle or absolute deadline, is signed out, is locked, or is lost to lock-down, and whenever no profile exists.
- It learns of each from the runtime's pushed session events where they reach it, and otherwise from the `sign-in-status` read it already polls. It never infers a sign-in from its own state.
- A locked profile shows the sign-in view. Whether resuming a locked profile happens in the view or is handed to the TUI's flow stays as `2026-10-04-application-sign-in-adr` rules.
- The view offers another profile only while signed out, because only one profile is signed in at a time.
- The shell still holds no session, receipt, credential or runtime connection. It never signs in on an agent's behalf.

## Implementation

### Amendment 2026-10-15: canonical language synchronization

Accepted under the user's explicit request for shared language switching in Settings, Cmd+K, documentation and TUI. The blanket frontend-only shell-settings constraint is amended for language only: the shell may read, write and observe the canonical authenticated profile preference through narrow token-checked host commands and the verified person transport. It receives no new custody or credential authority. Profile mutations retain registered-operation validation and record preconditions; a notification is an invalidation cue, never authority or a persisted substitute. Signed-out choices remain transient and cannot write a profile or its hint. Explicit per-invocation CLI overrides remain supported.

The existing documentation bridge gains a bounded supported-language request and completion instruction under the same exact origin/source checks. One subscribed frontend controller updates chrome, projections and documentation; profile-scoped runtime notices refresh mounted TUI presentation without discarding staged work. Background observation must not extend person activity. This scoped exception supersedes only earlier statements excluding backend language preferences. Evidence: `2026-10-15-language-sync-reference`.

The installed interactive TUI follows the canonical profile language ahead of inherited environment or Settings language defaults. Those defaults remain its fallback when the profile has no preference. This precedence is scoped to the interactive host lifetime, resets when it exits and does not change ordinary CLI per-invocation overrides. The separate TUI module grammar accepts no language launch flag; no supported explicit TUI flag is removed. This closes the observed case where the desktop adopted a profile change while an inherited setting kept the TUI in its prior language.

We will build the desktop window as a React shell at the app origin. A left icon rail sits beside a main area that splits the packaged user documentation, in a cross-origin iframe, with the Cadrumo TUI. A single toggleable bottom panel holds three tabs: Console, Python and Logs. Approved additions (2026-10-04):

- Enter restarts a session that has exited.
- Desktop-host events appear in the log view.
- Ctrl+= / Ctrl+- / Ctrl+0 zoom the documentation only.
- The layout is remembered between launches.

**Layout** (user direction 2026-10-04, prototyped and reviewed):

- **Rail.** A collapsed, icon-only vertical toolbar with one tab stop and arrow-key movement. From the top:
  - Search, which opens the palette
  - Docs home
  - TUI, which toggles the TUI pane
  - One bottom-panel toggle, carrying the log error-count badge. It opens the remembered Console, Python or Logs tab and collapses the panel when open; tab selection remains inside the panel and in the existing shortcuts and palette actions.
  - Settings at the bottom

  Every rail item shows a tooltip with its label and shortcut.
- **Main area.** The documentation and the TUI, side by side or stacked, with either pane first. The split ratio is remembered as a share, and a keyboard-operable separator resizes it. Hiding the TUI gives the documentation the whole area while the TUI session keeps running. Swapping, reorienting and hiding never remount the documentation frame or a terminal. Both panes have a slim header, because the user asked on 2026-10-04 for a maximize control beside the swap, split and close controls on the docs, the TUI and the bottom panel. The documentation pane's header carries maximize, swap and orientation, with no close. The TUI pane's header adds its status and hide. Double-clicking a header toggles maximize. Maximizing an area hides the others without remounting them, and reaching for another area restores the layout. The iframe starts on the entry of the preferred language.
- **Bottom panel.** One element with the Console, Python and Logs tabs. Its height is remembered as a share of the window and resized with a keyboard-operable separator. Collapsing it hides it entirely. The documentation keeps at least 200 px, and the panel at least 140 px.
- **Palette.** Ctrl+K (⌘K on macOS) opens one palette for the whole window. It lists matching shell actions with their shortcuts and documentation results from the docs frame's search, grouped by kind: terms, casillas, CLI commands and pages. Selecting a documentation result navigates the documentation. The docs' own Ctrl+K palette and sidebar trigger are relayed to this palette, so the app has one search.
- **Settings.** A popover from the rail. It holds:
  - appearance: follow the documentation, light or dark
  - terminal colours: match the appearance, or always dark
  - the split's orientation and which pane comes first
  - terminal text size
  - reset layout
- **Theme.** Shell tokens are generated from the documentation palette declared in `docs/conf.py`, not copied. A forced appearance is pushed to the documentation. Terminals use a bundled JetBrains Mono, and icons are a bundled inline set.

**Shared primitives.** The shell is built from:

- one action registry, which every keymap chord, palette entry, rail tooltip and menu shortcut is derived from
- a context-menu model rendered natively by the host
- the palette
- a split
- the log view
- the rail
- the icon set

A chord or label is declared once, in the registry.

**Packaging and origins.**

- The documentation ships under `P/docs/user/` in the owner's published layout, with English at the top and es/ca/hu under `<lang>/`. The language switcher (`docs/_templates/cadrumo-language-switcher.html:19`) depends on that layout. A docs manifest lists the languages, the entry path for each, a sha256 inventory and the hashes of executing inline scripts. The shell takes entry paths from `desktop_environment` and never builds them itself. The packaging step refuses missing Pagefind output and any remote reference.
- Documentation is served read-only through the `cadrumo-docs` scheme with path containment, a closed MIME table and its own CSP:
  - `script-src 'self' 'wasm-unsafe-eval'` plus the manifest hashes. Pagefind needs only `'wasm-unsafe-eval'`, because it instantiates WebAssembly from bytes and runs a classic worker from 'self' with no blob URLs.
  - `connect-src 'self'`
  - `X-Content-Type-Options: nosniff`
  - `form-action 'self'`
  - `frame-ancestors` set to the shell origin
- The shell CSP changes `frame-src` to the documentation origin.
- A desktop documentation flavor:
  - removes the MathJax CDN reference
  - disables hoverxref's remote embed
  - loads the bridge script before `cadrumo-docs.js`

**Bridge protocol.** `window.postMessage` with an exact origin and source check on both sides, envelope `{channel: "cadrumo-desktop", version: 1, type}`.

documentation to shell:
- `ready {url, title, lang, theme}`
- `location {url, title}`
- `theme {theme}`
- `shortcut {id}`. This includes `palette.open`, relayed for Ctrl+K inside the docs and for a click on the docs' own search trigger, which is intercepted in the capture phase.
- `open-external {url}`
- `context-menu {x, y, selection, link}`, where selection is at most 65,536 characters
- `search-results {id, results}`. Each result is `{kind, title, url, excerpt, ranges}`. The excerpt is plain text with match ranges, never HTML, and only same-origin documentation URLs are allowed. Results are ranked by the docs search controller.

shell to documentation:
- `keymap {chords}`, matched on `KeyboardEvent.code`
- `command {name: back | forward | home | navigate, url?}`. `navigate` is refused for any URL outside the documentation origin. `home` goes to the manifest entry of the active language.
- `search {id, query, limit}`, with a bounded query and limit, and at most one request in flight per id
- `zoom {factor 0.5 to 2.0}`

**Host IPC** (the semantics are committed; field names follow the technical plan):

- Terminals, at most one live session per kind (`console`, `python`, `tui`). Every command carries the token.
  - `terminal_open {kind, cols, rows, output}` returns a session. It streams one Tauri Channel of tagged frames, data plus `started`, `exited` and `failed`, so `exited` can never overtake output.
  - `terminal_write` takes a raw body, or a bounded JSON byte array once Tauri has fallen back to postMessage. Headers are sent as a plain object. The shell retries `queue_full`.
  - `terminal_ack` reports a cumulative offset, as credit backpressure: pause at 512 KiB unacknowledged, resume below 128 KiB.
  - `terminal_resize`
  - `terminal_close` settles before it returns.
  - A reload of the top frame settles or replaces every session.
  - `console` is the platform's interactive system shell: PowerShell 7, falling back to Windows PowerShell 5.1, on Windows, and the account's login shell on Linux. It's resolved absolutely, never through PATH from the working directory, with package `bin/` first on PATH.
  - `python` is the packaged interpreter with no arguments.
  - Both start in the user's home directory with the same child environment as the TUI. The TUI starts in the pinned storage root.
- Logs:
  - `logs_subscribe` delivers batches of at most ten per second, starting with a 5,000-record backlog from a 10,000-record ring
  - each record carries `seq`, `source`, the raw timestamp, a parsed timestamp or null, a level or null, a logger or null, the message, a detail (continuation lines) or null, and a host process
  - each batch carries the source state
  - Rust receives the canonical line format from the build-generated Python defaults on the Windows default-settings path, or from the Python environment query on fallback paths. It keeps no independently authored copy.
- Shell commands:
  - `desktop_environment`: output language and documentation origin and languages
  - `open_external`, Rust-only through the opener
  - `shell_clipboard_read` and `shell_clipboard_write` for text
  - window state, Rust-only, with no JavaScript command
  - WebView2 browser accelerator keys and default context menus are disabled.
- Browser-mode tests of the shell use a stand-in documentation origin.

**Keymap** (shell-owned, declared in the action registry, reserved from xterm through `attachCustomKeyEventHandler`, and relayed from the documentation through the bridge). "Mod" is Ctrl, or ⌘ on macOS. "Not in a terminal" means the chord passes through to a focused terminal.

| Chord | Action | Scope |
|---|---|---|
| Mod+K | Open or close the palette | Not in a terminal; reaches the shell from the browser page too (amendment 2026-11-20 in `2026-10-27-sede-browser-adr`) |
| Mod+Shift+K | Open or close the palette | Everywhere |
| Mod+Shift+T | Show or hide the TUI | Everywhere |
| Ctrl+` (physical Backquote) | Show or hide the bottom panel | Everywhere |
| Mod+Shift+1 / 2 / 3 | Console / Python / Logs tab | Everywhere |
| Mod+Shift+L | Logs tab | Everywhere |
| Mod+, | Settings | Not in a terminal |
| Alt+Home | Docs home | Documentation or chrome |
| Alt+Left / Alt+Right | Documentation back / forward | Documentation or chrome |
| Mod+= / Mod+- / Mod+0 | Documentation zoom | Documentation or chrome |
| Mod+Shift+C / Mod+Shift+V | Copy / paste | Terminal |
| Escape | Close the palette, a menu or settings | That surface |
| Enter after exit | Start the session again | Exited terminal |

**Context menus.** The shell draws every context menu itself, in the Cadrumo theme, the same in the desktop application and the browser display; the host shows no native menu. Each item carries its localized label, its icon and, where an action of the registry has a chord, that chord, shown in the platform's notation. A pointer-opened menu opens at the pointer; the keyboard menu key opens it at the focused element, and for the documentation at the iframe rect plus its border plus the relayed client coordinates. When a terminal application has mouse tracking on, Shift+right-click opens the menu.

| Target | Items |
|---|---|
| Documentation | Copy; Copy link address; Back; Forward; Docs home |
| Console and Python | Copy; Paste; Select all; Clear |
| TUI | Copy; Paste; Select all |
| Log line | Copy line; Copy visible; Show only this logger; Show only this level or worse |

**Persistence.**

- Window size, position and maximized state go through a host window-state module. It stores them as `window-state.json` in the declared webview location, restores them on window ready within the visible monitors, and saves them atomically on close, with no JavaScript command. The window-state plugin was set aside because it creates an undeclared `%APPDATA%` directory, which `2026-10-04-canonical-environment-adr` forbids.
- Settings and presentation choices go in shell localStorage: pane visibility, active page, maximized pane, split ratios, panel visibility and tab, documentation zoom, calendar face, profile section/filter/disclosures and the chosen minimum log level. A fresh layout shows Profile and the agent where available; the TUI is closed until requested. Existing explicit saved pane choices are retained. See the 2026-10-21 amendment.
- Every read is guarded, so the layout falls back to defaults.

## Rationale

The iframe shell is the only option that meets three needs together:

- terminal sessions persist while the documentation navigates
- the documentation and the TUI share the main area, with overlays such as the palette composing over both
- documentation scripts are kept from IPC

On Windows the pinned crates reach subframes, so origin separation alone doesn't do the third job. It is done by the self-gated token, top-document channel delivery, and the documentation CSP, and the packaged test proves it adversarially. Separate webviews remain the fallback if that proof fails. Serving from package files follows the size and file count in `2026-10-04-desktop-shell-reference`.

The user's layout puts the two most useful surfaces, the documentation and the TUI, side by side. It folds the shells and the logs into one panel, so the window has a single secondary surface instead of a flyout plus a panel. A shell-owned keymap made of Mod+Shift chords and the physical Backquote key avoids every key the TUI and the shells bind. One action registry keeps chords, labels and menus consistent. Pushed channels with credit backpressure replace polling without dropping output.

## Consequences

**Benefits.**
- The documentation is the window's primary surface, with offline search in four languages, reachable from one palette.
- The documentation and the TUI can be read and used at the same time.
- Terminals no longer poll.
- Logs from every Python process on the storage root that logs through `configure_logging` show in one place. That includes the runtime (`src/cadrumo_runtime/host/main.py:53`).

**Accepted costs.**
- An installed package grows by about 450 MB and 63,000 files across four languages, measured at packaging.
- The documentation needs a desktop build flavor and bridge additions for search and navigation.
- Log records can't name the Python process that wrote them until a structured log sink is decided separately.
- A third terminal kind adds a platform shell resolution to the host.

**Reconsider if:**
- package size or file count proves unacceptable for installation
- Tauri stabilizes multi-webview layout
- the runtime-manager decision places runtime state or authentication prompts in the shell. This trigger has been exercised: `2026-10-04-application-sign-in-adr` placed the sign-in view in the shell.

**Seams kept but not built.** These need the user's approval:
- a status slot fed only through the runtime manager's own local IPC, never from the runtime endpoint
- a rail or palette action that asks the manager to `reveal` its UI, which the constraint above allows but the user hasn't asked for
- a close prompt keyed to a fact the TUI reports, that it has an open interaction, rather than to runtime state

Acceptance (user, 2026-10-04) doesn't mean that any part of this is implemented.

### Bottom-panel rail simplification amendment (2026-10-09)

Its startup-collapse and non-persistence clauses are superseded by the 2026-10-21 amendment; the paragraph below preserves the prior ruling.

Authorized by the user's request for one sidebar toggle instead of Console, Python and Logs buttons, retained notification counts, and a collapsed panel at application startup. The three rail buttons become one panel toggle using the existing panel-toggle action and shortcut. The existing log error count moves to this button, while the message notification count stays on Messages. Console, Python and Logs remain tabs in the panel, with their existing keyboard and palette actions. The active tab and panel size are remembered; open/closed state is local to the running window and is no longer restored or saved. Opening and collapsing preserve mounted terminal sessions within the same window. This refines frontend layout only and adds no host or runtime authority. Implementation: `native/desktop/frontend/src/App.tsx`, `src/shell/layout.ts`; browser assertions cover legacy saved-open startup, one toggle, both counts, tab retention and terminal reuse.

Amended 2026-10-16 under `2026-10-16-idle-churn-adr`: the shell no longer polls `sign-in-status`. It learns sign-in changes from one long-lived `cadrumo-runtime session watch` child, which re-reads only on a runtime cue, a pointer change or a status deadline. The sign-in view, language and agent hosts share that one observation. The shell process itself still holds no runtime connection, session, receipt or credential.

### Component setup in the window's own engine

The desktop host links the Rust component engine of `2026-10-24-rust-component-provisioning-adr` in process, and that engine is the desktop's only component-setup path. The host's `desktop_setup_*` commands, with their refusal codes, read setup status, start setup for exactly one item, approve or reject its plan, cancel, and remove; the window needs no runtime connection and no signed-in profile for them. The frontend names items and choices only, never a command, path or host. The host keeps what only the window knows: which check and setup it started, how far it read their events, the plan it approved and whether Resume may skip a second dialog. It pushes a typed `DesktopSetup` snapshot on a Tauri channel, with `runs`, at most one per item. The snapshot carries closed codes and locale-neutral facts, and the window words every item name, state, failure, action, note, retry notice, plan part and licence notice from the `desktop.setup` catalogue subtree in four languages. The shell holds no session, receipt, credential, token or DEK, and stores no setup state beyond the per-launch dismissal of the first-run panel.

For setup only, this amends "Shell settings are frontend preferences only. They never write product Settings or reach the backend": Settings carries one provisioning section with one status label and one button that opens the provisioning panel, and the palette gains per-element setup, check, retry and cancel actions (`2026-10-18-dependency-provisioning-unified-setup-adr` D10).

### Google account in Settings

Google sign-in is not setup. It is carried by `desktop_google_sign_in` and sign-out by `desktop_google_sign_out`, both closed, token-checked commands over the held person bridge's generic relay, submitting the product's `config.google.login` and `config.google.logout`. The host also reads the profile's stored sign-in through `config.google.status` and pushes it in its own snapshot field, beside the setup rows and never among them. Settings carries its own "Google account" row with the profile's signed-in state and one Sign in or Sign out button, and the palette's account group offers "Authenticate with Google". The shell stores no account state; where Google tokens are stored is not the shell's concern.

### Amendment 2026-10-21: saved views and single pane headings

Authorized by the user's design-polish request to remove repeated page titles, keep the TUI out of the default view, persist page view choices, and remember the selected log-level mode. The shell layout store is the single presentation preference owner. It restores the selected page, pane visibility and maximization, panel visibility/tab/size, calendar face and profile section/filter/disclosure choices, alongside existing appearance, arrangement and zoom preferences. The selected minimum log level overrides the host default until reset; resetting filters restores the host default. Fresh layouts open Profile and the agent where supported with the TUI closed. Existing saved TUI visibility remains an explicit saved arrangement.

This replaces the 2026-10-09 always-collapsed panel startup clause only; the single panel toggle, notifications and mounted-session retention still apply. The canonical pane header owns the visible page title and maximize control; page content supplies its own actions without repeating them. Profile navigation offers one section selector at each size. Search text, drafts, taxpayer values, log records, authentication and transient dialogs are not presentation settings and are not persisted here. Stored preferences are validated and tolerate unavailable storage. No runtime or host authority changes. Evidence: `native/desktop/frontend/src/shell/layout.ts`, `src/App.tsx`, `src/components/profile/UserProfilePage.tsx`, and `src/components/FilingCalendar.tsx`.

Amended 2026-10-22 under `2026-10-04-application-sign-in-adr` as amended that day: the sign-in host command signs the selected profile in through the window's person hold child instead of the canonical CLI login, which remains for a sign-in naming another profile.

### Amendment 2026-10-23: profile page actions, inline Censo and password change

Accepted by the user on 2026-10-23, who approved the profile page mockup with its change-password action and asked for it to be implemented. This refines the 2026-10-21 saved-views amendment for the profile page and adds one host exception.

- **Profile actions.** The profile page's actions are entries of the one action registry, so the palette, the page's actions button and its context menu offer the same list. Field actions (edit, copy, clear, about) follow the focused detail. The context menu and the actions button open through the shell's menu path.
- **Saved profile view.** The layout store keeps the profile's show filter (all, unset, required, filled), grouping (section, status, none), sort (form order, missing first, alphabetical) and collapsed sections. It no longer keeps a selected section. The section selector is a section index while the page is full screen and wide enough, and a sections menu otherwise. A stored filter from before this amendment is read as the equivalent show filter.
- **Censo.** Synchronization is a band of the profile page, not a dialog. It uses the existing `profile_censo_*` commands unchanged. The incoming values of a review are shown on the details they would change, and the review is still answered as a whole, apply or reject, with its digest. The band shows the census's last capture time served by `live.sync.status`.
- **Password change.** The host gains `profile_password_change`, a closed, token-checked command. It runs the canonical runtime CLI `config passphrase change --secrets-stdin` for the active profile. The current password, the new password and its confirmation travel in the command's raw body and the helper's standard input only. They are wiped on drop, and never appear in arguments, logs, diagnostics or the window's storage. The command line first proves the current password, then rotates the password without replacing the profile's data key. The window receives only a success or a refusal code. Nothing is retried, and an unconfirmed outcome is shown as unconfirmed. The shell still holds no session, receipt, credential, token or DEK.

Evidence: `native/desktop/frontend/src/components/profile/UserProfilePage.tsx`, `native/desktop/frontend/src/shell/layout.ts`, `native/desktop/frontend/src/App.tsx`, `native/desktop/src-tauri/src/shell/sign_in/password.rs`, and `native/desktop/frontend/tests/scenarios/user-profile.spec.ts`.

### Amendment 2026-10-24: the window's own person session

Accepted under the user's instruction of 2026-10-24 to implement native desktop sign-in, recorded with its commitments in `2026-10-04-application-sign-in-adr` (amendment of 2026-10-24). The sentences "signs the selected profile in through the window's person hold child" and "the shell process holds no session, receipt or credential" are kept as accepted history. The host now holds the person's runtime session for the selected profile on its own verified connection, and resumes a stored sign-in by reading the receipt proof the runtime minted. It holds it only while the window runs, never caches or forwards it to a terminal or TUI process, and still holds no DEK or password beyond the zeroized submission buffer. Every exception that named "the held person bridge" now names that session. The sign-in watch already ran on a native connection with no child since 2026-10-22, which also ends the `cadrumo-runtime session watch` child named in the 2026-10-16 note above.

### Amendment 2026-10-24: one navigation register for window links

Accepted by the user on 2026-10-24 ("all lgtm") after review of the link format and of where the register lives. `cadrumo://` is an internal register: only the window, its agent replies and its palette use it. The scheme is not registered with the operating system, the single-instance activation carries no link, and a launch argument is never read as a link.

- **Grammar.** `cadrumo://view/{id}`, optionally followed by a query of the element's declared parameters, and nothing else. `{id}` has one to four segments, each matching `[a-z0-9]+(-[a-z0-9]+)*` and joined by `/`, for example `ledger/invoices`. A link is at most 512 characters, lowercase, with no fragment, credential, percent-encoding, repeated or undeclared query key. `view` is the navigation namespace. Other authorities on the scheme, such as the corpus citation keys, never resolve as a view. A link carries no profile: the window shows only the active profile, and a link grants nothing.
- **Register.** The vocabulary is declared once, as data, in `src/cadrumo_client/contracts/navigation.toml` with its validating loader `navigation.py`, shipped in the wheel. It is neutral: each element has an id, which is also its link path, a parent, one label locale key used by the palette, and keywords. Retired ids are append-only and never reused. The register does not declare how the window implements an element. The window keeps its own id-to-layout table, and a coverage test fails unless the table covers exactly the ids the register declares. The desktop reads one generated projection, `navigation.json`, produced in the generator loop of `native/desktop/CMakeLists.txt` and served to the window as `virtual:desktop-navigation` and to the host through `build.rs`. The hand-written vocabularies in `cadrumoLink.ts`, `ipc/contract.ts` and `shell/presentation.rs` are removed.
- **Parameters.** Refined by the user on 2026-10-24: a link can point at a row, so the agent can report the link to an invoice or a movement it added. An element declares its own link parameters in the register, as a parameter name and a value kind, because which verbs make sense depends on the page; the set is to be revisited as pages ask for more. The first are `select` on `ledger/invoices` (an invoice) and on `ledger/movements` (a transaction), for example `cadrumo://view/ledger/movements?select={transaction id}`. A value is an opaque canonical record id of a declared kind with an exact grammar, never a natural key such as an invoice number, a tax id or an amount, because links reach agent replies and the clipboard. Parameters only show, select and focus; none edits, fills a form, submits or confirms. Each key appears at most once, in any order, and the formatter writes declared parameters in sorted order. The window honours a link only if it implements the element and every parameter given; otherwise resolution continues as stated and drops a parameter only with a notice that says so. A selected row is revealed, scrolled into view, selected and focused. A row hidden by the person's own filter, grouping or collapsed section is announced with an action to show it, and the saved view is not changed silently. A record that is not found leaves the page open with a notice that does not say whether it exists anywhere else. MCP results that name exactly one record of a selectable kind carry its link, formatted by the same client function.
- **Resolution.** The window opens the element. Otherwise the nearest ancestor opens, with a notice. Otherwise the link is refused with a toast. No link is silent.
- **Verbs.** A link shows and focuses its element and is idempotent. It never toggles anything away, edits, submits, confirms or answers a prompt. The palette may also toggle panes and panels.
- **Search.** The palette's view actions derive from the register, so a label, chord or id is declared once. The palette matches the localized label, keywords and id. A pasted `cadrumo:` link is one entry that opens it, or a refusal that says why. A copy-link action copies the current view's link.
- **Link producers.** Links are spelled through one client function that formats `cadrumo://view/{id}`: the operation-to-page table (`src/cadrumo/application/operations/operation_pages.py`, mapping to register ids), the AEAT setup handoff and the MCP `page.url`. The MCP service publishes the register as deterministic, searchable data: ids, parents, labels and keywords. This is operation-adjacent orientation, not persona, rule or skill text.
- **Unsaved and in-flight work.** Every navigation from a link, the palette, the rail, a page, sign-out, a profile switch or the window's close passes one guard register. The window works out which mounted owners the navigation would unmount: leaving a page unmounts that page, while showing a pane, panel or TUI page unmounts nothing. Each guard reports one state:
  - `clean` lets the navigation through;
  - `dirty` (staged or drafted values) asks once whether to discard or stay;
  - `busy` (an effect in flight whose outcome the owner must show) refuses with a toast and offers no override, because unmounting would lose a possibly `UNKNOWN` outcome;
  - `modal` (an open dialog or credential form anywhere in the window) stands down every navigation except the window's close with a toast and keeps the form, as the TUI does.

  A navigation that unmounts nothing is never asked about. One navigation waits for an answer at a time; another request in that time shows a toast and does nothing. The window's close keeps its 2026-10-24 titlebar behavior, which the guard can never turn against the person: an open dialog never holds a close, a dirty or busy owner is asked about rather than refused, a close that arrives while a question is waiting is left unanswered, and a second close always closes. Reconciled 2026-10-24 after the plan-close review found the first wording let a dialog hold the close; before that this sentence read: "The window's close keeps its 2026-10-24 titlebar behavior: a busy owner is asked about rather than refused, and a second close still closes."
- **Focus.** After a navigation applies, the element's focus target takes keyboard focus when the element signals that it is mounted, not after a delay.

Rejected: a register outside the repository shared with cadrumo-agent (two release trains for vocabulary only this repository implements; the agent reads the register as Cadrumo's MCP service publishes it instead); a repo-level declaration such as `native/application-environment.toml` (the MCP service reads the register at runtime without a native package, so it would need a generated module checked into `src`); a typed Python module as owner (it puts the shell's page state under a Python package); registering each surface's internal targets in the register (a lower component would define the application's page state); `<window>` or the surface as the first path segment (the same element would have two identities); a profile segment (it only produced a refusal and grants nothing); OS protocol registration and single-instance forwarding; a URL router; and keeping hidden pages mounted to avoid prompts.

Evidence: the register `src/cadrumo_client/contracts/navigation.toml` with its loader `navigation.py`, the shared cases `src/cadrumo_client/contracts/tests/navigation_vectors.json` and the shipped-id baseline `navigation_shipped_views.json`; the projection `dev/packaging/native/desktop_navigation.py` in `native/desktop/CMakeLists.txt`; the window core `native/desktop/frontend/src/shell/navigation/` (`links.ts`, `resolve.ts`, `windowViews.ts`, `guards.ts`, `focus.ts`, `reveal.ts`, `useNavigator.ts`), `components/NavigationPrompt.tsx`, `components/ledger/RowReveal.tsx`, the modal layer of `components/ui` dialogs, and the palette in `shell/actions.ts` and `App.tsx`; and the scenarios `navigation-register.spec.ts`, `agent-page-links.spec.ts`, `navigation-guards.spec.ts`, `window-close.spec.ts` and `palette.spec.ts` under `native/desktop/frontend/tests/scenarios/`. The plan-close review and its fixes are in `2026-10-24-desktop-navigation-register-audit`.

### Amendment 2026-10-26: the shell draws every menu in the Cadrumo theme

Accepted by the user on 2026-10-26, who ruled that context menus are folded into the Cadrumo theme and drawn by Cadrumo everywhere, with icons and shortcut display. Native menus drawn by the operating system could not take the theme, icons or the shell's shortcut notation, so the desktop and browser menus looked different.

- **One drawing.** Every context menu and dropdown menu uses the shell's menu primitive in `native/desktop/frontend/src/components/ui/dropdown-menu.tsx`, with the theme's surfaces, borders, radii, focus treatment and spacing. No menu carries its own styling.
- **Icons and shortcuts.** An item may carry an icon from the shell's icon set and a chord. A chord is shown in the platform's notation, Ctrl on Windows and ⌘ on macOS, from the same declaration that binds it, so a shown shortcut is the one that works. A menu never shows a shortcut no chord binds.
- **No native path.** The host's `shell_context_menu` command and its native popup are removed with their tests; WebView2's default context menus stay disabled.

Evidence: `native/desktop/frontend/src/components/ContextMenu.tsx`, `native/desktop/frontend/src/components/ui/dropdown-menu.tsx`, `native/desktop/frontend/src/shell/actions.ts` and `native/desktop/frontend/src/shared/chords.ts`.

### Amendment 2026-10-27: AEAT access is edited in the window

Accepted by the user on 2026-10-27, who asked that every user-profile field be edited directly in the window and that none fall back to the TUI. Every user-profile field is edited on the window's profile page. Authentication facts (`auth.dni_nie`, `auth.numero_soporte`, `auth.fecha_validez`) use `user-profile.field-mutation` under the page's revision and digest like any field; secret-class facts are write-only inputs, never prefilled. The method, Cl@ve Móvil route and certificate file use `auth.provider.configure` with the page's revision and digest. The certificate file is chosen in the native dialog and reaches the window only as a token and a file name. A certificate passphrase or Cl@ve permanente password travels in a closed, token-checked command's raw body. It is wrapped once as the `auth.credential.save` secret and sent only on the runtime's secret frame after `secret_ready`, then wiped on drop. It never appears in arguments, logs, diagnostics, operation payloads or window storage, and nothing is retried after an unconfirmed outcome. The register element `profile/aeat-access` is a `gui` and `tui` element and opens the window's AEAT access editor in preference. The shell still holds no session beyond its own person session, and no receipt, DEK or stored credential.

### Amendment 2026-10-27: the window holds no domain data or domain logic

Accepted by the user on 2026-10-27, who ruled that the frontend is not to contain its own data or logic and may only remap and reuse values from the backend that the CLI and TUI can all use.

- **Served, not copied.** Tax, ledger, invoice, IVA, IRPF, Modelo and profile vocabularies, rate tables, category lists and families, classification and eligibility rules, field routes, identity rules, validation limits, grammar for amounts, percentages and periods, and every tax computation come from a backend operation or a generated projection of a backend owner. The window never declares them, and a parity test that guards a hand-kept copy is not a substitute; the copy is removed with its test.
- **Remap only.** The window may map served codes to its own layout, icons and localized wording from the generated catalogue, order and group served rows for display, and check that an input is well formed enough to submit. Every decision with a tax or ledger consequence is the backend's, and the window shows the backend's answer, refusal or preview.
- **One owner for all frontends.** A value the window needs is served through the same operation or contract the CLI and TUI use. Where none exists yet, the backend gains it before the window drops its copy; the window does not keep a copy while waiting.

Evidence: the inventory in `2026-10-27-profile-field-remap-plan` (Steps S07 to S10), including `native/desktop/frontend/src/shell/ledgerVocabulary.ts`, `native/desktop/frontend/src/shell/ledgerCommands.ts`, `native/desktop/frontend/src/shell/ledgerPlan.ts`, `native/desktop/frontend/src/components/ledger/invoices/invoiceModel.ts` and `native/desktop/frontend/src/components/ledger/setup/setupModel.ts`.

### Amendment 2026-11-03: tax wording is served, not remapped

Accepted by the operator on 2026-11-03, who ruled that the frontend never hardcodes tax facts or wording and that the CLI, TUI and desktop derive from the backend. This narrows the "Remap only" bullet above: the window may map served codes to its own layout and icons, but no longer to localized wording with tax meaning. Words, facts, flags and capabilities are served on each operation's records; generic chrome with no tax meaning stays in the generated catalogue. The commitments, field naming and deletion protocol are in `2026-11-03-backend-served-surface-adr`.

### Amendment 2026-10-31: dates and numbers follow the language

Accepted by the user on 2026-10-31.

Dates and numbers shown or entered in the window follow the language the frontend controller holds: `preferences.output_language` when signed in, the transient choice when signed out. No format or entry reading takes the browser or operating-system locale; the one read of the browser language is the startup page's first guess for its own wording until the host reports the language, and that page builds no `Intl` formatter (`native/desktop/frontend/src/startup.ts:8`, `:38`). The page language is set from the window's locale (`native/desktop/frontend/src/App.tsx:829`). Values on the wire stay canonical, whatever the language. A language change reformats held values and never reinterprets text not yet read.

### Amendment 2026-10-31: the window reads number marks

Accepted by the user on 2026-10-31.

This amends the 2026-10-27 ruling that the window holds no domain logic, for number marks and for the one file named below.

- **Presentation.** Reading the language's decimal and grouping marks into canonical decimal text is presentation, and the window does it in one function, `readLocaleDecimal` (`native/desktop/frontend/src/shared/numbers.ts:251`), which the editors reach through `decimalReading` (`native/desktop/frontend/src/components/editors/numberReading.ts:19`). Text that can be read two ways is refused, as the backend refuses it. Grammar for amounts and percentages, in the ruling, means the limits below and not the marks.
- **Limits stay served.** Decimals, zero, sign, bounds, unit and every rule with a tax or ledger consequence come from the backend.
- **Parity.** One table of lexeme, language and outcome, `native/desktop/frontend/tests/shared/locale-decimal-readings.json`, holds both readers. The window's reader is held to every row by `native/desktop/frontend/tests/shared/numbers.spec.ts:248`, and the backend's `read_edit_number_lexeme` (`src/cadrumo/application/modelo/edit_number_parsing.py:90`) by `src/cadrumo/application/modelo/tests/test_edit_number_table.py`. The table is a checked-in file; no generator produces its expected column. For this reader only, this replaces "a parity test that guards a hand-kept copy is not a substitute".
- **Modelo stays lexeme.** Modelo entry sends the raw lexeme and its language to `modelo.edit.preflight` (`native/desktop/frontend/src/components/modelo/form/session.ts:254`, `native/desktop/frontend/src/components/modelo/form/ValueCell.tsx:164`). The window does not read it (`2026-08-24-modelo-edit-contract-adr`).
- **`native/desktop/frontend/src/shell/ledgerGrammar.ts`.** Its amount rules (`:137-143`), percent limits and refusals (`:211`, `:220-264`), year bounds (`:352-353`) and period codes (`:354-381`) are copies under the ruling and move to served grammar. For this file only, and until `2026-10-27-profile-field-remap-plan` Step S10 lands, this replaces "the window does not keep a copy while waiting". That Step names `native/desktop/frontend/src/components/ledger/setup/setupModel.ts` and does not yet name this file. Exact decimal helpers and well-formedness checks stay.
- **Held in the window, not authorized here.** Two checks beyond well-formedness remain in the window, and this amendment names them without carving them out. The first is IBAN mod-97, `ibanProblem` (`native/desktop/frontend/src/shared/iban.ts:10`), used by `native/desktop/frontend/src/components/editors/fieldCheck.ts:71` and by the setup page's accounts pane. The second is the two-way-decimal check, `isTwoWayDecimal` (`native/desktop/frontend/src/shared/numbers.ts:193`), which `ledgerGrammar.ts` applies locale-blind (`:163`, `:198`, `:256`), and `heldDecimal` (`native/desktop/frontend/src/shared/numbers.ts:278`), which spells a decimal the reader has settled with a trailing zero so that refusal does not fire. Each is a copy under the ruling and needs a ruling or a move to a served rule.

### Amendment 2026-10-27: the in-app Sede browser

Accepted by the user on 2026-10-27, who chose an in-app browser that streams Cadrumo's own Chromium page into a panel ("implement 1)"). The commitments are in `2026-10-27-sede-browser-adr`. For this record:

- **Nothing remote loads in the webview** still holds. The Browser page draws images, received as bytes, on a canvas. The webview fetches no remote resource, and the CSP is unchanged. The page shows the remote page's origin and path, never its query, and has no URL entry.
- **Rail and palette.** The rail gains a Browser item that opens the Browser page. A click on the AEAT item opens the Browser page at the Sede, and its context menu offers "Open in external browser", the existing `link.aeat` action through `open_external`. The palette offers both actions, and the Browser toolbar offers "Open in external browser" for the current page. The register gains a `gui` element for the page.
- **Host.** The host gains closed, token-checked commands to open, close, give input to, navigate, resize and credit a view, answer a page dialog, answer a download or file chooser, and open the current page externally. A download opens the native save dialog and its bytes go only to the path the person picks; a file chooser opens the native open dialog and the chosen file goes to the page. Neither enters Cadrumo custody unless the person imports it. For "Open in external browser" the window sends no URL; the host opens the view's current URL, which it holds and never forwards to the window, through `open_external`. Beside its person session, the host opens one view connection per open view, attached with the single-use token of `2026-10-04-application-sign-in-adr` (amendment 2026-10-27), and relays it on one Tauri `Channel` delivered to the top document only. Frames, titles, URLs and input never enter host logs, diagnostics, the log view, window storage or the documentation frame.
- **Keys.** While the canvas has focus it receives keys as a terminal does, and the shell reserves only its everywhere chords. Amended 2026-11-20 in `2026-10-27-sede-browser-adr`: Mod+K, a key a browser keeps for its chrome, also reaches the shell.
- **Lifetime.** Leaving the page keeps the view running without frames. Closing the page or the window, or retiring the window's person session, ends it; it has no other time limit. The navigation guard reports the page `busy` only while the view publishes its session.
- The shell still holds no session beyond its own person session, and no receipt, cookie, storage state, credential or DEK.

### Amendment 2026-10-29: the AEAT sync page

Accepted by the owner on 2026-10-29 with `2026-10-29-desktop-aeat-sync-adr`.

- **AEAT sync run family.** The `aeat-sync` page brings AEAT data into the profile through the host's `aeat_sync_*` commands, which submit only the closed list of read captures in `2026-10-29-desktop-aeat-sync-adr`, a Rust constant checked by test against the contract manifest. The run is held by the host for the signed-in profile, survives page navigation and is discarded on sign-out, profile change and window close. The window receives closed states, outcomes and served wording only. Nothing is submitted to AEAT.
- **Census entries.** The one Censo flow (the `profile_censo_*` commands and the profile page's band) is reachable from a global command palette action on every page, the profile page, the Modelo page and the AEAT sync page's census area. Each entry opens the same flow; none duplicates it.

## Amendment 2026-10-31 - one window per storage root

Basis: the user pre-approved ADR changes for the macOS platform bring-up, recorded in the Description of `2026-10-30-macos-platform-plan`; this is its Step `S12`. The root-cause analysis of the macOS start failures found that a launch on one storage root exited silently because it handed activation to a window open on another root (failure mode F2). Implemented in commit a91d83dd6a.

What changed:

- The single-instance lock key is the channel family scoped to the storage root the launch's environment selects: `<family>.root.<storage identity>`, where the storage identity is the 64-digit hex digest of the root's physical identity that already names the runtime serving that root. The launch resolves the root, and creates it owner-only when it is absent, before it claims. The grammar and its shared vectors are declared once in `src/cadrumo/core/connection_transport.py`, projected into the native contract, and consumed through `native/application/src/instance_scope.rs` by `native/desktop/src-tauri/src/shell/single_instance/mod.rs`. Every platform's lock and activation names (Windows objects, Linux runtime-directory files, macOS transient-transport files) take the scoped key in place of the family.
- Two paths to one directory give one key, so launches on one root still hand off to its open window across versions and install paths. A launch on another root takes a lock of its own and opens its own window. Stable and preview stay separate through the family.
- The window that holds a root's lock supervises that root's runtime through the manager session lock scoped to the same root (`2026-10-04-runtime-manager-architecture-adr`, amendment of the same date).

Superseded sentences:

- Constraints: "The lock is per user, keyed by identity family and channel." now reads: "The lock is per user and storage root, keyed by identity family, channel and the root's storage identity."
- Constraints: "A second GUI launch hands its activation to the open window and exits 0." and "A newer version launched while an older window is open hands activation to that window" now apply to a window open on the same storage root.

Unchanged: the headless CLI passthrough never takes the lock; the other-session report, activation protocol, patience and foreign-object refusal are as before. Outside this amendment: durable recording of pre-log admission outcomes and the close-time relaunch wait (plan Step `S13`), and isolating tests from the real per-user transport directory (plan Step `S16`).

## Amendment 2026-10-31 - a quit settles the changes it submitted

Basis: the user pre-approved ADR changes for the macOS platform bring-up, recorded in the Description of `2026-10-30-macos-platform-plan`; this is its Step `S14`. The root-cause analysis of the macOS start failures (failure mode F5) found that a quit during a profile creation killed the helper running it with no record of what happened. It also found that every orderly quit logged `session_unavailable` as a failure.

What changed:

- **One close for every ending.** A quit, a window close and a termination signal (a logout, a system shutdown or a stop sent to the process) all end the window through the same close. On POSIX hosts the window takes `SIGTERM` from its default disposition before its run loop starts, and answers it by asking the application to exit.
- **Settle window.** The close first stops admitting changes: the profile host refuses further relayed operations, and the helper lane refuses further mutations. Reads go on. The changes already submitted then share one settle window to report before any client ends. It is `OPERATION_SETTLE_BOUND` in `native/application/src/shutdown.rs`, equal to the runtime's drain bound, so a quit never gives submitted work less time than a runtime stop does. A change that reports in time ends with its own outcome. One still running is ended with its client, and the runtime's journal records what happened to it (`2026-10-04-runtime-manager-architecture-supervisor-contract-adr`, amendment of the same date).
- **Relaunch patience.** The relaunch patience is now the settle window plus the supervisor close bound plus the runtime drain bound.
- **Expected outcomes are not failures.** A closing window's own refusals carry the reason `host_closing` (`cadrumo_application::shutdown::is_host_closing`). They are not recorded as failures and are logged at information level. A helper that the close refused or ended has the timing outcome `interrupted`. A change that the close ended is logged at warning level, because its effect is unknown to the window.
- **Next launch.** When the close ended changes before they reported, the window appends a payload-free record naming each change by its closed command identity to `cadrumo-close-outcomes.jsonl` in the root's log directory. The next window on that root asks once (`previous_close`) and says that the outcome of the change is unknown and should be checked before it is repeated. It then marks the record reported. A settled close writes nothing. The runtime journal stays the authority on each change's outcome; the record only remembers that the person was not told.

Unchanged: admitted work is owned by the runtime and survives the client disconnecting. The window holds no journal of its own and never infers an outcome from a timeout.

## Amendment 2026-11-02: dockable single-instance panels

Accepted under the user's explicit CADRUMO-WINDOWMANAGER implementation request. Fixed main/agent/bottom placement becomes a default. Panels support tab groups, directional splits, swaps, expansion and floating presentation. Each existing panel has one mounted owner; moves never duplicate terminals, documentation or private work. Console, Python and Logs are individually dockable. Existing page navigation and unsaved-work guards remain authoritative.

A versioned presentation tree validates identities, active tabs, ratios and floating geometry. Legacy preferences seed its default; no private data is stored. Fullscreen is transient and restores the prior arrangement. F11 is globally reserved; Escape exits fullscreen only when no nearer modal owns dismissal. Floating within the main window adds no host authority; additional native windows require a refinement of the main-window-only boundary. No new dependencies are introduced. This supersedes fixed placement only; localization, theme, profile gating and session lifetime remain binding. Evidence: `2026-11-02-cadrumo-windowmanager-reference`.

## Amendment 2026-11-20: typed background-task cues

Basis: the operator authorised this amendment by demand on 2026-11-20, relayed by PRIME in the LEDGER-CLASSIFY brief. The decision is recorded in `2026-11-20-ledger-classify-queue-adr`, constraint 7. The status of this record is unchanged.

- When a background job's backend record changes, the host sends the window a typed cue `{family, profile_id, job_id?, revision}` on one subscribed background-task channel.
- `family` is a closed vocabulary, starting with `ledger_classification`. `revision` is the opaque revision the backend serves. The cue carries no private fact and grants nothing.
- The window re-reads through the typed read operation, gated on revision. It also re-reads on subscribe and on window focus. No periodic polling is added.
- The shell shows a background-task indicator. The window still holds no domain data: the indicator renders what the read returns.

## Amendment 2026-12-02: the desktop never starts the TUI

Basis: Constraint 7 of `2026-12-01-desktop-tui-decoupling-adr`, accepted by the operator on 2026-12-01 on the ruling that the TUI is internal and never triggers from the desktop. Applied by Step `S06` of `2026-12-01-desktop-tui-decoupling-plan`. The accepted text above is kept as history; where it conflicts, this amendment governs.

- The main area holds the documentation and the pages. It never holds the TUI. "A main area that splits the packaged user documentation, in a cross-origin iframe, with the Cadrumo TUI" now reads "a main area that holds the packaged user documentation, in a cross-origin iframe, and the window's pages".
- Terminal kinds are `console` and `python`, at most one live session each. The `tui` kind is removed from the host; an open request naming it is refused.
- `Mod+Shift+T` and the TUI rail button are retired. A saved layout that names the TUI pane degrades to the default layout.
- The close prompt keyed to a fact the TUI reports, that it has an open interaction, is retired with the pane.
- The shell no longer withholds or starts a TUI on sign-in state; it shows the sign-in view on the same conditions as before.
- The shell offers the sessionless installation acts on a Settings, Instalación screen through closed host commands that start the canonical command line. This is an exception to "no runtime control", limited to the acts the runtime's installation table serves. The window holds no act, rule or wording of its own.
- A person may still start the TUI by hand in the console pane. That is a command they type; the app never issues it and never reacts to it.

## Amendment 2026-12-03: one settings destination, existing owners

Accepted under the operator's advance authorization on 2026-12-03 to implement and verify unified desktop settings, including both shell entry points, the existing Agent entry, item search, common and advanced sections, persistent application typography, four-language copy and consolidated real-component stories. This refines presentation and local preferences within the existing boundaries; it creates no host command, custody capability or installation authority.

- The earlier Settings popover description is replaced by one Settings task surface. The rail gear, Show Settings action in the existing command registry and Mod+, open its Appearance section directly; the Agent entry opens its Agent section. Targeted setup and installation entries open their corresponding sections. Task hosting uses the shared dialog primitive and its owned-window policy, with its browser fallback. Account/profile management stays in the application header, About stays its existing view, and conversation model/effort stays its existing picker.
- The sentence "Shell settings are frontend preferences only. They never write product Settings or reach the backend" continues to govern shell presentation preferences. The unified frame may also embed the already-authorized shared language controller, exact-reader Agent controls, component setup store and served installation acts. Each retains its current host/service/runtime owner, eligibility, read states, secret channels, revision checks and actions. One frame does not turn them into shell preferences or introduce a second state owner.
- Application font family and text-size choices are validated, nonsecret local shell preferences alongside the existing appearance and terminal preferences. They use the existing generated type stacks and bundled fonts, respect system scaling, and apply to shell interface documents and owned task windows. Terminal canvas metrics and external document content retain their current owners. Workspace reset preserves typography; typography reset changes only those two fields. Query, targets, drafts and private values are never persisted.
- Settings navigation, item-search activation and dismissal all preserve operation-owner guards. Installation running and recovery-code handover stages cannot be abandoned by section switching, Back, Escape, backdrop or task-window Close. Navigation never approves or cancels an action. Profile replacement/loss clears old-reader content, drafts and search destinations, and ignores late replies. Search indexes public offered labels only and reveals/focuses a control without executing it.

Evidence: current `native/desktop/frontend/src/components/Settings.tsx`, `components/WindowOverlays.tsx`, `components/AgentColumn.tsx`, `components/agent/AgentSettingsPanel.tsx`, `components/installation/InstallationDialog.tsx`, `components/setup/ProvisioningPanel.tsx`, `shell/layout.ts`, `shell/useWindowAppearance.ts`, `shell/useWorkspaceArrangement.ts`, `shell/useWindowOverlays.ts` and `shell/windowActions.ts`. Existing language, provider custody, setup and installation decisions remain binding. The primitive owner separately records the owned-task-window refinement; this amendment does not redefine it. Acceptance records authorized work, not passing implementation evidence.

## Amendment 2026-12-03: Follow system is the default appearance

The operator corrected the settings preview in this session: Follow docs was intended to mean Follow system. This explicit correction supersedes the earlier documentation-following appearance choice, including the appearance bullet in the shell implementation and any inherited selector wording. The stored follow token now resolves directly from the operating system light/dark preference, observes later system changes and does not take the documentation's selected theme as shell authority. Existing explicit light and dark choices, choice order, generated palette ownership and terminal colour preference keep their behavior. Existing follow records use the corrected system meaning without a new persisted schema. Required en/es/ca/hu copy uses the new canonical follow_system key; retired follow_docs wording is removed from active controls and declarations. Evidence: the operator's preview correction and the prior implementation in native/desktop/frontend/src/shell/useWindowAppearance.ts, which resolved follow from docsTheme.

## Amendment 2026-12-03: task windows are native owned windows

Basis: the operator's direct ruling of 2026-12-03, recorded as row FS-273 of the filing-smoke live test: popup windows in the desktop app are panels inside the main window and must become real platform-native windows, not panels constrained to the main window. The ruling authorizes this amendment, which is accepted on that basis, dated 2026-12-03. It is the refinement that the 2026-11-02 amendment requires when it says "additional native windows require a refinement of the main-window-only boundary". Every other constraint above stays binding.

- **What moves.** A task window is a surface the person works in: an edit or correction dialog, a review, an import or export, setup, settings and profile editors, the invoice editor sheet. Each opens as a native window owned by the window it was opened from. Transient UI stays inside its window: menus, popovers, tooltips, the command palette, short confirmations (leave, discard, delete) and the sign-in gate, which replaces the main window's content and can open without a person's gesture. Docked and floating panels of the 2026-11-02 amendment are panels, not popups, and are unchanged.
- **One mechanism.** The dialog and sheet primitives own the choice; a caller never opens a window itself and only opts a transient surface out. When the host offers owned windows, the primitive opens `about:blank#<name>` with `window.open` and portals the same React tree into the new document. The new window runs no script of its own: every handler, state and IPC call stays in the main document's realm, so no logic, state or fact is duplicated, and the backend serves every read once, to the main document. Stylesheets and the root element's theme, language and direction attributes are mirrored into the new document. Where the host offers no owned windows (a plain browser, the scenario harness by default), the primitive renders the same content as an in-window layer.
- **Creation and ownership.** The main webview's new-window handler admits only `about:blank` with a bare name fragment (`[a-z0-9-]`, at most 48 characters) and refuses every other request. It builds a `WebviewWindow` labelled `task-<name>` in the opener's WebView2 environment (Windows), related view (Linux) or webview configuration (macOS), with `parent` set to the topmost open task window or else the main window: an owned window on Windows, a child window on macOS, a transient window on Linux, so it stays above its owner on every platform. A second window of a name already open is refused and the primitive falls back to the in-window layer. A task window's own new-window requests are refused, and its navigation is limited to its `about:blank` document.
- **Modality.** Every task window is modal to its owner. The host disables the owner when it creates the window, and enables and refocuses it when the window is destroyed. The shell also marks its own root inert while a task window is open, so the block holds where a platform does not disable the owner.
- **Focus, closing, sizing and position.** The new window takes focus, and Escape is routed through the shell's escape layers inside it as in the main window. Closing it with the system control closes the dialog through the dialog's own close path; a dialog that may not close yet reopens its window with its state intact. Closing the dialog closes the window. The first size comes from the surface's width token and the owner's height. The host's window-state store remembers each task window's placement under its stable label, as it does the main window's, and restores it only when it fits a display. The native title follows the dialog's title.
- **Admission.** A task window adds no IPC authority. It is never handed the shell token: the token script is attached to the main webview only, and the main document has already consumed the token. No capability names a task window, so it holds no core or plugin permission, and every app command still requires the token. The person session, native client and frontend binding stay those of the main window, because every call is made by the main document. The host's close, destroy and supervision handling for the main window ignores task windows.
- **Testing.** The scenario harness opens task windows as browser popups when its address carries `windows=native`, and Playwright drives them as popup pages. Ownership and owner disabling on macOS and Linux need a check on those hosts.
