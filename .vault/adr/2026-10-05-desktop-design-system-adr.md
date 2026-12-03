---
tags:
  - '#adr'
  - '#desktop-design-system'
date: '2026-10-05'
modified: '2026-12-03'
body_schema: 'body-v2'
body_hash: 'sha256:0d66efcb56e757f49bdad89ed8b9d91e097e9e42879fe4583e0cbb34dc02572e'
related:
  - "[[2026-10-05-desktop-design-system-reference]]"
  - "[[2026-10-04-desktop-shell-adr]]"
  - "[[2026-10-04-application-sign-in-adr]]"
  - '[[2026-10-15-language-sync-reference]]'
---
# `desktop-design-system` adr: `Desktop shell design system and browser development loop` | (**status:** `accepted`)

## Problem Statement

## Considerations

## Considered options

## Constraints

## Implementation

## Rationale

## Consequences

### Amendment 2026-10-09: account controls move to the application header

Authorized by the operator's approval of the dev-display title bar and instruction to implement it and retire the duplicated Settings profile switcher. The Settings constraint above is replaced for account placement: Settings retains frontend preferences and no account section. The application header owns the one account dropdown, current profile and sign-in state, reusing the canonical account controller and credential dialog. The existing sign-in dialog keeps its labelled profile choice when credentials are needed; it is not a second Settings switcher. Account-related acceptance selectors move from Settings to the header/menu under this explicit authorization. All other stable hooks and design-system ownership constraints stand.

## Context

## Problem Statement

The desktop shell frontend has no component foundation. Each dialog, menu, palette, radio group and tab strip carries its own keyboard and focus code, one stylesheet holds every rule, and the sign-in view is an unstyled form. Its states can be seen only through a test fixture or a packaged run, because the browser host reports every capability unavailable (`2026-10-05-desktop-design-system-reference`).

On 2026-10-05 the user directed that the frontend keep React and Vite, adopt shadcn/ui on the Radix foundation as one centralized design system, gain a Storybook catalogue, and be developed in a browser against deterministic host scenarios, without compiling the desktop package. This record fixes the dependency set, the ownership boundaries of the design system, and the limits of the development-only host. Reversing any of them means rewriting every shell component.

## Considerations

- The shell policy admits only local scripts, styles and fonts. Every candidate runs under it unchanged (`2026-10-05-desktop-design-system-reference`, Content security policy).
- Shell colours are generated from the documentation palette, never copied (`2026-10-04-desktop-shell-adr`, Theme). A nested area can be always dark, so colour roles must resolve on every scheme boundary.
- The shell holds no runtime authority, and sign-in presents only the state the canonical commands report (`2026-10-04-application-sign-in-adr`). A browser stand-in that fabricates host answers must never be mistaken for that evidence, and must never ship.
- The frontend bundle carries no location, origin or environment variable name (`2026-10-04-desktop-shell-adr`, Constraints).
- The packaged acceptance suite drives the window through a fixed set of classes, ids and roles, and treats rail order and settings choice order as contracts (`2026-10-05-desktop-design-system-reference`, Selectors).
- Every package version in the frontend is pinned exactly, and the candidates admit the pinned React 19 and Vite 8 (`2026-10-05-desktop-design-system-reference`, Toolchain compatibility).
- Chrome strings exist only in the canonical locale catalogues, in four languages.

## Considered options

- **shadcn/ui source components on Radix, styled with Tailwind 4, catalogued in Storybook.** Chosen, by the user's direction. Radix supplies tested focus, dismissal and keyboard behaviour; the component source lives in the repository, so tokens and variants stay under one owner; everything is bundled.
- **Keep the hand-rolled components and add only a catalogue.** Rejected: each surface keeps its own focus and keyboard code, which is where the accessibility gaps are.
- **A packaged component library with its own theme engine.** Rejected: a second colour authority beside the generated palette, runtime style injection to audit against the policy, and variants owned outside the repository.
- **shadcn/ui on the Base UI foundation.** Not chosen: the user named Radix, and the official Command component composes with it.
- **Scenario selection inside the production entry, behind a build flag.** Rejected in favour of a separate development entry: an entry the production build never reads cannot leak by a mis-set flag.

## Constraints

**Dependencies.**
- Runtime additions are `radix-ui`, `cmdk`, `lucide-react`, `class-variance-authority`, `clsx`, `tailwind-merge`, `react-day-picker` and `date-fns`. Build-time additions are `tailwindcss`, `@tailwindcss/vite` and `tw-animate-css`. Development-only additions are `storybook`, `@storybook/react-vite` and `@storybook/addon-a11y`. Each is pinned to an exact version in `package.json` and the lockfile.
- Primitives are added from the official shadcn registry and then owned as source under `src/components/ui/`. The shadcn CLI is a tool, not a dependency.
- Nothing loads from a network origin, and the shell policy is not widened for this work.

**Tokens.**
- `src/generated/palette.css` stays the only source of colour values. One theme stylesheet maps it to semantic roles and exposes those roles to Tailwind. No component, story or variant declares a colour value of its own; overlay and shadow alphas are declared once in the theme.
- Roles are declared on every scheme boundary, so an always-dark area resolves its own values.
- Length, type, radius, density, elevation, layer and motion tokens have one declaration each. A component reads a token or a Tailwind utility bound to one, never a literal.
- The terminal ANSI palettes remain a declared exception, because xterm takes literal values.

**Ownership layers.** Dependencies point downward only.
- Tokens: the generated palette, the theme stylesheet and the length tokens.
- Primitives, `src/components/ui/`: generic controls with their variants. They import no product component, no shell module, no IPC type and no string catalogue.
- Product components, `src/components/`: sign-in dialog, command palette, settings, pane headers, rail, account controls, log view. They compose primitives and never declare a control dimension or interaction pattern of their own.
- Composition, `src/App.tsx` and `src/shell/`: layout, the action registry and host interaction.
- Host access stays behind `Host`. Only `tauriHost` imports the Tauri API.

**Icons.** One library, `lucide-react`, bundled as inline SVG, read through one registry module that maps the shell's icon names. A glyph the library lacks is drawn once in that registry. This keeps the bundled inline set of `2026-10-04-desktop-shell-adr`.

**Development scenario host.**
- A third `Host` implementation serves deterministic, synthetic scenarios: signed out, signing in, signed in, wrong password, throttled, runtime unavailable, loading, empty and error.
- It is reachable only from a development entry page that the production build does not take as input. The production bundle contains none of its code, and a check on the built output proves that.
- It is selected explicitly, by opening that entry. The production entry keeps choosing between `tauriHost` and the browser host that fabricates nothing.
- The page labels itself as simulated. A scenario result is design and test evidence only; it is never evidence of authentication, of a native menu, or of any host contract.
- It simulates only what `Host` publishes. A native window action without a host contract is not drawn as if it existed.

**Sign-in presentation.** The sign-in view becomes a dialog in the shell origin, opened whenever the active profile has no live sign-in and the TUI pane would otherwise start. The submission rules of `2026-10-04-application-sign-in-adr` are unchanged: one dedicated submission, no automatic retry, status re-read after any failure, typed refusals shown undiminished, handover to the TUI for locked and recovery cases, hidden where unsupported. By that record's amendment of 2026-10-06 the dialog also names the profile under a label, offers the choice between profiles and is the form that creates one; first run and other profiles hand over to the TUI only where the host offers no profile commands. The password is read from the field once, sent as bytes, cleared from the field and zeroed; it is never stored, logged or placed in component state.

**Settings.** The settings surface keeps the items of `2026-10-04-desktop-shell-adr` and the Account section of the sign-in decision, and gains one item the user approved on 2026-10-05: a display-language choice for this window, following Cadrumo's output language by default. It is a frontend preference that selects among the languages `desktop_environment` reports; it writes no product Settings and reaches no backend.

**Stable hooks.** The classes, ids, roles and orders listed under Selectors in `2026-10-05-desktop-design-system-reference` are kept on the redesigned components. A redesign does not edit a packaged assertion to pass.

**Catalogue.** Storybook renders the application's own components, theme and generated strings. Its static output goes under the build directory and is never packaged. The full application remains the composition preview.

## Implementation

We will rebuild the shell's presentation on shadcn/ui primitives over Radix, styled through Tailwind 4 with one theme stylesheet bound to the generated documentation palette, and develop it in a browser against a development-only scenario host and a Storybook catalogue.

- A bootstrap documented beside the frontend configures the standalone desktop project and runs the existing generators, which is everything `npm run dev` needs.
- A development entry page mounts the same `App` with the scenario host and a scenario switcher.
- The theme stylesheet replaces the role mapping in `styles.css`; `tokens.css` stays the length authority and is exposed to Tailwind.
- The palette is built on the official Command component, settings on Popover with radio groups, sign-in on Dialog, tooltips on Tooltip, the browser menu stand-in on the same menu styling, panel tabs on Tabs.

These are *hypotheses* within the constraints: the exact primitive list, file names, the form of the scenario switcher, the story layout, and whether the split and panel separators stay hand-written or move to a library.

## Rationale

Radix removes the per-component focus and keyboard code that the shell cannot verify surface by surface, and shadcn keeps the component source and its variants in the repository, so the generated palette remains the single colour authority. Tailwind is what those components are written in; centralizing its theme in one stylesheet is what keeps it from becoming a second token system.

A separate development entry makes the scenario host structurally absent from the product instead of conditionally absent, which matters because it fabricates sign-in answers. Keeping the packaged suite's hooks stable lets the redesign proceed without touching acceptance evidence it does not own.

## Consequences

**Benefits.**
- Every major interface state can be reproduced and refined in a browser without compiling the desktop package.
- One place defines tokens and variants; a new surface composes existing controls.
- Focus trapping, restoration, dismissal and keyboard operation come from one tested foundation.

**Accepted costs.**
- Eleven bundled packages and three development packages to keep current.
- Stable hooks constrain markup: some classes stay only because acceptance reads them.
- Radix renders overlays in a portal on the document body, so an overlay takes the root scheme, not the scheme of the area that opened it.
- A browser scenario proves presentation and interaction, not the host. Native menus, WebView2 focus behaviour, the real sign-in command and window state still need focused checks in the Tauri window.

**Reconsider if:**
- the shell policy must drop `'unsafe-inline'` styles, which Radix positioning relies on
- the sign-in view moves to a dedicated window, as `2026-10-04-application-sign-in-adr` anticipates
- the documentation palette stops being the colour authority

Acceptance (user, 2026-10-05: the frontend design handover brief, confirmed the same day by the stated goal of a complete design system on React, shadcn, Tailwind 4, Radix and Storybook 10) authorizes the direction and does not mean any part of it is implemented.

### Amendment 2026-10-06: the rail gains a shortcuts group, and its order

Authorized by the user on 2026-10-06, who asked for the side rail to read: search; a separator; the window's toggles; a separator; new shortcut elements; a separator; the bottom panel's toggles.

The first rail group's order becomes search, docs home, TUI, then the shortcuts group, then console, Python and logs; settings stays alone in the last group. Search and docs home keep the first two positions, which are the only positions the packaged acceptance suite reaches by index (`native/desktop/tests/packaged/docs-ui.mjs:22`, `:102`), so no packaged assertion changes. The shortcuts group opens with one element that needs nothing from the host beyond `open_external`: the tax agency's electronic office, whose address is the product's own constant and is held to it by a test. Further shortcuts that need data or actions the host does not offer today (notifications, the profile's Drive folder, sync counts, the filing calendar) are not part of this amendment: each needs its own decision on how the shell may read profile data.

The stable-hooks commitment is otherwise unchanged.

### Amendment 2026-10-15: shared application language

Accepted under the user's explicit request to implement language dropdowns in the left Settings popup and Cmd+K palette and synchronize changes across documentation, TUI, CLI and desktop. For language alone, this replaces the Settings constraint that the choice is window-local and never reaches a backend. The canonical persisted value remains the authenticated profile fact `preferences.output_language`; the desktop uses narrow verified read/write/observation commands and no second persisted preference. Signed-out choices remain transient. Explicit CLI invocation overrides remain local to that invocation.

Settings and the palette reuse the existing select and styling. Supported language options do not depend on bundled documentation. Documentation uses the existing origin-checked bridge to request a change; host observations update the shared frontend controller and mounted TUI views while preserving staged work. All other settings, dependency, catalog and token ownership constraints remain unchanged. Evidence: `2026-10-15-language-sync-reference`.

### Amendment 2026-10-09: one bottom-panel rail toggle

Authorized by the user's sidebar simplification request. The 2026-10-06 rail-order amendment is refined: after the shortcuts group, one bottom-panel toggle replaces the Console, Python and Logs rail buttons. Search and documentation home retain their first two positions, Settings remains in the last group, and the panel retains its three tabs and action-registry shortcuts. The log error badge moves to the single toggle; the Messages notification badge stays unchanged. The original ruling started the panel collapsed on every launch. That clause is superseded by the desktop-shell 2026-10-21 amendment: the panel now restores its saved visibility, tab and size. This authorizes the corresponding browser presentation selectors and rail-count assertions to follow the new visible controls; packaged assertions that address Search and Docs home by position stay unchanged. Shared primitives, token ownership and native host boundaries remain binding.

### Component setup surfaces

Settings carries one backend-reaching provisioning section, built from the existing primitives (`2026-10-18-dependency-provisioning-unified-setup-adr` D10). The provisioning panel, its per-element progress bars, the first-run and blocked-feature prompts, and the spinner overlay on the rail's Settings button compose existing primitives. A progress primitive may be added from the official registry on the already-bundled `radix-ui`, with no new runtime dependency. The development scenario host gains synthetic setup scenarios for every state, failure category and phase, labelled as simulated like the others. Rail order, stable hooks and the single colour authority are unchanged.

### Amendment 2026-10-21: saved views and single pane headings

Authorized by the user's design-polish request to remove repeated page titles, keep the TUI out of the default view, persist page view choices, and remember the selected log-level mode. The shell layout store is the single presentation preference owner. It restores the selected page, pane visibility and maximization, panel visibility/tab/size, calendar face and profile section/filter/disclosure choices, alongside existing appearance, arrangement and zoom preferences. The selected minimum log level overrides the host default until reset; resetting filters restores the host default. Fresh layouts open Profile and the agent where supported with the TUI closed. Existing saved TUI visibility remains an explicit saved arrangement.

This replaces the 2026-10-09 always-collapsed panel startup clause only; the single panel toggle, notifications and mounted-session retention still apply. The canonical pane header owns the visible page title and maximize control; page content supplies its own actions without repeating them. Profile navigation offers one section selector at each size. Search text, drafts, taxpayer values, log records, authentication and transient dialogs are not presentation settings and are not persisted here. Stored preferences are validated and tolerate unavailable storage. No runtime or host authority changes. Evidence: `native/desktop/frontend/src/shell/layout.ts`, `src/App.tsx`, `src/components/profile/UserProfilePage.tsx`, and `src/components/FilingCalendar.tsx`.

### Amendment 2026-10-31: standard data entry

Accepted by the user on 2026-10-31.

- **Declared kinds.** Every entry field declares one kind from one closed union: text, notes, date, year, money, decimal, integer, percent, tax id, IBAN, BIC, country, currency or choice (`native/desktop/frontend/src/shared/fieldKind.ts:2`). `TypedField` switches on it (`native/desktop/frontend/src/components/editors/TypedField.tsx:67`). A kind with no editor gets none and never a generic text box; the Modelo form leaves such a box read-only (`native/desktop/frontend/src/components/modelo/form/entryField.ts:50`).
- **Editor set.** `native/desktop/frontend/src/components/editors/` holds one editor per kind, the shared text control `EntryInput.tsx`, the dispatch `TypedField.tsx` and the per-kind check `fieldCheck.ts`. No surface builds its own entry control. The ledger grid keeps its own shell, `TypedEditor` in `native/desktop/frontend/src/components/ledger/editing/CellEditor.tsx:115`, around `TypedField` (`:226`); its choice cells use a combobox, `ChoiceEditor` (`:389`), and not `TypedField`.
- **Editor contract.** An editor shows text in the window's language and holds canonical text: an ISO day, or a plain decimal. Text it cannot read stays as typed, so the host's refusal fires. Editors draw no error; the host shows it through `FieldError`. Checks stop at well-formedness, as the 2026-10-27 amendment of `2026-10-04-desktop-shell-adr` requires. Two checks in the window go beyond that and are named in the amendment of that record dated 2026-10-31: IBAN mod-97 and the two-way-decimal check behind `heldDecimal`.
- **Percentages.** A percent editor takes a required unit, fraction or points, with no default (`native/desktop/frontend/src/shared/fieldKind.ts:27`). The person always types points. The unit is the field's contract and is not inferred. In `lexeme` mode the text goes as typed and the backend applies the unit.
- **No float on money.** Money, decimal and percent values never pass through a JavaScript `number`, `Number()` or `parseFloat`. Counts and sizes may.
- **One formatter module.** `native/desktop/frontend/src/shared/numbers.ts` formats money, decimals, percentages and counts. `native/desktop/frontend/src/shared/dateFormats.ts` formats dates. No other module builds an `Intl.NumberFormat` or `Intl.DateTimeFormat`. These modules, all under `native/desktop/frontend/src/`, still build their own and move to the two above: `components/agent/files.ts`, `components/agent/SkillDialog.tsx`, `shell/agentViews.ts`, `shell/localModelLanes.ts`, `components/ledger/transfer/transferWords.ts`, `components/ledger/ledgerWords.ts`, `components/ledger/movements/ReadinessStrip.tsx`, `components/ledger/movements/MovementsSection.tsx` and `components/ledger/setup/HealthSection.tsx`.
- **Placement.** Editors are product components: they read the string catalogue and the shell's entry grammar, so they stay out of `native/desktop/frontend/src/components/ui/`. That directory holds `textarea.tsx`, `radio.tsx` (`RadioGroup` and `RadioGroupItem`; the registry item is named radio-group) and `calendar.tsx`. They take props only and import no catalogue. Textarea and radio add no dependency beyond `radix-ui`.
- **Calendar.** `native/desktop/frontend/src/components/ui/calendar.tsx` is the Calendar from the official shadcn registry. `react-day-picker` 10.0.2 and `date-fns` 4.4.0 join the runtime dependencies, each pinned to an exact version in `package.json` and the lockfile, and those are the installed versions. Only this primitive imports them. Its value is an ISO day, converted at its edge through `native/desktop/frontend/src/shared/dates.ts`. Caption, month and weekday words come from `native/desktop/frontend/src/shared/dateFormats.ts` through the library's formatters. The library is also given its own `en`, `es`, `ca` and `hu` locale data (`calendar.tsx:1-4`, `:19`, `:122`).
- **Codes.** Country and currency are typed codes (`CountryEditor.tsx`, `CurrencyEditor.tsx`). `Intl.DisplayNames` supplies their names (`native/desktop/frontend/src/shared/codeNames.ts:11`). No list of countries or currencies is served yet, so none is offered, and an editor takes a typed code until one is. Callers may pass suggestions, and the ledger passes the codes already present in its held rows (`native/desktop/frontend/src/components/ledger/suggestions/ledgerSuggestions.ts:205`).
- **Suggestion seam.** `SuggestionProps` in `native/desktop/frontend/src/components/editors/editorProps.ts:23` is the one way an editor offers values, drawn by `EntryInput.tsx:98`. A secret field is never offered suggestions (`CodeEditor.tsx:42`). IBAN and BIC take none. Bank name has no suggestion kind.
- **Setup fields.** Bank name, address and city on the setup page are plain `TextEditor`s and are not masked. Only IBAN, BIC and the bank country carry `secret` (`native/desktop/frontend/src/components/ledger/setup/AccountsPane.tsx:542`, `:556`, `:565-600`, `:613`).
- **Number entry and language.** Reading typed numbers follows `2026-10-04-desktop-shell-adr`. Staged values stay in memory.

File names and the editor props are hypotheses within these commitments.

### Amendment 2026-12-02: no TUI pane

Basis: Constraint 7 of `2026-12-01-desktop-tui-decoupling-adr`, accepted by the operator on 2026-12-01 on the ruling that the TUI is internal and never triggers from the desktop. Applied by Step `S06` of `2026-12-01-desktop-tui-decoupling-plan`.

- "Opened whenever the active profile has no live sign-in and the TUI pane would otherwise start" now reads "opened whenever the active profile has no live sign-in".
- The rail order drops the TUI item: search, docs home, the shortcuts group, the bottom-panel toggle, then settings alone in the last group.

### Amendment 2026-12-03: unified settings presentation and typography

Accepted on the operator's 2026-12-03 advance authorization for complete implementation and verification of the unified desktop settings redesign. The original implementation's Popover choice was a hypothesis; Settings now composes the shared Dialog task surface, with one sidebar search, one selected main pane and visible Preferences/Advanced groups. Existing controls, offered choice order and acceptance hooks survive where their controls survive. Browser and Storybook use the same production composition and the dialog's in-place fallback; owned-window behavior needs separate native evidence.

The earlier Settings/frontend-only wording applies to locally persisted presentation preferences, not to the location of already-authorized language, Agent, setup or installation content. Those controls keep their existing controllers and authority; the shell and titlebar amendments of this date reconcile that placement. Required sections are Appearance, Language, Terminals, Workspace and eligible Agent; Advanced offers Component setup and Installation only where their capabilities exist. Accounts remain in the application header. Item search uses localized, currently offered public labels and actions; it never includes entered values, filenames, secrets, raw refusal codes or translation identifiers. A result reveals its row and focuses it, without executing the action. Pending and unreadable groups remain distinguishable from an empty result set.

Application typography extends the existing validated shell preference store. Family choices, in order, are default, system UI, the generated heading stack and the generated monospace stack. Default keeps the designed body/heading pairing; an explicit choice covers interface body, controls and headings while semantic code/identifier/secret text keeps its monospace role. Size choices are 100%, 112.5%, 125% and 150% of the user's default root size, formatted by the existing locale formatter. Generated palette/font values, bundled font assets, rem tokens, terminal canvas metrics and document typography retain their owners. No new dependency, font download or parallel catalogue is added.

The real Settings stories replace the old popover and duplicate wrapper compositions after their unique scenarios have moved. Independently reused provider, access, task, setup and model-picker components keep focused stories. Evidence: `native/desktop/frontend/src/styles/{tokens,theme,base,fonts}.css`, `src/components/Settings.stories.tsx`, `src/components/LanguageSelect.tsx`, `src/components/agent/AgentSettingsPanel.tsx`, `src/shell/layout.ts`, `src/shell/useWindowAppearance.ts` and the existing scenario suites. New copy and search aliases follow canonical catalogue ownership in en/es/ca/hu; visible text and accessible names never expose dotted keys.

## Amendment 2026-12-03: Follow system is the default appearance

The operator corrected the settings preview in this session: Follow docs was intended to mean Follow system. This explicit correction supersedes the earlier documentation-following appearance choice, including the appearance bullet in the shell implementation and any inherited selector wording. The stored follow token now resolves directly from the operating system light/dark preference, observes later system changes and does not take the documentation's selected theme as shell authority. Existing explicit light and dark choices, choice order, generated palette ownership and terminal colour preference keep their behavior. Existing follow records use the corrected system meaning without a new persisted schema. Required en/es/ca/hu copy uses the new canonical follow_system key; retired follow_docs wording is removed from active controls and declarations. Evidence: the operator's preview correction and the prior implementation in native/desktop/frontend/src/shell/useWindowAppearance.ts, which resolved follow from docsTheme.
