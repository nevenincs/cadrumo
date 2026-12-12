---
tags:
  - '#adr'
  - '#local-read-latency'
date: '2026-12-12'
modified: '2026-12-12'
body_schema: 'body-v2'
body_hash: 'sha256:73d0447e19c33381632f84966284778add118b0bc9461dab3cb0958b970fbcb1'
related:
  - "[[2026-12-12-local-read-latency-adr]]"
  - "[[2026-07-05-ledger-latency-budget-adr]]"
  - "[[2026-10-22-ledger-tui-doors-authenticated-stored-reads-adr]]"
  - "[[2026-08-22-secure-storage-performance-hardening-adr]]"
  - "[[2026-11-10-ledger-statement-reference-adr]]"
  - '[[2026-10-22-ledger-tui-doors-ledger-read-cost-audit]]'
  - '[[2026-07-06-ledger-perf-optimization-research]]'
  - '[[2026-10-22-startup-performance-request-path-audit]]'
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
- Tax calculation does not read classification from the index: aggregation and filing still decode and classify the records they use.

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
