---
tags:
  - '#adr'
  - '#local-read-latency'
date: '2026-12-16'
modified: '2026-12-16'
body_schema: 'body-v2'
body_hash: 'sha256:75c519b79ef1b2c64c627eb8dc32533ed5fa50d2f4c8e9d7c576c6aa3e579b27'
related:
  - "[[2026-12-12-local-read-latency-plain-index-columns-adr]]"
  - "[[2026-12-12-local-read-latency-adr]]"
  - "[[2026-07-05-ledger-latency-budget-adr]]"
  - '[[2026-10-22-ledger-tui-doors-ledger-read-cost-audit]]'
  - '[[2026-07-06-ledger-perf-optimization-research]]'
---
# `local-read-latency` adr: `No operation reads the whole transaction ledger` | (**status:** `accepted`)

Accepted 2026-12-16 on the operator's ruling of that date: reading one element must not cost seconds, and no operation may need the whole ledger.

## Problem Statement

Operations decrypted and decoded the whole transaction ledger, often more than once, at about 0.2 ms per row: 2.4 s at 12,000 rows. Calculation, Modelo, calendar and aggregate work concerns a time slice, a page or a set of ids, so that cost was spent on rows the operation did not use. The ruling is that no operation may need the whole ledger and nothing may be read twice in one operation.

The existing plaintext indexes covered only the filing date (value date, else booked date), the IVA eligible span, closed listing facets, state tallies, lineage, and keyed lookups for invoice citation, evidence reference and import keys. There was no index for the booked date, a stated accrual date or the amount. Period readers that select on those therefore had to read everything: Modelo 130, 131 and 100 accrual-placed rows, Modelo 111 prizes by booked date, and invoice payment matching by amount.

## Considerations

- `2026-12-12-local-read-latency-adr` already requires every read of local data to complete in under 0.5 s uncached and rejects a persisted cache or projection as the fix; this record is a cause-level remedy under that requirement.
- `2026-12-12-local-read-latency-plain-index-columns-adr` allows the plaintext transaction index only ids, dates and closed-vocabulary enumerations, never amounts, and states that a further column needs a further decision. The dated-fact table below carries dates, a closed token and ids only. The amount lookup stores a keyed digest, never the amount.
- A keyed digest of a low-entropy value such as an amount is only as private as the profile key. The existing day-and-amount lookup, the invoice-citation lookup and the evidence lookup already use the same per-profile keyed `HashedLookup` route mechanism, so this adds no new kind of exposure.
- Dated registry rules must keep running on every row read, and the IVA eligible span must stay a conservative superset, so the index only narrows which rows are decoded and never replaces validation.

## Considered options

- **Cache the decoded ledger in process memory.** Treats the symptom, repeats the cache the operator rejected, and goes stale. Rejected.
- **Isolate heavy operations in another process.** Moves the cost without removing it. Rejected.
- **Keep whole-ledger reads and narrow the result afterwards.** Cannot meet the requirement at ledger scale. Rejected.
- **Bounded reads backed by a dated-fact index and a keyed amount lookup, with a paged walk for operations that concern every row (chosen).**
- **Store the amount, or booked and accrual dates in the existing date index in plaintext.** Amounts stay out of every plaintext index under `2026-12-12-local-read-latency-plain-index-columns-adr`. Rejected for the amount; dates are held in the new dated-fact table instead.

## Constraints

1. The transaction read contracts, `TransactionCatalogueRepositoryProtocol` in `src/cadrumo/domain/transactions/protocols.py` and `TransactionCatalogueReader` in `src/cadrumo/application/invoices/catalogue_reads_ports.py`, expose only bounded reads: by ids, by filing-date window, by eligible-span partition, by any date of the row in a window, by keyed fact (invoice cited, evidence held, amount moved), plain per-day counts and tallies, and a paged walk in filing-date order. The whole-ledger `load` is removed from the contracts once its last caller is converted.
2. A new plaintext table `ledger_transaction_dated_fact` in `src/cadrumo/adapters/persistence/storage/sql/tables.py` holds the bucket id, the transaction id, a closed date-kind token (`booked`, `accrual`) and the date. It has one row per date a period read selects by besides the filing date: the booked date when it differs from the filing date, and the accrual date the operator stated. It holds dates, a closed enumeration token and ids only. It is written in the same SQL transaction as `ledger_transaction_index`, has a built marker, and existing stores are backfilled by the existing stored-layout adoption, `TransactionCatalogueRepository.adopt_stored_layout`. A read on a store not yet adopted refuses with the existing store-needs-upgrade refusal and does not fall back to a whole read.
3. Each stored transaction row gains a keyed lookup: a keyed digest of the row's direction, currency and whole-cent amount, built by `src/cadrumo/domain/transactions/amount_keys.py` and `movement_amount_lookup` in `src/cadrumo/adapters/persistence/profile/transaction_row_writes.py`, through the same per-profile keyed `HashedLookup` route mechanism as the day-and-amount, invoice-citation and evidence lookups. Invoice payment matching asks for the few keys within its tolerance of an invoice's settlement amount and decrypts only the movements found. The amount itself is never stored in plaintext; only the keyed digest is. The lookup has its own built marker and is backfilled with the other row lookups.
4. Operations that concern every row by nature (ledger reset, profile bundle export, a rule trial over all rows, the stored-layout upgrade itself, and the explicit full re-validation of `ledger.check`) walk the ledger page by page through `iter_filed_pages` and keep nothing between pages beyond their own result.
5. Unchanged: encrypted custody of every private value, revision guards, re-running the dated registry rules on every row read, exact-profile authority, and the conservative eligible-span superset for IVA.

This record refines `2026-12-12-local-read-latency-plain-index-columns-adr`. That record bars amounts from the plaintext index and requires a further decision for a further column; this decision adds the dated-fact table, which carries no amount, and a keyed digest of the amount, which is not the amount. It also applies `2026-12-12-local-read-latency-adr` and the period-first partition and completeness gate of `2026-07-05-ledger-latency-budget-adr` to the readers named above. No earlier ruling is reversed.

## Implementation

We will convert every reader that loads the whole ledger to the bounded reads in constraint 1, add `ledger_transaction_dated_fact` and the keyed amount lookup with their built markers and backfill in the existing stored-layout adoption, move the operations that concern every row to the paged walk, and remove the whole-ledger `load` from the two contracts when its last caller is converted. The period readers named in the problem statement select through the dated-fact table and the keyed amount lookup; the exact columns, key derivation details and page size are implementation details within the constraints above.

As implemented:

- Split-group membership is a keyed lookup route that shares the amounts built marker, so a merge cohort or an acquisition split reads its group's rows without a whole read.
- The repository and every contract no longer offer a whole-catalogue `load`. A whole read is only the explicit paged walk in `src/cadrumo/domain/transactions/ledger_walk.py`, which decodes each row exactly as the former whole read did, so a tampered or other-version row is refused as before.
- The whole walks that remain by nature are ledger reset, profile bundle export, rule trial and plan, text search, known values, `ledger.check` and the digest of the draft approval basis. Every other remaining whole walk is follow-up narrowing, not an exception to this decision.
- The ledger reject of an LLM proposal guards the single row instead of the catalogue revision.

## Rationale

The cost was in decoding rows the operation never used, so the remedy removes the reads and not the cost of each read. A period read needs the rows of its period and the rows its invoices link, which the dates and keyed facts identify without decrypting anything else. Dates and a closed token are already the kind of index content the plain-index-columns record allows. A keyed digest follows the exposure the existing keyed lookups were accepted on. Operations that truly concern every row read them in pages, so they stay correct without holding the ledger in memory.

## Consequences

- A period read costs the rows of its period plus the rows its invoices link, not the ledger.
- Each ledger write adds at most two dated-fact rows and one keyed route.
- Stores written before this layout need the adoption pass once: one full decode, at profile opening. Until it completes, a bounded read refuses with the store-needs-upgrade refusal.
- Per-row "outside period" findings for rows of other years are replaced by the count-and-date-span summary the partition readers already report, because naming every other-year row requires reading it.
- A keyed digest of a low-entropy value is only as private as the profile key. This is the same exposure as the existing day-and-amount lookup and is accepted on that basis. A reader of the profile's files without the key additionally learns each row's booked and stated accrual dates.
- Text search and sorting by a private value over the whole ledger have no index and are served by the paged walk.
- Reconsider if a bounded read cannot be expressed through the dated-fact table or the keyed amount lookup without a further plaintext column, or if the operator revisits the exposure of keyed digests.

## Amendment 2026-12-16: every operation is bound to a period, ids or an index

- Authorisation: operator ruling of 2026-12-16. No operation reads the complete ledger, ever; everything is bound to a period, ids or an index; exports default to a period selector, a complete export stays possible but explicit; the enums-dates-ids index rule may yield where it hurts performance or design.
- Rule: no production operation reads the whole transaction ledger. The whole-ledger walk in `src/cadrumo/domain/transactions/ledger_walk.py` has exactly two production callers, the ledger reset (`src/cadrumo/application/ledger/actions_lifecycle.py`) and the portable profile bundle (`src/cadrumo/application/user_profile/bundle.py`). `src/cadrumo/domain/transactions/tests/test_ledger_walk_callers.py` fails when another production module calls it.
- The whole-catalogue transaction read-and-swap is removed from the repository protocol: `load_revisioned`, the paired save and `upsert_transaction` are gone for transactions. Every writer guards its own rows through the row-level guarded writes (`replace_rows_if_current_with_secure_object_writes`, `remove_if_current_with_secure_object_writes`, `replace_transactions_and_events`). `save` remains only for the reset.
- Period rule: list and review selections that no index can answer need a dated period and are otherwise refused with `REFUSED_LEDGER_SELECTION_NEEDS_PERIOD`. `ledger.check` and the ledger export need a `period` or an explicit `every_period` flag; `every_period` sweeps year by year over the years the tally names, never one whole read. Rule apply takes an optional period and rule reaffirm requires one. A period with no date span reads nothing.
- Recent window: a question with no period (search, known values, the review queue, diagnostics) reads the newest 2,000 dated rows (`RECENT_MOVEMENT_WINDOW` in `src/cadrumo/application/ledger/recent_movements.py`); the review queue is capped at 4,096 rows. Consequence: such answers ignore older rows unless a period is given.
- Landing contract: the ledger workspace contract is version 2; it carries at most 200 entries plus `entry_total` and no longer lists review transaction ids. Home, the workbench and Modelo 202 instalment evidence read the plaintext state tally and month totals.
- Stores without the plaintext indexes are refused with the store-needs-upgrade error (`store="ledger"`) instead of falling back to an encrypted scan; `adopt_stored_layout` builds the indexes.
- New keyed route (schema decision): rental references are routed in `secure_object_route` under HMAC keys of the form `ledger-link:{bucket}:{arrendamiento|inmueble|posicion}:{ref}`, with a built marker `movement-ledger-links-built:{bucket}`, written in the same SQL transaction as the row; `transaction_ids_linked_to` reads it.
- New bounded reads: `load_fully_validated_by_ids` (ids, with full dated-rule re-validation) and `transaction_ids_in_window` (ids only for a date window).
- Approval digest: a draft approval hashes the ledger rows of the draft's filing year only. Consequence: approvals recorded before this change show stale once.
- Inventory purchase claims read the book's own exercise plus the rows already claimed, by id.
- Known gaps: `month_totals` still returns per-row fingerprints, so its cost grows with the rows asked for. The inventory write check still accepts a new claim on another year's row. The export's revision guard compares the ledger revision before and after its read and at commit, which leaves a small window. Timings at 12,000 rows for these steps were not yet measured when this amendment was written.
