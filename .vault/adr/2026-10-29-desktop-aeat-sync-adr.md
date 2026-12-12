---
tags:
  - '#adr'
  - '#desktop-aeat-sync'
date: '2026-10-29'
modified: '2026-12-12'
body_schema: 'body-v2'
body_hash: 'sha256:5b7b3343e5ac6fe09c11a6c96d4ca81fb05a3273ca03e0219043afdfdcb3f26f'
related:
  - "[[2026-10-06-desktop-shell-capabilities-shell-profile-reads-adr]]"
  - "[[2026-10-04-desktop-shell-adr]]"
  - "[[2026-08-08-sync-control-surface-adr]]"
  - "[[2026-10-27-sede-browser-adr]]"
  - "[[2026-10-24-rust-component-provisioning-adr]]"
  - "[[2026-10-18-dependency-provisioning-unified-setup-adr]]"
  - "[[2026-10-04-application-sign-in-adr]]"
  - "[[2026-08-08-synced-history-consumption-adr]]"
  - "[[2026-10-03-aeat-live-write-guard-adr]]"
  - "[[2026-06-04-live-auth-decomposition-adr]]"
  - '[[2026-10-29-desktop-aeat-sync-reference]]'
  - '[[2026-12-12-local-read-latency-adr]]'
---
# `desktop-aeat-sync` adr: `AEAT sync page: backend area status read and host-run area queue` | (**status:** `accepted`)

Accepted by the owner on 2026-10-29 ("approved"), after ruling the open questions recorded under Owner rulings.

## Problem Statement

The register element `aeat-sync` (`src/cadrumo_client/contracts/navigation.toml:107`) has no window view in `native/desktop/frontend/src/shell/navigation/windowViews.ts`, so it resolves as not implemented. The person needs one page that shows, for census, filed declarations, notifications, VAT balance carried forward (IVA wallet), Borrador 100 and identity checks, whether each was never brought, is up to date as of a date, may be out of date, or could not be checked; one "Update from AEAT" action that brings every area and a per-area Update that brings one, each with live progress and stop, and distinct outcomes and results. Reads only; nothing is submitted.

No product read answers the overview cheaply. `workbench.generation` carries the AEAT sync projection (`src/cadrumo/application/aeat_sync/workspace_reader.py:627`, called only from `src/cadrumo/application/workbench_generation_reader.py:925`) but is human-only, regenerates the whole workbench and leaves notifications never captured, census always available and staleness uncomputed. The census capture time has no public read outside it (`src/cadrumo/application/user_profile/censal_readback.py:23`). `live.verify.latest` needs a tax number the window must not hold. The host may submit only named, fixed reads (`2026-10-06-desktop-shell-capabilities-shell-profile-reads-adr`) and the window holds no domain data or logic (`2026-10-04-desktop-shell-adr`, amendment 2026-10-27).

## Considerations

- Staleness ("may be out of date") is a judgement about tax-relevant data, so it belongs to the backend and is served to every frontend (`2026-10-04-desktop-shell-adr`, amendment 2026-10-27).
- Never captured, stale, unknown and empty stay distinct; an unknown is never drawn as zero (`2026-10-06-desktop-shell-capabilities-shell-profile-reads-adr`).
- Every live capture declares cancellation `unsupported` and no interaction kinds in `src/cadrumo/_data/operations/contract_manifest.json`; only `user-profile.censo-review` and `live.sede.view` are cooperative.
- The relay has no progress stream; the runtime observation carries an event cursor the host does not read yet (`native/desktop/src-tauri/src/shell/relay.rs:244`); filed captures emit typed progress events (`src/cadrumo/application/live/filed_history_events.py`).
- Capture records go to the encrypted profile store; `output_root` only roots report paths and the CLI defaults it from settings (`src/cadrumo/entrypoints/cli/app_live_commands.py:312`, `src/cadrumo/application/live/filed_history_operation.py:115`).
- The desktop reads component rows before a feature that needs one (`2026-10-18-dependency-provisioning-unified-setup-adr` D8, `2026-10-24-rust-component-provisioning-adr` constraint 13).
- The Sede view shares session custody and cannot open at an address (`2026-10-27-sede-browser-adr`).
- Pulled facts are evidence, not calculation inputs (`2026-08-08-synced-history-consumption-adr`); Cadrumo never submits (`2026-10-03-aeat-live-write-guard-adr`).

## Considered options

- **Reuse `workbench.generation`.** Rejected: whole-workbench cost on every page open, human-only, and it still lacks notifications, IVA wallet, Borrador, identity checks and staleness.
- **Compose existing latest reads in the host and judge staleness there.** Rejected: census time has no read, identity checks need the tax number, and the staleness rule and area grouping would be domain logic outside the backend, unavailable to the CLI and TUI.
- **One new registered read, `live.sync.status`, built on the existing AEAT sync reader.** Kept: one cheap, no-network, no-effect projection that every frontend can use and that `workbench.generation` keeps consuming.
- **One composite capture operation for the whole run.** Rejected: a new costly backend workflow duplicating per-area operations; a host queue over existing operations gives stop points and resume.
- **Run `live.filed-history.pull` for "everything".** Rejected for the window: it bundles IVA wallet and notification stages into one uncancellable run with no year-level stop point; the window uses the discover leaf plus per-year bulk capture.

## Constraints

- The window shows only served values remapped to wording. No operation id, snapshot id, path, tax number of a third party or error code reaches it; codes stay in the host, which maps them to closed outcome and reason values.
- Every operation used is a read of AEAT or a local read. No submission path is added.
- The host submits only a closed list of definition ids, a Rust constant checked by test against the contract manifest; adding an id amends this record.
- Outcome `unknown` is never retried automatically. A failed item is retried only by an explicit person action; an unknown item only after the person is told it may already have been brought.
- Provisioning happens only through the native setup engine; Python probes no component.
- Census review reuses the existing host session (`profile_censo_*`, `native/desktop/src-tauri/src/shell/user_profile/censo.rs`) and the existing review band (`native/desktop/frontend/src/components/profile/ProfileSync.tsx`, `native/desktop/frontend/src/shell/profileCenso.ts`); it is not reimplemented. That one census flow is reachable from four entries: a global command palette action available on every page, the user profile page, the Modelo page and the AEAT sync page's census area.
- Amends `2026-10-06-desktop-shell-capabilities-shell-profile-reads-adr` (AEAT sync views), `2026-10-04-desktop-shell-adr` (AEAT sync run family, census entries and the census band's last capture time) and `2026-08-08-sync-control-surface-adr` (stop between items, desktop progress and last-sync provenance for every AEAT area); each amendment is part of its record's body, dated 2026-10-29. `2026-10-27-sede-browser-adr` is unchanged: opening a notification in the Sede view opens the panel at its own start page.

## Implementation

We will add one backend read and a host-run area queue, and build the page on them.

**Backend (the only Python).**

- `live.sync.status`: registered read, no effect, no network, all frontends. It extends `read_local_aeat_sync_workspace_projection` with IVA wallet, Borrador 100 and identity-check sources and composes only the stores it needs: latest censal observation, filed observations and their sync-run record, latest notification snapshot, IVA wallet history (the stored Modelo 303 filed observations `live.iva-wallet.history-capture` writes, and any stored wallet observation), latest active Borrador, and the latest verify observation for the profile's own tax number resolved in the worker. Per area it returns a closed state (`never_brought`, `current`, `possibly_stale`, `unavailable`), the last successful capture instant, the last attempt and its outcome where a sync-run record exists, and product-given counts (unread notifications; filed periods matched, AEAT-only, local-only, differing). Once filed declarations have a stored register capture, it also serves one row per declaration either side knows: modelo, filing year and period (none for an annual form), the local record (none, draft or marked filed, with its date), the AEAT observation (shown, with the capture date, or not shown), the receipt (confirmed only for a verified justificante), and the match group (matches the local records, new at AEAT, only in the local records, or differs with what differs). The rows come from the same calendar evidence join (`project_calendar_aeat_filing_evidence`), the local filing records and the open work units; the backend owns the classification, the local record, AEAT observation and confirmed receipt stay three separate facts, and the counts are the rows' group sizes. A draft is an open work unit with no filing record for that declaration and never makes a row on its own. Today the one difference the stored captures establish is the status: the register shows the declaration inactive, of unknown state or with conflicting submissions. It also serves the supported filing years, which the IVA wallet capture reads over and the host offers for the Borrador import. The staleness horizon per area is backend-owned data with these defaults, ruled by the owner on 2026-10-29: notifications 7 days, IVA wallet 30 days, census, filed declarations and identity checks 90 days. An area becomes `possibly_stale` once its last successful capture is older than its horizon.
- `output_root` becomes optional on `live.filed-capture.bulk`, `live.filed-history.pull` and `live.iva-wallet.history-capture`; the worker defaults it to the setting the CLI uses today, and the CLI drops its own default.
- `nif` becomes optional on `live.verify.nif-iva` and `live.verify.tgvi`; omitted, the worker checks the profile's own taxpayer number.
- Live captures report an ended AEAT session as a distinct typed refusal detail, separate from navigation failures and the unread-notification guard.

**Host (`native/desktop/src-tauri/src/shell/aeat_sync/`).** Named commands only: `aeat_sync_status` (the served areas, plus the Borrador filing years: the supported filing years `live.sync.status` serves, or, where it serves none, the six calendar years ending with the last one); `aeat_sync_prepare` (the browser row from the setup engine and AEAT access readiness through the local read `auth.local-read`, kind `sync_readiness`, the same read the census flow uses); `aeat_sync_sign_in` (`auth.session.acquire` with the profile's configured method, reusing a valid session, including one made in the Sede view); `aeat_sync_start` (the areas only: "Update from AEAT" names every area, an area's Update names that area; every area reads every year the backend serves); `aeat_sync_progress`; `aeat_sync_observe` and `aeat_sync_unobserve` (a `Channel<()>` cue held as the profile and census cues are); `aeat_sync_stop`; `aeat_sync_resume`; `aeat_sync_retry` (one area or item, person-initiated); `aeat_sync_results`; `aeat_sync_notifications` (rows with read state, without ids, through the profile views' own notifications read); and `aeat_sync_borrador_pick` and `aeat_sync_borrador_import` (a native file token to `live.borrador.100.import`, for a year the host offered). Every submission, including the Borrador import and the notification read, takes the profile host's serial lock. The run lives in `ProfileHost` beside `censo`, survives page navigation, and is discarded on sign-out, profile change and window close. A start checks and replaces the held run under one hold of its lock: while the session's run still moves or its driver still follows it, a start reattaches to it; a run it replaces is ended with its driver.

**Run model.** Areas run in a fixed order: census, identity checks, notifications, IVA wallet, filed declarations. Each area is one or more items. Filed declarations are `live.filed-discover`, then one `live.filed-capture.bulk` per year it found, for the forms it found in that year. IVA wallet is `live.iva-wallet.history-capture` over the supported filing years `live.sync.status` serves. Census starts the existing census session; once it reaches review the queue moves on and the review waits in the results. Stop lets the in-flight item settle and starts nothing further; untouched items show as not started. A wait has no limit of its own and keeps the item running; only a lost reply, an `unknown` effect or a host restart makes it unknown. Progress is item-level: the host follows each item's terminal projection only and does not read the operation's observation events, so progress within a year is not shown. There is no dry run: every read keeps what it reads.

**Outcomes.** Each item settles to `brought`, `nothing_found`, `failed` (with the product's reason) or `unknown`; an area takes the worst of its items, and brought-with-failures is shown as such. Outcome classification is host-side: the host maps each admitted operation's terminal state, effect and typed count fields through one closed table tested against the manifest; the live results gain no shared outcome field. The host serves each area's outcome in the progress and results replies, so the window only renders it. An identity check whose verdict is unknown got no answer: it is failed (unavailable), not brought. A session-ended refusal whose effect is `none` pauses the run at that item; after sign-in the run resumes from the first item not brought. A session-ended refusal with any other effect may have kept part of the item, so the item is `unknown` like any other unconfirmed effect; a resume never re-runs an unknown item.

**Interruptions.** There is no sign-in step and no selection screen. Before a run the window reads the browser row and AEAT access readiness and signs in, reusing a valid session; nothing is shown unless something blocks. Only then does a screen interrupt: a missing, stale, failed or blocked browser shows the component's sentence and runs the setup engine inline (`desktop_setup_start` for `browser`), resuming when the row is ready; missing AEAT access opens the existing access editor (`profile/aeat-access`); Cl@ve móvil shows a waiting-for-approval state while acquisition runs; and an AEAT session that ended mid-run asks the person to sign in again before resuming.

**Results.** Census: the shared review band. Filed declarations: the per-declaration rows from `live.sync.status`, served by `aeat_sync_results` and grouped by match group. Notifications: rows with read state, a legal-receipt warning that opening an unread notification at AEAT may count as receiving it, and an action that opens the Sede view at its own start page, with no deep link; this page fetches no notification document. Borrador 100 is updated only by importing a PDF for a filing year the host offers, and "Update from AEAT" never includes it.

**Owner rulings, 2026-10-29.** The four backend changes above are accepted in scope. Stop takes effect after the current step; no cooperative cancel is added. Staleness defaults, census entries, host-side outcome classification, the Sede start-page action and Borrador handling are as stated in this record. In a later ruling the same day, `live.sync.status` serves the per-declaration filed rows, with no AEAT contact and backend-owned classification, and `auth.local-read` joins the host's closed admitted list so the preflight reads AEAT access readiness. The owner also ruled that the page has no sign-in step, no selection screen and no dry run: "Update from AEAT" runs every area except the Borrador import, an area's Update runs that area, and a screen interrupts only when something blocks.

**Verified hypotheses, 2026-10-29.** The census session can await review while other areas run. While it waits it holds no AEAT acquisition lock, browser or profile write lock: its conflict lease is keyed on its own definition and subject (`src/cadrumo/application/operations/persistence/leases.py:23`), its browser closes before the review is published (`src/cadrumo/application/user_profile/censal_operation.py:520`), the profile write lock is taken only at apply (`censal_operation.py:623`), and the host's `profile_censo_start` releases its serial lock once submitted (`native/desktop/src-tauri/src/shell/user_profile/censo.rs:264`). The AEAT acquisition lock is held only while a session is being acquired and refuses a concurrent acquirer at once (`src/cadrumo/application/auth/acquisition_lock.py:288`), so the window signs in before the run starts and the run takes its items one at a time. `live.filed-discover` yields a flat list of (modelo, ejercicio) pairs that may differ by year (`src/cadrumo/application/live/filed_read_operation.py:144`). `live.filed-capture.bulk` takes a year range and an optional modelo list and captures their Cartesian product (`src/cadrumo/application/live/filed_bulk_capture_operation.py:49`, `src/cadrumo/application/live/filed_data_capture.py:909`), so each per-year item submits `year_from` and `year_to` equal to that year and `modelos` set to the forms discovered for that year; the discover result is never passed as one multi-year range.

## Rationale

The status read is the smallest backend addition that removes domain judgement from the window and serves the same answer to the CLI and TUI, while reusing the reader `workbench.generation` already trusts. A host queue over existing per-area operations gives stop and resume points without a new uncancellable backend workflow, and per-year filed items make stop, progress and resume meaningful. Each other backend change removes a value the window must not hold: a path, a tax number, or a message to parse.

## Consequences

- The page can say "may be out of date" with the backend's reason, and the census band can show its last capture time.
- Stop takes effect after the current step: an in-flight AEAT request finishes first. Adding cooperative cancel to the live captures would need a new decision.
- Borrador 100 has no capture operation; its area is updated by importing a downloaded PDF and is not part of "Update from AEAT".
- Four contract changes to existing operations require manifest regeneration and CLI parity checks.

## Amendment 2026-11-29: full pull capability, parity and reviewable one-way sync

Basis: operator ruling 2026-11-29, given to the FILING-SMOKE session on the AEAT-SYNC verified matrix (issue FS-005), and
approved by the operator in the AEAT-SYNC session the same day ("do not stifle my request. the work is available"). (1) Justificantes and all remote AEAT data must be pullable: every live read the
backend has is admitted to the desktop and no family is left command-line only. (2) CLI and desktop offer the same sync
capability, defined by the backend operations, not by per-surface lists. (3) Synchronisation is one way, AEAT to local
Cadrumo; nothing is sent to AEAT. (4) The operator decides what is synced and, for what was fetched, what is accepted,
rejected, overwritten or kept, and reviews every proposal before it changes local records.

This amendment reverses four earlier rulings of this record: the rejection of `live.filed-history.pull` for the window;
"this page fetches no notification document"; "no selection screen"; and "there is no dry run: every read keeps what it
reads". Borrador 100 is unchanged: the backend has no live read of it (separate issue, separate decision).

Admission. The host's admitted list stays a closed Rust constant tested against the contract manifest, but its membership
rule changes from case-by-case to complete: every registered operation that reads AEAT, and every local read that renders
what those operations stored, is admitted. A manifest-driven test fails when a live read exists that the host does not
admit or that has no CLI command, so parity is enforced from the operations, not from either surface's list. Today that
adds `live.filed-capture.single`, `live.filed-capture.source`, `live.filed-list`, `live.filed-history.pull`,
`live.expedientes.capture.single/.bulk`, `live.justificante.capture`, `live.notifications.document.capture`,
`live.iva-wallet.capture`, `live.iva-wallet.evidence-capture`, and the local reads `live.expedientes.list/show/latest`,
`live.justificante.list/show`, `live.notifications.list/show`, `live.notifications.document.view/history`,
`live.iva-wallet.history`, `live.verify.list/view/latest`. Submission paths stay excluded by the existing access gate. The
TUI follows only while it exists; it is being removed.

Selection. Before a run the person chooses families, years, modelos and periods from a scope the backend serves (years
from the support envelope, modelos and periods from discovery and the registry, the IVA wallet target period from a
backend rule); the window computes none of them. "Update from AEAT" with no choice keeps today's full default.
`live.filed-history.pull` is offered as the one-step whole-history alternative, uncancellable, with partial outcome; the
per-item queue remains the default because it has stop points. Notification documents are fetched only for notifications
AEAT already shows as read; the backend refuses an unread one before any request, so a pull never counts as receiving a
notification. An identity check AEAT does not serve for the profile's sign-in method (NIF-IVA without a certificate) is
served as unavailable for that reason and skipped, not run and failed.

Review. Fetched observations become a reviewable proposal against current local state (new, identical, differs,
conflicts with a local value) before they change canonical local facts. For each item the person accepts, rejects,
overwrites local or keeps local; the decision is recorded, and the fetched evidence (hash, source, time) is kept either
way. The mechanism is one shared backend mechanism for every family, decided in its own record after a design reviewed by
FILING-SMOKE; it builds on the census prepare/preview/review pattern, the captures' dry runs and the registered-operation
review interaction. Until it lands, an admitted capture keeps its current semantics, and the lane's matrix lists every
capture that writes straight to local custody without review.

AEAT sign-in from the agent (issue FS-019, operator ruling 2026-11-29: "User signing in cadrumo means the session is
available. The AEAT configuration and signing is the user's own and authenticates AEAT. It isn't a separate signing.
Agents isn't even available unless the user has signed in to a profile in Cadrumo."). The person's Cadrumo sign-in is
the authority; the agent exists only inside it. The profile's AEAT access and AEAT session are the person's own, acquired
with the person's configured method, and acquiring that session is not an authentication of the agent. The agent may
therefore start AEAT session acquisition (`auth.session.acquire`) inside the signed-in profile, and every frontend shows
its progress; a Cl@ve Movil approval still happens on the person's phone. Secrets stay out of the agent's path: the agent
never reads or supplies a password, numero de soporte or certificate passphrase, so `auth.credential.save` and the entry
of those facts stay in the person's protected access editor. The `auth.local-read` setup handoff names the next step
from backend facts: the access editor (`profile/aeat-access`) while a sign-in requirement is missing, AEAT sign-in once
access is complete but the profile holds no valid AEAT session (read locally, without contacting AEAT), nothing once a
valid session exists. This amends the ruling "the page has no sign-in step" only so far as the page and the agent may
start a sign-in without a run.

Outcomes. Each item and area settles to a closed set served by the host from its outcome table: brought, partial,
nothing found, refused, unavailable, failed (with reason) and unknown. Unknown is still never retried automatically.

Unchanged: reads only; no operation id, path, third-party tax number, certificate or snapshot identifier, or error code
reaches the window; the host keeps notification and declaration identifiers to address per-row requests; all sync logic,
staleness, scope and classification stay in the backend.

## Amendment 2026-12-12: reads leave the serial lock

Accepted under the operator's 2026-12-12 requirement that every desktop read of local data completes under 0.5 s uncached (`2026-12-12-local-read-latency-adr`); this change implements it. The Host paragraph's "Every submission, including the Borrador import and the notification read, takes the profile host's serial lock" now reads: every submission takes the profile host's lock while it is submitted; a read without effect (`live.sync.status`, the notification rows) then follows its settlement outside the lock, while a mutation, including the Borrador import and every queue item, holds it until it settles. A read not settled within the relay's limit is cancelled where its runtime can cancel it. The status and notification reads the page repeats on each observe cue are single-flight per session: callers arriving while one runs share one read begun after they asked, and nothing is kept between bursts. The queue's one-item-at-a-time order and the census prepare-then-start single hold are unchanged. Every other ruling of this record stands.
