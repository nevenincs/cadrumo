# Modelo revision persistence and inventory

[Technical overview](../architecture.md) · [Article index](catalogue.md) · [Snapshot and reading guide](../reading-guide.md)

> This page describes the analyzed source snapshot. Its findings and limitations are not a certification of the current branch.

> History: until 2026-12-01 the analyzed source also contained the review package, its signing, recipient encryption, trusted-recipient registry and feedback exchange, and the evidence bundle service. Those features were removed and are not current behavior; the file lists on this page record what the snapshot contained.

**Topic:** [Modelo work and revision lifecycle: calculation, export and filing](../topics/modelo-work-calculation-and-filing.md)

<!-- preserved:article -->
**Scope:** 15 implementation files under `src/cadrumo/application/modelo`, totaling 5,376 lines, 233,394 bytes, and 47,303 measured proxy tokens. All nine bounded-reader pages were read in sequence, covering every assigned range. This is static inspection only; the application was not imported or executed and no tests were run. The token count is the manifest's `o200k_base` proxy.

## Capabilities and mechanisms

The revision persistence helpers form the local calculation and filing write boundary. Calculation revisions are content-addressed from inputs, row data, result values, source issues and source-mesh provenance. A new revision, advanced work-unit pointer, event, and optional caller side effects are saved with revision guards as one write; a duplicate result still uses guarded pointer and side-effect handling. The event carries provenance counts and a stable digest, leaving full observation and provenance detail on the revision. Content-addressed calculation persistence (`src/cadrumo/application/modelo/revision_persistence.py`), source-mesh event trace (`src/cadrumo/application/modelo/revision_persistence.py`), atomic new-revision writes (`src/cadrumo/application/modelo/revision_persistence.py`)

`persist_filed_revision` is an internal local filing transition, not an AEAT submission. It rechecks the exact granting verification report and fresh catalogue baselines, changes the revision to `PRESENTADO`, creates a local filing record with AEAT confirmation still `PENDIENTE`, and co-commits supersession, work-unit pointer, participation index, filing observations, events, and any Modelo 303 annual prorrata settlement. The observations are explicitly `app_filing` and do not satisfy the gate for external official filing evidence. Local record status (`src/cadrumo/application/modelo/revision_persistence.py`), current granting-report gate (`src/cadrumo/application/modelo/revision_persistence.py`), atomic filing transition (`src/cadrumo/application/modelo/revision_persistence.py`)

The revision inventory operation gives an authorized caller IDs, work-unit IDs, states and creation times without calculation values. It supports one-work-unit or profile-wide listing; access scope comes from the addressed persisted work unit, and unfiltered listing requires period-independent authorization. The adjacent access resolver similarly derives a single period from the target revision or filing instead of trusting an ID alone. Revision inventory projection and executor (`src/cadrumo/application/modelo/revision_inventory_operation.py`), filtered/profile-wide authorization (`src/cadrumo/application/modelo/revision_inventory_operation.py`), revision-to-work-unit scope derivation (`src/cadrumo/application/modelo/revision_operation_access.py`)

Filing replay reconstructs the flat inputs from the persisted revision without rerunning formulas. It preserves stored operator inputs and binding/relation overrides; safely recovers some bound values into their declared binding channel; recreates Modelo 349 indexed rows and Modelo 232 positional row casillas; and can supply zeroes only for active, economic-activity-conditional relations whose source model the canonical profile applicability resolver says is not applicable. Stored relation overrides win. A missing registry snapshot yields no synthesized informational or applicability values, leaving replay quality dependent on downstream export gates. Replay precedence (`src/cadrumo/application/modelo/revision_replay_inputs.py`), bound channel recovery (`src/cadrumo/application/modelo/revision_replay_inputs.py`), 349/232 row replay (`src/cadrumo/application/modelo/revision_replay_inputs.py`), narrow applicability zeroes (`src/cadrumo/application/modelo/revision_replay_inputs.py`)

## Knowledge, safety, and implementation assessment

The product facts come from registry snapshots, persisted calculation revisions and verification reports, and work-unit/profile state. The strongest controls here are exact-profile and revision-coordinate checks, compare-and-swap writes, and atomic calculation/file co-commits.

Confirm that callers bind the correct work-unit/revision pair. No assigned test files were present, so behavior remains unexercised here.

## Complete assigned-file coverage

All 15 assigned source files were read completely through pages 1–9.

- review_package_exchange_operation.py (`src/cadrumo/application/modelo/review_package_exchange_operation.py`)
- review_package_exchange_operation_ports.py (`src/cadrumo/application/modelo/review_package_exchange_operation_ports.py`)
- review_package_feedback.py (`src/cadrumo/application/modelo/review_package_feedback.py`)
- review_package_operation.py (`src/cadrumo/application/modelo/review_package_operation.py`)
- review_package_recipient_encryption.py (`src/cadrumo/application/modelo/review_package_recipient_encryption.py`)
- review_package_recipient_operations.py (`src/cadrumo/application/modelo/review_package_recipient_operations.py`)
- review_package_recipient_registry.py (`src/cadrumo/application/modelo/review_package_recipient_registry.py`)
- review_package_recipient_registry_ports.py (`src/cadrumo/application/modelo/review_package_recipient_registry_ports.py`)
- review_package_signing.py (`src/cadrumo/application/modelo/review_package_signing.py`)
- review_package_signing_ports.py (`src/cadrumo/application/modelo/review_package_signing_ports.py`)
- review_package_text.py (`src/cadrumo/application/modelo/review_package_text.py`)
- revision_inventory_operation.py (`src/cadrumo/application/modelo/revision_inventory_operation.py`)
- revision_operation_access.py (`src/cadrumo/application/modelo/revision_operation_access.py`)
- revision_persistence.py (`src/cadrumo/application/modelo/revision_persistence.py`)
- revision_replay_inputs.py (`src/cadrumo/application/modelo/revision_replay_inputs.py`)
<!-- /preserved:article -->
