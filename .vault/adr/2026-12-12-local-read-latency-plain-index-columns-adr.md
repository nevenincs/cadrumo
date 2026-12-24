---
tags:
  - '#adr'
  - '#local-read-latency'
date: '2026-12-12'
modified: '2026-12-24'
body_schema: 'body-v2'
body_hash: 'sha256:075d21ea2f3fe240204deabb6e4fdb34cd23b19a2218e0827b0065ab69e46c14'
related:
  - "[[2026-12-12-local-read-latency-adr]]"
  - "[[2026-07-05-ledger-latency-budget-adr]]"
  - "[[2026-10-22-ledger-tui-doors-authenticated-stored-reads-adr]]"
  - "[[2026-08-22-secure-storage-performance-hardening-adr]]"
  - "[[2026-11-10-ledger-statement-reference-adr]]"
  - '[[2026-10-22-ledger-tui-doors-ledger-read-cost-audit]]'
  - '[[2026-07-06-ledger-perf-optimization-research]]'
  - '[[2026-10-22-startup-performance-request-path-audit]]'
  - '[[2026-12-01-ledger-evidence-enforcement-invoice-waiver-adr]]'
  - '[[2026-11-21-ledger-invoice-lifecycle-link-removal-adr]]'
---

# `local-read-latency` adr: `ledger counts from plain enumeration index columns` | (**status:** `accepted`)

Accepted 2026-12-12 by the operator, whose decision reads verbatim: "PLAIN INDEX COLUMNS. index numbers are not sensitive information".

## Problem Statement

Home, the Ledger and review show counts of ledger movements by lifecycle, review state, classification, direction and period. The only plaintext transaction index carries ids and dates, so every count decoded and validated the whole encrypted catalogue, which alone cost over a second per Home read and grows with the ledger. The 0.5 s requirement of `2026-12-12-local-read-latency-adr` cannot be met that way. Three accepted records forbid the remedy: `2026-07-05-ledger-latency-budget-adr` rejected widening the plaintext index with lifecycle and classification on confidentiality grounds and required any such proposal to supersede that ruling; `2026-10-22-ledger-tui-doors-authenticated-stored-reads-adr` allows no new index column and no change to stored formats; `2026-08-22-secure-storage-performance-hardening-adr` rejects a plaintext manifest.

## Considerations

- The 2026-07-05 record judged that a per-row `business_classification` flag would reveal the proportion of business activity and its distribution over time. The operator has now ruled that such counts are not sensitive information.
- Enumerations from closed vocabularies carry a few bits per row. Amounts, free text, identifiers and counterparties carry the financial content that the secure store protects, and stay encrypted.
- The index is derived and rebuildable; the encrypted record remains the source of truth, and the existing index-completeness gate already falls back to the encrypted scan when the index is incomplete.

## Considered options

- **Keep decoding the whole catalogue for counts.** Correct; cannot meet 0.5 s at scale. Rejected.
- **Persist encrypted count projections.** Another store to keep fresh, and a cache the operator rejected as the fix for a slow read. Rejected.
- **Plain enumeration index columns counted with SQL (chosen).**
- **Index every routing field, including amounts, currency or counterparty.** The plaintext shadow ledger the 2026-07-05 record rejected as O4. Still rejected.

## Constraints

- The plaintext transaction index may carry, beside its ids and dates, only low-information enumerations: lifecycle, review state, classification, direction and period key. Each column holds a value from a closed vocabulary.
- It never carries amounts, free text, identifiers (tax numbers, statement references, IBANs, invoice numbers), counterparties, or any other financial content. A further column needs a further decision.
- Counts come from SQL (`COUNT`, `GROUP BY`) over those columns. The encrypted record stays authoritative: the index is derived, rebuilt from the records, and checked for completeness before use; an incomplete or stale index falls back to the encrypted path, never to a silent drop or a wrong count.
- Index columns are written in the same change as the record they derive from, through the existing secure write funnel; no other writer exists.
- Tax calculation does not read classification from the index: aggregation and filing still decode and classify the records they use (amended 2026-12-24: see the amendment of that date below for the kept row outcomes they may read).

This record reverses these clauses of earlier records, each amended on 2026-12-12 to point here:

- `2026-07-05-ledger-latency-budget-adr`: the rejection of Path B (O3) index widening, the statement that the date index does not grow classification columns, and the requirement that such a proposal supersede that record. Its period-first partition (O2), completeness gate and diagnostic summary stand.
- `2026-10-22-ledger-tui-doors-authenticated-stored-reads-adr`: "No plaintext cache, no new index column and no change to stored formats" now excepts the index columns this record allows. No plaintext cache of records stands.
- `2026-08-22-secure-storage-performance-hardening-adr`: the rejected plaintext cache/manifest option does not cover these derived index columns.

`2026-11-10-ledger-statement-reference-adr` keeps statement references out of every plaintext index, and this record keeps that. `2026-06-10-ledger-modelo-crossref-adr` governs its encrypted participation index, which this record does not change.

## Implementation

We will add the allowed enumeration columns to the plaintext transaction index, populate them on every record write and on rebuild, and serve ledger counts through SQL over them with the completeness gate in front. The exact column names, the period-key shape and the migration of existing profiles are implementation details within the constraints above.

## Rationale

Counts over closed enumerations are what the views show; computing them by decoding every record spends seconds on work SQL does in milliseconds. The operator weighed the confidentiality concern of the 2026-07-05 record and ruled these values not sensitive; the line now falls between enumerations and financial content instead of between dates and everything else.

## Consequences

- Ledger counts become independent of catalogue size and fit the 0.5 s requirement.
- A reader of the profile's files without the key learns the per-row lifecycle, review, classification, direction and period alongside the dates it already learned. Amounts, text, identifiers and counterparties stay encrypted.
- The stored index format changes and existing profiles need a rebuild or migration of their index; until it completes, the completeness gate keeps reads correct and slower.
- Reconsider if a vocabulary that is not low-information is proposed for the index, or if the operator revisits the sensitivity ruling.

## Amendment 2026-12-12: stored readiness outcomes and encrypted totals

Accepted 2026-12-12 by the operator, verbatim: "ledger status at 3k movements at 1.2s is way too slow, a database should be able to handle much larger bandwidth. also. summary? a summary should be instant not 1.2 seconds", and with the operator's choice of "Encrypted totals" recorded in `2026-12-12-local-read-latency-adr` (amendment 2026-12-12). This is the further decision the Constraints require for a further column.

- **Readiness outcome columns.** The plaintext transaction index may also carry each row's readiness outcomes, each a value from the closed vocabulary of the ledger readiness rule. They are low-information enumerations under this record's ruling; amounts, free text, identifiers and counterparties stay excluded.
- **Computed at write.** An outcome is computed by the same readiness rule the readers use, when its row is written, in the same SQL transaction through the secure write funnel. Each outcome is tied to the authority logical generation and the linked inputs (invoice, link, evidence, waiver) it was computed against.
- **Recomputed, or reported stale.** Outcomes are recomputed when the authority generation changes or a linked input changes. A read whose outcomes were computed against another generation or a since-changed linked input reports them stale; it never presents an old outcome as current, and never drops or miscounts the row.
- **Summary from SQL only.** The ledger summary is answered by SQL aggregates over these columns and the enumeration columns above, decoding no record, behind the completeness gate.
- **Money totals stay encrypted.** The rejected option "Persist encrypted count projections" still holds for counts: counts come from SQL over the index. Money totals and per-row filing fingerprints, which may never enter the plaintext index, are kept in one encrypted aggregate object per period under the profile DEK, written in the same transaction as each row; that object is a custody record, not a cache, as `2026-12-12-local-read-latency-adr` (amendment 2026-12-12) records.
- Tax calculation reads neither classification nor readiness from the index; aggregation and filing still decode and classify the records they use (amended 2026-12-24: see the amendment of that date below for the kept row outcomes they may read).
- A reader of the profile's files without the key also learns each row's readiness outcome.

## Amendment 2026-12-12: no invoice index columns for the calendar's payer facts

Authorized 2026-12-12 by the coordinator applying the operator's rulings of that day ("PLAIN INDEX COLUMNS. index numbers are not sensitive information"; "Encrypted totals"); the operator may overrule it.

- No plain invoice columns; one encrypted per-year resolver answer. The calendar's invoice-derived payer facts add no invoice index column and read the encrypted resolver answers `2026-12-12-local-read-latency-adr` (amendment "stored payer-fact answers for the calendar") records. The invoice index keeps its ids and issue dates only.
- Should a later read need invoice enumerations in the clear (a role, a form code, a rectificativa flag, a period), they fall under this record's ruling as low-information enumerations, never amounts, numbers, names or tax ids, and need their own further decision.

## Amendment 2026-12-12: per-month totals object, stored readiness columns, and what reads them

Authorized 2026-12-12 by the coordinator applying the operator's rulings of that day, verbatim: "PLAIN INDEX COLUMNS. index numbers are not sensitive information"; "a summary should be instant"; "Encrypted totals". The operator may overrule it.

- **Encrypted per-month totals.** The rejected option "Persist encrypted count projections" is superseded for the per-month ledger totals object: one encrypted object per month under the profile DEK, kept in step with every row write and shared by concurrent writers, from which status reads its totals (`ledger_month_totals.py` in `src/cadrumo/adapters/persistence/profile/`, read by `status_operation.py` in `src/cadrumo/application/ledger/`). It is the custody record `2026-12-12-local-read-latency-adr` allows, not a cache. The rejection still holds for any other count projection; counts come from SQL over the index.
- **Readiness columns authorized.** This amendment is the further decision the Constraints require for the readiness columns. The plaintext transaction index may carry, per row, a readiness outcome enumeration and the finding codes of that outcome, each from a closed vocabulary. They are computed by the canonical ledger preflight after each write operation, and stamped with the authority logical generation, the revisions of the namespaces the preflight read, and the profile-fact digest. A read whose stamp differs from the current generation, revisions or digest treats the stored outcomes as stale, computes them live, and logs that fallback; it never presents a stale outcome as current.
- **Who reads the stored outcomes.** Only status, the preflight counts and the selection of rows by finding read the stored outcomes. Tax calculation and filing never do: aggregation, calculation, verification and export still decode the records and apply the readiness rule themselves (amended 2026-12-24: see the amendment of that date below for the kept row outcomes they may read). The constraint "Tax calculation does not read classification from the index" stands and extends to readiness.
- This amendment refines the first amendment of this record: "computed at write" means after each write operation by the canonical preflight, and the staleness key is the generation, namespace revisions and profile-fact digest named here.

## Amendment 2026-12-12: readiness kept per period, as built

Authorized 2026-12-12 by the coordinator applying the operator's rulings of that day, verbatim: "PLAIN INDEX COLUMNS. index numbers are not sensitive information"; "a summary should be instant"; "Encrypted totals". The operator may overrule it. It records what the readiness lever actually stores and replaces the per-row readiness columns of the two amendments above, which were not built.

- **Kept per period, not per row.** The transaction index gains no readiness column. Each checked period's readiness report, as the canonical ledger readiness check served it, is kept in one encrypted object in a new namespace, `ledger_readiness_reports` (`ledger-readiness:{bucket_id}:{period}`, financial sensitivity, derived and rebuildable), under the profile DEK (`secure_object_namespaces.py` in `src/cadrumo/adapters/persistence/storage/`).
- **Plain tables hold codes and the stamp only.** `ledger_readiness_period` holds, per period, the inputs stamp, the ledger change counter the check read at and how many movements it checked. `ledger_readiness_issue` holds, per issue in report order, its reason code, the transaction id or period anchor it is attached to and, for an invoice-side issue, the internal invoice id; these ids are the ones the plain transaction and invoice indexes already carry. No amount, text, statement reference, invoice number, counterparty or tax id enters either table (`tables.py` in `src/cadrumo/adapters/persistence/storage/sql/`).
- **A change log written with every ledger write.** `ledger_change` records, in each transaction-store write's own transaction, the counter it reached, how many counter steps it took and the filing months it touched, or no months (every period) when its months cannot be told or a row it writes, replaces or removes names an invoice or is named by one (`ledger_readiness.py` in `src/cadrumo/adapters/persistence/profile/`).
- **The key.** The inputs stamp is one digest of the authority's logical generation, the invoice and usage-ratio store revisions, a digest of the profile record and the served language (`readiness_outcomes.py` in `src/cadrumo/application/ledger/`). A kept report is current only while that digest matches and the change log explains every counter step since it was computed with none touching its period.
- **Fallback, logged.** Any input change or unexplained counter step serves the live canonical check instead; the read logs why and keeps the new report, never over state newer than it was computed from. After a settled write, the session's refresh rechecks only the kept periods that went stale.
- **Who reads them.** Ledger status, preflight, the whole-ledger readiness view and Home's count of movements to fix. Tax calculation and filing never read them: aggregation, calculation, verification and export still decode the records and apply the readiness rule themselves (amended 2026-12-24: see the amendment of that date below for the kept row outcomes they may read).
- A reader of the profile's files without the key learns, per checked period, how many movements were checked and which issue codes attach to which transaction or invoice ids.

## Amendment 2026-12-12: kept outcomes prepared at sign-in, served as being prepared while stale

Authorized 2026-12-12 by the coordinator applying the operator's rulings of that day ("reads should be sub 0.5 seconds"; "a summary should be instant"); the operator may overrule it. It amends "Fallback, logged" in the amendment above for a session that keeps the background stored-answers refresh: there a Home read that finds a kept period stale does not run the live check, but starts or joins the refresh, logs why and serves the count of movements to fix as `being_prepared`; the refresh runs at sign-in and after store adoption too, covering every year the tally holds movements in. Where no refresh exists or it failed, the live canonical check stays the fallback. `2026-12-12-local-read-latency-adr` (amendment "stored answers prepared at sign-in") records the whole decision.

## Amendment 2026-12-24: calculation may read kept per-month row outcomes

Approved 2026-12-24 by the coordinator, on the person's instruction that calls be near-instant and that slowness be fixed at its root; the operator may overrule it. `2026-12-12-local-read-latency-adr` (amendment "calculation may read kept per-month row outcomes") records the whole decision, its guards, its conditions and the measurements.

- The clauses of this record under which aggregation, calculation, verification and export "still decode and classify the records they use" and "still decode the records and apply the readiness rule themselves" are amended: the IVA aggregation and the ledger readiness check a calculation runs may read what each month's rows were last found to bear, kept encrypted per month under the profile DEK and served only under the month stamp, authority generation, language and derivation-name guard. Every row outside that guard, and every row whose outcome reads another row, an invoice or the profile, is still decoded and classified at the call.
- What stands unchanged: tax calculation reads neither classification nor readiness from the plaintext index, and never reads the kept readiness reports. The plaintext index gains no column. The kept row outcomes are a custody record in the `ledger_readiness_reports` namespace, derived and rebuildable, not a count projection.
- A reader of the profile's files without the key learns only how many such objects are kept and how large each is.
