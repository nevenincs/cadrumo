---
tags:
  - '#adr'
  - '#local-read-latency'
date: '2026-12-12'
modified: '2026-12-24'
body_schema: 'body-v2'
body_hash: 'sha256:c8f016e3d7b021ed8e9b34387424f7c1b2d59fe9eb09c668ebbdb34e213b4419'
related:
  - "[[2026-07-05-ledger-latency-budget-adr]]"
  - "[[2026-10-22-ledger-tui-doors-authenticated-stored-reads-adr]]"
  - "[[2026-10-06-desktop-shell-capabilities-shell-profile-reads-adr]]"
  - '[[2026-10-29-desktop-aeat-sync-adr]]'
  - '[[2026-09-14-registry-authority-artifact-boundary-indexed-storage-adr]]'
  - '[[2026-10-22-startup-performance-worker-before-sign-in-adr]]'
  - '[[2026-12-12-local-read-latency-plain-index-columns-adr]]'
  - '[[2026-10-22-ledger-tui-doors-ledger-read-cost-audit]]'
  - '[[2026-07-06-ledger-perf-optimization-research]]'
  - '[[2026-10-22-startup-performance-request-path-audit]]'
  - '[[2026-06-02-modelo-filing-ledger-snapshot-adr]]'
  - '[[2026-11-21-ledger-invoice-lifecycle-link-removal-adr]]'
  - '[[2026-12-01-ledger-evidence-enforcement-invoice-waiver-adr]]'
  - '[[2026-08-22-secure-storage-performance-hardening-adr]]'
---

# `local-read-latency` adr: `every desktop read of local data completes under half a second uncached` | (**status:** `accepted`)

Accepted 2026-12-12 by the operator, after the Release build showed Home taking 30-60 s, Ledger 20 s and the AEAT sync page over 60 s. The operator's words: "reads should be sub 0.5 seconds" and "The data is right here on the machine. The access must, MUST be instantaneous." The operator also ruled the same day that a persisted cache or projection is not an acceptable fix for a slow read: the uncached read itself must be fast.

## Problem Statement

The desktop reads data that lives on the same machine, in the profile's encrypted store and the published registry authority, yet a view could wait tens of seconds and the relay allowed a read up to 140 s. The only recorded budget, 3.0 s P95 for period-scoped ledger operations in `2026-07-05-ledger-latency-budget-adr`, covered a few ledger operations at 30k-transaction scale and no desktop view. A product-wide requirement is needed so every read is judged against one number.

## Considerations

- Measured causes on 2026-12-12 were redundant per-row re-validation (decryption under 1% of the cost), whole-catalogue loads to produce counts, registry answers recomputed per read, a GIL convoy in the single profile worker, and window-wide serialization of reads in the desktop host. None is inherent to local data.
- A persisted cache or projection hides a slow read rather than removing its cost, and adds another store that can go stale; the operator rejected it.
- Public registry facts depend only on the authority's logical generation, so an answer derived from them once per generation is not a cache of private data.

## Considered options

- **Keep the 3.0 s P95 budget for period-scoped ledger operations only.** Leaves every desktop view without a requirement. Rejected by the operator.
- **Meet the budget with persisted caches or projections of taxpayer data.** Rejected by the operator: the uncached read must be fast.
- **One requirement for every desktop read of local data: under 0.5 s uncached (chosen).**

## Constraints

- Every desktop read of local data completes in under 0.5 s without relying on a cache of private data, at realistic profile sizes and at the 30k-transaction, ten-filing-year benchmark scale. A read that crosses it is a defect to fix at its cause.
- This requirement replaces the 3.0 s P95 budget of `2026-07-05-ledger-latency-budget-adr` for every operation that budget covered; that record is amended accordingly.
- Reads of remote state (AEAT captures, Google, hosted models) are out of scope: they are effects that write local evidence, and are bounded by their own lifecycles. Reading what they wrote is in scope.
- No guarantee is relaxed to meet the number: exact-profile admission, authenticated decryption, the schema-version gate and the kept admission checks of `2026-10-22-ledger-tui-doors-authenticated-stored-reads-adr`, and the distinction between unavailable, stale, unknown and empty all stand.
- Answers derived only from public registry data may be memoised in process, keyed on the authority's logical generation, or published as derived tables in the authority itself. Private profile data is never cached beyond a call.

## Implementation

We will judge every desktop read against 0.5 s uncached and remove the cost at its cause. The levers already chosen on 2026-12-12 are:

- counts through SQL over plain enumeration index columns, not whole-catalogue decoding (`2026-12-12-local-read-latency-plain-index-columns-adr`);
- a dedicated read per view that captures only what the view renders, starting with `workbench.home` for Home (`2026-10-06-desktop-shell-capabilities-shell-profile-reads-adr`, amendment 2026-12-12);
- reads that never wait for one another in the desktop host (the same record and `2026-10-29-desktop-aeat-sync-adr`, amendments 2026-12-12);
- registry answers published per generation by the authority publication step and read in O(1) (`2026-09-14-registry-authority-artifact-boundary-indexed-storage-adr`, amendment 2026-12-12);
- a profile worker that does no unrequested work at sign-in and does not convoy on the GIL (`2026-10-22-startup-performance-worker-before-sign-in-adr`, amendment 2026-12-12).

Further levers are implementation choices within these constraints.

## Rationale

The data and the authority are local files; every measured delay was work the read did not need or a wait on another read. A single number for every read makes that work visible, and refusing caches keeps the fix at the cause.

## Consequences

- Every view and read path needs a measurement against 0.5 s; reads now over it are defects, not accepted costs.
- Some fixes change stored or published formats (plain index columns, derived authority tables) and need their own migration or republication.
- Acceptance records the requirement, not that every read meets it today. Reconsider only if a read cannot meet it without weakening a guarantee listed above, and then by the operator's decision.

## Amendment 2026-12-12: encrypted per-period totals and an SQL-only ledger summary

Accepted 2026-12-12 by the operator, who chose "Encrypted totals" and also said, verbatim: "ledger status at 3k movements at 1.2s is way too slow, a database should be able to handle much larger bandwidth. also. summary? a summary should be instant not 1.2 seconds".

- Ledger money totals and the per-row filing fingerprints are kept in one encrypted aggregate object per period, under the profile DEK. It is updated in the same SQL transaction as each row write, through the existing secure write funnel; no other writer exists. Ledger status decrypts one object per period, never the period's rows.
- The object is a custody record, not a cache or projection of the kind this record rejects: it commits atomically with the rows it summarises, is authenticated like every secure object, and is rebuildable from the records, which stay authoritative. Amounts never appear in plaintext. An absent or incomplete object (an existing profile before migration) is rebuilt from the records; until then the read takes the encrypted record path or reports the totals unavailable, never a wrong or partial total. Stored fingerprints name the fingerprint projection they were computed with, and a change of that projection recomputes them.
- The ledger summary is answered by SQL aggregates only, over per-row readiness outcomes stored as enumeration columns in the plain transaction index (`2026-12-12-local-read-latency-plain-index-columns-adr`, amendment 2026-12-12). It decodes no record. Outcomes computed against another authority generation or a changed linked input are reported stale, never as current.
- The constraint "Private profile data is never cached beyond a call" and the rejection of persisted caches or projections stand for everything except this one object.
- Ledger status and summary are held to this record's requirement; the measured 1.2 s at about 3,000 movements is a defect.

Amended wording in prior records, each pointing here: `2026-12-12-local-read-latency-plain-index-columns-adr` (readiness outcome columns; the rejected encrypted count projection), `2026-07-05-ledger-latency-budget-adr`, `2026-10-22-ledger-tui-doors-authenticated-stored-reads-adr` (stored formats), `2026-08-22-secure-storage-performance-hardening-adr` (rejected cache, manifest and warm-up), `2026-06-02-modelo-filing-ledger-snapshot-adr` (current row fingerprints), `2026-11-21-ledger-invoice-lifecycle-link-removal-adr` and `2026-12-01-ledger-evidence-enforcement-invoice-waiver-adr` (readiness derived at write).

## Amendment 2026-12-12: stored payer-fact answers for the calendar

Authorized 2026-12-12 by the coordinator as an application of the operator's two rulings of that day, not a new principle; the operator may overrule it. The rulings, verbatim: "PLAIN INDEX COLUMNS. index numbers are not sensitive information" and "Encrypted totals", with the requirement that "a summary should be instant".

- **No plain invoice columns; one encrypted resolver answer per filing year.** What the calendar needs from the invoices is each ledger-sourced payer fact's answer for a filing year: the source modelo's declared-record count, whether its resolution raised a diagnostic, whether it observed any operation, or that it refused the profile. That answer is computed by the source modelo's own resolver over the whole invoice catalogue, the same one the declaration is built from, and kept for every supported filing year in one encrypted object per profile under the profile DEK. No invoice field is copied into a plaintext index, and no second summation path exists: a per-counterparty or per-clave aggregate would re-implement the Modelo 347 grouping, special claves, rectificativa netting and exclusions outside the canonical resolver.
- **Keyed by what it was computed from.** The object records the authority's logical generation, a digest of the profile record and the invoice store's revision the catalogue was read at. A read uses it only while all three are current; otherwise it resolves the invoices live, logs why, and asks for a refresh. Every invoice write moves the revision in its own transaction, so answers stored before or during a write can never be read as current.
- **Recomputed once per write operation, off the write path.** The answers are recomputed after any operation that wrote has settled and its result was released, and when a read finds them not current (a profile edit, a store adoption, another generation). The recompute yields to the requests being served, runs one at a time, and runs once more if a write arrives meanwhile. It covers every supported filing year, because a year's resolution also reads invoices of other years (the invoices its rectificativas name, the previous December's received invoices); the one catalogue decode dominates its cost either way. Invoice writes keep their latency; a bulk import computes once.
- The object is a custody record of the kind the first amendment allows, not a cache: it is encrypted and authenticated like every secure object, rebuildable from the invoices, which stay authoritative, and never served for a state it was not computed from.

## Amendment 2026-12-12: ledger readiness kept per period, as built

Authorized 2026-12-12 by the coordinator applying the operator's rulings of that day ("PLAIN INDEX COLUMNS. index numbers are not sensitive information"; "a summary should be instant"; "Encrypted totals"); the operator may overrule it.

- The first amendment's "per-row readiness outcomes stored as enumeration columns in the plain transaction index" was not built. Instead each period's readiness report is kept in one encrypted object in the `ledger_readiness_reports` namespace under the profile DEK, with only its issue codes and inputs stamp in the plain tables `ledger_readiness_period` and `ledger_readiness_issue`, and a `ledger_change` log written in each ledger write's own transaction (counter step and touched filing months). `2026-12-12-local-read-latency-plain-index-columns-adr` (amendment "readiness kept per period, as built") records the detail.
- It is a custody record of the kind this record's first amendment allows: encrypted, rebuildable from the records, keyed by the authority's logical generation, the invoice and usage-ratio revisions, the profile record digest and the served language, and never served once an input changed or a counter step is unexplained; such a read runs the live check and logs why. Calculation and filing never read it; what a calculation may read of kept row outcomes is set by the amendment of 2026-12-24 below.

## Amendment 2026-12-12: stored answers prepared at sign-in; a cold Home says what is being prepared

Authorized 2026-12-12 by the coordinator applying the operator's rulings of that day ("reads should be sub 0.5 seconds"; "a summary should be instant"); the operator may overrule it. It amends the clauses of the two amendments above under which a read that finds the stored payer-fact answers or the kept readiness outcomes not current resolves the invoices or runs the readiness check itself.

- **Prepared before they are needed.** The worker runs the same canonical stored-answers refresh once the profile's key is held and its store is adopted or upgraded, as it runs after a settled write: in the background, one at a time, yielding to the requests being served. It covers every year the ledger holds movements in, so a profile that never had an outcome kept gets one.
- **Where a session keeps that refresh, Home answers at once.** A Home read that finds a stored answer not current does not compute it: the refresh is started or is already running, the read logs why, and Home serves the typed `being_prepared` state for the count of movements to fix and for the payer-fact calendar items, with localized words. The counts that are current are served as they are; the tally always is. A stale or partial value is never shown as current, and the calendar built meanwhile is not kept.
- **The desktop reads again when the answers are stored.** A refresh that stored answers reports the profile's records changed through the existing worker progress report, which the runtime publishes to the profile's sessions; Home, while a figure is being prepared, reads again on that notification.
- **Where no refresh exists** (the CLI, tests, a read without capture memory) or the session's refresh failed, the live canonical check stays the fallback, as before. Unavailable, stale, unknown, being prepared and empty stay distinct states.

## Amendment 2026-12-24: calculation may read kept per-month row outcomes

Approved 2026-12-24 by the coordinator, on the person's instruction that calls be near-instant and that slowness be fixed at its root; the operator may overrule it. It amends, in this record and in `2026-12-12-local-read-latency-plain-index-columns-adr`, every clause under which aggregation and calculation decode and classify each record of the period at every call, and leaves standing that calculation reads nothing from the plain index and nothing from the kept readiness reports.

- **What is kept.** What each movement was last found to bear when it is read on its own, for one filing period: for the IVA aggregation its observations, prorrata references, issues and the flags the aggregation collects (`iva_row_months.py` in `src/cadrumo/application/aggregation/`), and for the ledger readiness check its findings and the facts the check counts (`preflight_row_months.py` in `src/cadrumo/application/ledger/`). They are kept one encrypted object per month, per period code and per kind (`iva-rows-{code}`, `preflight-rows-{code}`) beside the existing kept month results, in the `ledger_readiness_reports` namespace under the profile DEK, compressed before encryption. They are keyed by period code because a row's outcome was not shown independent of the period it is read for.
- **The guard.** A kept month is served only while the month's stamp (its row count and the revision of its totals, which every row write moves in its own transaction) and its state both match. The state names the authority's logical generation, the served language and the kind's derivation name. The derivation name is a constant of the deriving module that takes the place the package version holds for the other kept month kinds, so an app update derives again only when what is derived changed; a test per kind pins a digest of what the derivation yields for a fixed synthetic ledger and fails when that output moves under an unchanged name.
- **What is never kept.** Anything a row's outcome reads beyond the row, the period and the authority. Parts of a split payment, issued rows whose box turns on the profile's one-stop-shop statement and, for readiness, home-office rows are classified at every call. So are the rows an invoice names, the rows citing an invoice, the open movements that may settle an unlinked invoice, and the rows of the window filed outside the period's months. The invoice side, the split groups, the bienes de inversión reciprocity, the rectification check and every other stage that reads the period as a whole run at every call. A profile or invoice change therefore needs no entry in the guard, and each has a test.
- **From scratch stays.** The every-row aggregation and check remain in the product, as the oracle the tests compare the full typed result against on one real encrypted store and as the fallback. A reader that reaches no kept month results, stamps that are not held or cannot be read, and a period with no date span are answered from every row. A month that is missing, stale, unreadable or short of its rows is derived again from its rows and kept; an unusable one is named in a warning with its kind, month and reason, and never fails the call. No result depends on a kept record that fails its guard.
- **What serving a kept month does not do.** A row's stored bytes are authenticated when the row is decoded. A call that serves a month's kept outcomes does not decode that month's rows, so a row altered at rest outside the write funnel, which moves no stamp, is refused by the next read that decodes it and not by that call. The every-row path refused it at every call.
- **Custody.** The objects are derived and rebuildable, never exported, never plaintext, and held in no process-wide cache; deleting them is the rollback and no migration exists. Keeping one is not a change to the profile's records: it is written beside the admission an operation's writes go through, so a calculate that only derived kept rows still settles with the effect its record writes had, and every reader guarded by the store's epoch leaves this namespace out of it: the sessions that hold reads, the held workbench form, the invoice-correction commit and the verification publication.
- **Measured** on a synthetic profile of 9,000 movements and 625 invoices a year, offline, wall seconds of the second and third call, before and after on one head: Modelo 303 quarter calculate 7.9-8.6 to 4.3-4.5; Modelo 390 calculate (refused in that profile, after the same reads) 8.3-8.9 to 4.2-4.3; Modelo 100 calculate (refused likewise) 8.9-9.3 to 8.1-8.4; Modelo 130 calculate 2.7-3.3 to 2.8-3.2 (unchanged); Modelo 303 form 3.2-3.4 to 2.1-2.3; readiness of the 390 year 4.4-4.7 to 0.7-1.1; readiness summary 4.1-4.6 to 1.2-1.9; projection 4.2 to 3.6-4.7 (unchanged). With one month of the period made unusable before the call: 303 calculate 4.0-5.0, 390 calculate 4.6-4.7, readiness 0.7-1.2, summary 0.9-1.4. The first call after nothing is kept derives its months inside that call: the 303 quarter's first call took 25.3 against 23.0 and the 390's 28.1 against 23.3, in a process that also loads the registry and the application on that call. Kept size: 0.82 MB a year of IVA rows and 0.58 MB a year of readiness rows for the annual period, 0.20 MB and 0.14 MB for a quarter, as stored. The result documents, stored revisions and journal events were identical on every compared call.
- **Preparation.** Added 2026-12-24 on the coordinator's order. The session's stored-answers refresh keeps, after the readiness outcomes, the row months each held declaration's period reads: the readiness rows of the period and, where the declaration's edition binds the IVA ledger, the IVA rows of the period and of its year, newest period first. It derives one month at a time, asks before each whether requests are being served and waits while they are, stops when the session ends, does not run in a process that only reads the profile, and writes through the same derived-content door. A calculation issued meanwhile finds the months kept so far and derives the others itself, and a month both derive is kept by whichever comes first. Months are prepared under the language the refresh was kept in, so a calculation served in another language derives its own. Measured on the same profile, five years of movements and their declarations: the refresh took 75 to 111 s in the background. Under the in-process profiler the first Modelo 303 calculation of a process took 37.9 s without it, 13.2 s of that deriving months, and 18.2 s with it, of which 9.0 s is the first read of the calculation revision catalogue, which this decision does not touch. Unprofiled first calls, at idle priority on a shared machine and varying by several seconds between runs: 303 23.5 to 22.9, 390 26.2 to 19.0, 100 24.6 to 17.5, 130 13.2 to 13.1.
- **Not covered.** The renta families (Modelos 130 and 100) keep nothing. Eight stages of a Modelo 100 calculation share one decode of the year's rows: the contradicted-payment screen, the expense aggregation and its diagnostics, the capital mobiliario positions, the let-property resolver, the exchange differences, the annual income aggregation, the payment-dated income and the instalment withholding. A kept per-row outcome therefore saves a month's decode only once every one of them runs from kept facts, and keeping the expense or income classification alone leaves the decode in place. They stay on the every-row path.
