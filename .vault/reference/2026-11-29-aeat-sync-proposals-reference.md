---
tags:
  - '#reference'
  - '#aeat-sync-proposals'
date: '2026-11-29'
modified: '2026-11-29'
body_schema: 'body-v2'
body_hash: 'sha256:19d1a649dc81a20f4e6351dc93c75b28dc89177e48c0130f21ae0aaeab26c9fa'
related: []
---

# `aeat-sync-proposals` reference: `Review interaction, census staging and capture promotion paths`

## Summary

How Cadrumo today pauses an operation for a person's review, how the census keeps a remote read before adoption, and
where each live AEAT capture writes and promotes what it fetched. Static reading of the code at dev `75381d4f6c` on
2026-11-29; no run.

## Registered review interaction

- Interaction kinds are INPUT, CHOICE, REVIEW, APPLY and REJECT (`src/cadrumo/core/operations.py:171`). Only REVIEW is
  answerable; INPUT and CHOICE project as unsupported (`src/cadrumo/application/operations/observation.py:300`). Five
  shipped definitions declare REVIEW, among them `user-profile.censo-review`.
- `publish_review` stores the reviewed operand encrypted, journals a pending checkpoint holding only digests, and only
  then issues the response token to an in-memory broker
  (`src/cadrumo/application/operations/supervisor_context.py:51`,
  `src/cadrumo/application/operations/execution_context.py:311`).
- The bearer is process-local and single-use (`src/cadrumo/application/operations/projection_authority.py:87`); the
  runtime requires the responding actor to be the submitting session, and a new session or reattached operation cannot
  obtain it (`src/cadrumo_runtime/host/operation_review_management.py:35`).
- A response is whole-proposal APPLY or REJECT, checked against the proposal, baseline and effect digests
  (`src/cadrumo/application/operations/interactions.py:149`).
- A pending review has no timeout of its own; after owner loss the checkpoint can be re-entered, but the bearer is gone,
  so a response is refused (`src/cadrumo/application/operations/supervisor_reconciliation.py:288`).
- MCP stops waiting when an interaction is pending and never answers it automatically
  (`src/cadrumo_mcp/mcp/admitted_operations.py:309`); the desktop host reads only the review disposition
  (`native/desktop/src-tauri/src/shell/settle.rs:121`).

## Census staging pattern

- `user-profile.censo-review` acquires once, stores the observation, baseline and field intents as the reviewed operand,
  and publishes a review (`src/cadrumo/application/user_profile/censal_operation.py:542`).
- A later request names a stored capture by `captured_at` only, so no request can supply values AEAT never sent
  (`src/cadrumo/application/user_profile/censal_operation.py:235`, `:619`). Readback scans the journal's operands
  instead of keeping a second snapshot store (`src/cadrumo/application/user_profile/censal_readback.py:81`).
- Field intents are ADOPT or PRESERVE (`src/cadrumo/application/user_profile/censal_operation.py:118`); apply re-checks
  the baseline inside an irreversible section (`:677`, `:744`); a rejection applies nothing and keeps the operand
  (`:660`).
- The desktop answers per value by rejecting the whole review and re-submitting with `stored_observation` and the
  decided intents (`native/desktop/src-tauri/src/shell/user_profile/censo.rs:57`, `:278`).

## Capture writes and promotion

- Filed captures store artefacts content-addressed with byte count and sha256 and an observation manifest
  (`src/cadrumo/adapters/outbound/aeat/sede/observation_store.py:242`, `:318`).
- A matching justificante is saved and reconciled into the filing chain at capture time, with no person step
  (`src/cadrumo/application/live/filed_observation_persistence.py:235`, `:288`).
- The latest observation per period becomes a calculation observation (`src/cadrumo/application/live/filed_capture_finalizer.py:59`).
- The IVA wallet capture stores a computed reconciliation decision
  (`src/cadrumo/application/calculations/iva_wallet_reconciliation.py`).
- Dry runs (`live.filed-capture.bulk`, `live.filed-history.pull`) run the same funnel minus its writes and keep only
  counts and divergence notices (`src/cadrumo/application/live/filed_capture_accumulator.py:141`,
  `src/cadrumo/application/live/filed_data_capture.py:656`).
- Deferred observations exist only in memory inside the effect fence
  (`src/cadrumo/adapters/outbound/aeat/sede/filed_data_capture_port.py:94`); no manifest carries a pending-review state.
- Notification documents are fetched only for rows AEAT shows as read
  (`src/cadrumo/adapters/outbound/aeat/sede/notifications.py:564`).
