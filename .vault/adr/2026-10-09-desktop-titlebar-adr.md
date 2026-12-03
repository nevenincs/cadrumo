---
tags:
  - '#adr'
  - '#desktop-titlebar'
date: '2026-10-09'
modified: '2026-12-03'
body_schema: 'body-v2'
body_hash: 'sha256:d0e4683da05c0691b58c6810fdbf73265a77240a2820f61b58d3c20b2c106c26'
related:
  - "[[2026-10-09-desktop-titlebar-reference]]"
  - "[[2026-10-04-desktop-shell-adr]]"
  - "[[2026-10-05-desktop-design-system-adr]]"
  - "[[2026-10-04-application-sign-in-adr]]"
---

# Desktop title bar | (**status:** `accepted`)

## Problem Statement

The approved header must replace native title chrome and the duplicated Settings account controls without bypassing documentation isolation or the existing account authority.

## Considerations

The supported Tauri window APIs and existing source boundaries are recorded in 2026-10-09-desktop-titlebar-reference. The operator authorized this implementation on 2026-10-09 after approving the existing dev display mockup.

## Considered options

Use supported Tauri native window methods behind token-checked app commands, chosen. Granting core window JavaScript capabilities risks documentation-frame access and conflicts with the existing shell isolation contract. Platform-specific window-manager patches and new plugins are unnecessary.

## Constraints

The shared header owns the application logo/title, active account display and one account dropdown. Settings contains frontend preferences only; retire its Account component and switcher. Sign out appears only in the account dropdown. Profile selection is available only while signed out, from the existing coherent listing, and named login remains the action that changes the product's selected profile. Reuse the existing password and profile-creation dialog; it is a credential form, not a second Settings account surface.

Window commands are a closed typed set behind the per-launch token, operate only on the invoking main window, and call supported Tauri Rust methods. No plugin capability, new native dependency, ambient token or documentation bridge action is added. Close must request normal app shutdown and preserve cleanup refusal. Maximized/fullscreen changes are observed without polling. Dragging excludes interactive account and window controls; double-click toggles maximize. OS resizing, placement and snapping remain native responsibilities.

Windows and Linux remove window decorations. The existing macOS application refusal remains; this work does not broaden platform admission. Existing window-state persistence stays Rust-owned.

## Implementation

### Amendment 2026-10-15: language settings exception

Accepted under the user's explicit shared-language implementation request. The earlier Settings/frontend-preferences sentence remains binding for account placement and other window preferences, with the scoped language exception recorded by the 2026-10-15 amendments to `2026-10-04-desktop-shell-adr` and `2026-10-05-desktop-design-system-adr`: Settings and Cmd+K may change the canonical authenticated profile language through the existing verified host boundary. This grants no account-switching or credential authority to Settings. Evidence: `2026-10-15-language-sync-reference`.

Promote the approved header to product composition, retire the separate visual-study implementation, publish typed window commands and Host window access, and adapt scenario and packaged checks to the authorized account location change. Keep generated localization in its canonical workflow and use existing shared controls and tokens.

### Amendment 2026-10-24: the page answers a close the system raised

Accepted under the owner's standing authorization for the desktop Ledger editor (`2026-10-23-desktop-ledger-editor-adr`): staged ledger changes live only in the window's memory, so a close must not drop them unasked.

The closed window-command set gains:

- two subscription commands, `shell_close_guard_subscribe` and `shell_close_guard_unsubscribe`;
- two actions, `close_now` and `keep_open`.

While the main window's page listens, a close raised by the system (the window's own close button or Alt+F4) is held once and the page is asked. The page answers with `close_now` or `keep_open`.

The guard can never keep the window open against the person:

- a second close while the first is unanswered closes the window;
- a page that cannot be reached is not asked;
- `close_now` closes without asking again.

The commands, like the others, apply only to the invoking main window and carry no profile or runtime authority.

## Rationale

Supported Tauri methods provide native window behavior without custom window-manager patches. One account controller and one header account menu avoid conflicting profile and sign-out surfaces while preserving runtime authentication semantics.

## Consequences

The desktop IPC gains a bounded window-control interface. Browser controls remain unavailable outside a native host. Native acceptance needs platform execution; shared rendering does not prove Linux window-manager behavior. Reconsider if native macOS application admission is implemented or native snapping requirements exceed Tauri's supported behavior.

## Amendment 2026-11-02: fullscreen actions

Accepted under the user's true F11 fullscreen request. The closed main-window action set adds explicit toggle-fullscreen and leave-fullscreen operations through supported Tauri Rust calls. The frontend shares the existing single presentation subscription. Fullscreen does not overwrite docking or normal-window bounds. Invoking-main-window and per-launch token restrictions remain binding. Evidence: `2026-11-02-cadrumo-windowmanager-reference`.

## Amendment 2026-12-03: Settings composition preserves account placement

Accepted under the operator's advance authorization of the unified desktop settings redesign on 2026-12-03. The earlier sentence "Settings contains frontend preferences only" is refined for surface composition: shell presentation preferences remain frontend-owned, while the same Settings destination may embed the already-authorized shared language, exact-reader Agent, component setup and served installation controls under their existing owners. No account switcher or credential authority moves into Settings. The application header remains the one account/profile surface, and About retains its existing view. Task windows use the shared owned-window primitive; this refinement does not widen main-window command authority or change main-window shutdown. Evidence: `native/desktop/frontend/src/components/WindowTitlebar.tsx`, `components/WindowOverlays.tsx`, `components/AgentColumn.tsx`, `shell/useWindowOverlays.ts` and `shell/windowActions.ts`.
