# Reconciliation, filing disposition, and result summaries

[Technical overview](../architecture.md) · [Article index](catalogue.md) · [Snapshot and reading guide](../reading-guide.md)

> This page describes the analyzed source snapshot. Its findings and limitations are not a certification of the current branch.

> History: until 2026-12-01 the analyzed source also contained the review package, its signing, recipient encryption, trusted-recipient registry and feedback exchange, and the evidence bundle service. Those features were removed and are not current behavior; the file lists on this page record what the snapshot contained.

**Topic:** [Modelo work and revision lifecycle: calculation, export and filing](../topics/modelo-work-calculation-and-filing.md)

<!-- preserved:article -->
**Scope:** 15 implementation files under `src/cadrumo/application/modelo`, totaling 5,162 lines, 218,497 bytes, and 46,356 measured proxy tokens. All nine bounded-reader pages were read in sequence, covering each assigned range. Static inspection only: no application import or execution and no tests run. The manifest's token figure is an `o200k_base` proxy.

## Capabilities and mechanisms

Post-filing reconciliation compares a work unit and its persisted calculation against either a local AEAT justificante PDF or a filed declaration PDF. Both paths check modelo, period, exercise year, and active-profile tax identifier. Justificantes also compare the printed payment/refund total with the registry-declared result casilla and its tolerance. A missing comparison target, persisted revision, receipt total, or identity anchor is recorded as an advisory; it does not silently convert an identity-only match into a claim that the amount was checked. Parse failures become a typed refusal rather than exposing parser exception text. File and secure-byte entrypoints (`src/cadrumo/application/modelo/reconciliation.py`), shared identity comparison (`src/cadrumo/application/modelo/reconciliation.py`), receipt-total reconciliation (`src/cadrumo/application/modelo/reconciliation.py`)

Declaration-level comparison is currently enrolled for Modelos 100, 111, 130, 190, 303, and 390. Other declaration targets are refused before the PDF is opened. Enrolled cases compare numeric extracted values against the persisted revision using the registry's verification policy: required computed casillas are checked even if absent in the filing, optional `reconcile_when_present` casillas are compared only when present on both sides, and export-exempt or non-printing values are excluded. Decimal and integer observations participate; booleans and text do not. Differences are typed as mismatched, missing-in-filed, or extra-in-filed, sorted deterministically, and value-bearing records require registry legal and source references. Provisional extraction profiles produce a manual-verification advisory. Enrolled model gate (`src/cadrumo/application/modelo/reconciliation.py`), registry-scoped declaration comparison (`src/cadrumo/application/modelo/reconciliation.py`), numeric casilla comparison (`src/cadrumo/application/modelo/reconcile_casilla.py`), grounded persisted diff contract (`src/cadrumo/application/modelo/reconciliation_records.py`)

The local PDF path never contacts AEAT and reads an already-persisted calculation revision rather than recalculating. A second path accepts justificante bytes from a same-profile secure capture and does not write a plaintext file. Both prepare a report, encrypted reconciliation record, and compact `MODELO_RECONCILED` bucket event, then persist the record and event atomically in one unit of work. The detailed record keeps the registry references in force at comparison time; the event keeps verdict and counts, with a visibly shortened evidence path to fit its payload limit. Atomic report/event preparation (`src/cadrumo/application/modelo/reconciliation.py`), encrypted record and persistence boundary (`src/cadrumo/application/modelo/reconciliation_records.py`), secure justificante pull checks (`src/cadrumo/application/modelo/reconciliation_pull_operation.py`)

Registered operations let an operator import local evidence, reconcile a previously captured justificante, and list reconciliation history. Import and pull resolve the exact profile/work unit, pin the operation authority, and mark a persistence phase uncertain before attempting the atomic write; their public result is released only when its terminal receipt proves a successful update. Pull additionally checks that capture bucket, modelo, year, and period match the selected work unit. The list operation returns a whole-profile or per-work-unit history with verdict, diff count, actor, time, and source path, in canonical order; it does not return the detailed diff rows through this particular projection. Import write and receipt boundary (`src/cadrumo/application/modelo/reconciliation_import_operation.py`), pull target matching and persistence (`src/cadrumo/application/modelo/reconciliation_pull_operation.py`), history result validation (`src/cadrumo/application/modelo/reconciliation_list_operation.py`)

Registry discovery exposes registry-backed model codes, a support matrix, model descriptions, period tokens, casilla lists/details, bindings, and formulas. Queries run through the caller's pinned authority. An `as_of` value is rejected on an unscoped request instead of being accepted and ignored; the filing-year-scoped forms are the ones that can honor historical validity. A shared required-input helper separately defines which manually typed required casillas verification expects, excluding casillas supplied by repeated detail rows. Pinned query boundary and scope guard (`src/cadrumo/application/modelo/registry_discovery.py`), registry support matrix (`src/cadrumo/application/modelo/registry_discovery.py`), manual-input requirement rule (`src/cadrumo/application/modelo/required_inputs.py`)

Result presentation and filing disposition are kept separate. The headline summary selects result-to-pay/refund totals and key figures from registry verification expectations, emits only values present in the persisted revision, and resolves labels in the requested output language. The disposition resolver validates the revision's casilla map against the work unit's selected registry revision before deriving the fichero declaration type. It applies Modelo 303 refund rules and positive-payment choices in one shared result used by export and cross-period carry: REDEME enrollment resolves eligible negative periods to refund; a non-REDEME filer must opt in to refund for the year's final period; unsupported payment choices and ineligible elections refuse. Registry-derived result summary (`src/cadrumo/application/modelo/result_summary.py`), validated disposition entrypoint (`src/cadrumo/application/modelo/result_disposition_resolution.py`), payment and refund election gates (`src/cadrumo/application/modelo/result_disposition_resolution.py`)

## Knowledge, safety, and implementation assessment

The sources of truth here are registry-declared casillas, expectations, tolerances, and legal/source references; persisted work revisions and filed observations; the active profile; and secure capture snapshots. The parser and persistence interfaces are ports, so this slice does not establish PDF extraction accuracy or the concrete storage adapter's implementation. The reconciliation comments identify provisional declaration extraction profiles and the need to manually compare their values against printed documents. The secure-byte path handles justificantes only; filed declarations captured through the separate sweep already have observation values used by the pulled-filing comparison documented in [Modelo projections, queries, and quickfile](080-modelo-projections-queries-quickfile-and-recipient-encryption.md).

Several boundaries merit cross-module verification. `resolve_modelo_result_disposition` intentionally resolves the registry snapshot using its caller-supplied `period` while the work unit has its own period; its comment says the two are expected to agree but that this boundary does not prove it. Call sites should establish equality before relying on period-sensitive refund eligibility. Reconciliation records retain a full source path while the event shortens it; the whole-profile history projection also publishes that path, so paths containing usernames or private directory names can be disclosed to an authorized reader. Finally, record history rechecks revision carry against current authority; a later registry revision mismatch can make old entries refuse to list, even though the stored record preserves its original grounding. Caller-period resolution (`src/cadrumo/application/modelo/result_disposition_resolution.py`), full source reference storage (`src/cadrumo/application/modelo/reconciliation_records.py`), history carry check (`src/cadrumo/application/modelo/reconciliation_records.py`)

The strongest local controls are deterministic registry-scoped comparison, disclosure of unverified anchors and missing totals, mandatory grounding on value diffs, atomic record/event co-write, and target checks on secure pulls. No tests are included among the assigned files, so none of the claimed behavior was exercised in this pass.

## Complete assigned-file coverage

All 15 assigned source files were read completely through pages 1–9.

- reconcile_casilla.py (`src/cadrumo/application/modelo/reconcile_casilla.py`)
- reconciliation.py (`src/cadrumo/application/modelo/reconciliation.py`)
- reconciliation_import_operation.py (`src/cadrumo/application/modelo/reconciliation_import_operation.py`)
- reconciliation_list_operation.py (`src/cadrumo/application/modelo/reconciliation_list_operation.py`)
- reconciliation_parsing.py (`src/cadrumo/application/modelo/reconciliation_parsing.py`)
- reconciliation_pull_operation.py (`src/cadrumo/application/modelo/reconciliation_pull_operation.py`)
- reconciliation_records.py (`src/cadrumo/application/modelo/reconciliation_records.py`)
- registry_discovery.py (`src/cadrumo/application/modelo/registry_discovery.py`)
- required_inputs.py (`src/cadrumo/application/modelo/required_inputs.py`)
- result_disposition_resolution.py (`src/cadrumo/application/modelo/result_disposition_resolution.py`)
- result_summary.py (`src/cadrumo/application/modelo/result_summary.py`)
- result_summary_payload.py (`src/cadrumo/application/modelo/result_summary_payload.py`)
- review_package.py (`src/cadrumo/application/modelo/review_package.py`)
- review_package_collab_audit.py (`src/cadrumo/application/modelo/review_package_collab_audit.py`)
- review_package_counter_sign.py (`src/cadrumo/application/modelo/review_package_counter_sign.py`)
<!-- /preserved:article -->
