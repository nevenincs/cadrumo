---
tags:
  - '#adr'
  - '#aeat-sync-proposals'
date: '2026-11-29'
modified: '2026-11-29'
body_schema: 'body-v2'
body_hash: 'sha256:9f2dedfb3a405e3c5094728ad33830f24d68c85196cb5caeca04c6d03998c1a7'
related:
  - "[[2026-10-29-desktop-aeat-sync-adr]]"
  - "[[2026-08-11-tui-architecture-adr]]"
  - "[[2026-10-10-mcp-parity-approval-step-adr]]"
  - "[[2026-10-12-mcp-parity-agent-inside-the-signed-in-profile-adr]]"
  - '[[2026-11-29-aeat-sync-proposals-reference]]'
---

# `aeat-sync-proposals` adr: `Sync captures become proposals the person decides` | (**status:** `proposed`)

## Problem Statement

The operator ruled on 2026-11-29 that AEAT synchronisation is one way, AEAT to local Cadrumo, and that the person
decides what is synced and, for what was fetched, what is accepted, rejected, overwritten or kept, reviewing every
proposal before it changes local records (`2026-10-29-desktop-aeat-sync-adr`, amendment 2026-11-29, which defers the
mechanism to this record). Today every live capture writes evidence and promotes it at once: a matching justificante
becomes a filing-chain entry (`src/cadrumo/application/live/filed_observation_persistence.py:288`), the latest filed
observation per period becomes a calculation observation (`src/cadrumo/application/live/filed_capture_finalizer.py:59`),
and the IVA wallet capture stores a reconciliation decision
(`src/cadrumo/application/calculations/iva_wallet_reconciliation.py`). No staged state exists, and dry runs keep
nothing (`src/cadrumo/application/live/filed_capture_accumulator.py:141`).

## Considerations

- The registered REVIEW interaction is whole-proposal apply or reject, and its response bearer is process-local and
  bound to the submitting session (`src/cadrumo/application/operations/supervisor_context.py:51`,
  `src/cadrumo_runtime/host/operation_review_management.py:35`). A restart loses it, and a person cannot answer a review
  an agent session submitted (`2026-08-11-tui-architecture-adr`).
- Answering another session's interaction was refused because a waiting operation holds its subject with no person
  guaranteed to come (`2026-10-10-mcp-parity-approval-step-adr`, rejected).
- The census already works around both limits: it keeps the remote read as an operand, rejects the whole review and
  re-submits with `stored_observation` and per-field intents
  (`src/cadrumo/application/user_profile/censal_operation.py:235`,
  `native/desktop/src-tauri/src/shell/user_profile/censo.rs:57`).
- The agent exists only inside the person's sign-in and must not be stifled, and the person approves or rejects
  (operator rulings 2026-11-29; `2026-10-12-mcp-parity-agent-inside-the-signed-in-profile-adr`, amendment 2026-11-29).
- A fresh profile's first history sync yields hundreds of new items, and a repeated sync must not re-ask settled items.

## Considered options

- **Registered REVIEW interaction per capture.** Rejected: whole-proposal only, the bearer does not survive a restart,
  and an agent-submitted capture could never be decided by the person.
- **Cross-session interaction answered by the person.** Rejected on the grounds recorded in
  `2026-10-10-mcp-parity-approval-step-adr`: an operation would hold its subject waiting for a person who may never come.
- **Capture keeps evidence and writes a proposal; a separate person operation decides per item.** Kept.
- **Frontend-side staging.** Rejected: decisions and classification are tax-relevant state and belong to the backend.

## Constraints

- A capture never promotes: it keeps evidence and writes a proposal. Promotion runs only from a person's decision.
- The decide operation is a person act: CLI, TUI and desktop may submit it; MCP refuses it like `auth.credential.save`.
- Every item decision is recorded with its evidence digests; rejected, kept-local and superseded items keep their
  evidence. That evidence is taxpayer data: it is enrolled in the reset and deletion inventories and legal-hold
  snapshots, and superseded evidence follows the retention rule ruled below.
- A decision is remembered by item key and fetched digest. A later capture that fetches the same bytes for an item the
  person rejected or kept local does not reopen it; a changed remote value or a changed local value does.
- Undecided is a state of its own everywhere. Overview, calendar, AEAT sync status, Modelo readiness and the
  cross-period resolvers distinguish fetched and awaiting a decision from never captured and from adopted. An undecided
  proposal never feeds a calculation, and verification reports a prior value waiting in a proposal rather than missing.
- Notification documents keep their legal guard unchanged: a document is fetched only for a notification AEAT already
  shows as read (`src/cadrumo/adapters/outbound/aeat/sede/notifications.py:564`), independent of proposals, and no
  selection or standing choice can widen it.
- Until a family moves onto proposals, its capture keeps promoting at once, and every frontend's result says per family
  which mode applied ("saved directly" or "proposed"). No surface claims a review that did not happen.
- Nothing is sent to AEAT. The census keeps its own reviewed flow and may join later without a new rule.

## Implementation

We will make every live AEAT capture keep what it fetched as evidence and write one proposal, serve proposals through a
local read, and apply the person's decisions through one person-only operation.

- **Capture.** Evidence is kept as today (artefacts content-addressed with digest and byte count, the observation
  manifest with source and capture time). The proposal lists items, each with a stable item key (family, modelo, year,
  period, and field or document), the fetched value or document digest, the local value and revision it was compared
  with, and a backend classification `new`, `identical`, `differs` or `conflicts_with_local`. The capture settles
  normally and returns counts per class, the proposal reference and its mode.
- **`live.sync.proposals`** (local read, every frontend) serves open proposals and items with classification, evidence
  summary and the decisions allowed per item.
- **`live.sync.decide`** (person act) takes a proposal reference and decisions either per item (`accept`,
  `overwrite_local`, `keep_local`, `reject`) or in bulk by class and scope (for example every `new` item of one family
  and year) in the same request; bulk decisions are expanded and recorded per item. Each item re-checks the local
  revision recorded in the proposal; a changed local value refuses that item as `local_changed_since_fetch`. Accepted
  items run the family's existing promotion code, unchanged, called from decide instead of from capture. The operation
  journals per item; an interrupted decide leaves its unfinished items `UNKNOWN` and is re-runnable under the same
  request identity. Per family the implementation names which stores an accepted item touches and which writes
  co-commit and which are sequential; atomicity is claimed only where the repository provides it (hypothesis for the
  plan: filed declarations touch the observation manifest, filing-chain reconciliation and calculation observations).
- **Lifecycle.** A proposal has no expiry. A newer capture supersedes an older undecided item for the same key, recorded
  as superseded with its evidence kept. Decided proposals stay readable as history.
- **Persistence.** Two secure namespaces (proposals and decisions) with their own schema and associated-data
  identities; observation manifests gain the state `proposed`, `adopted` or `superseded`. Write-path censuses, reset and
  deletion inventories and legal-hold snapshots enrol them.
- **Relay for person steps.** The desktop shows one "needs you" tray fed only by backend reads: open proposals and the
  setup handoff's `next_step`. The agent can run captures (creating proposals) and start AEAT sign-in; when a person
  step completes (access saved, decision applied) the desktop posts a resume into the conversation and the agent
  re-reads the backend. No operation waits across sessions and no bearer leaves its process.
- **CLI parity.** Proposals and decide have commands, with decisions from a file or interactive prompts.
- **Proof.** Per family: with every item accepted, profile state after capture and decide equals today's capture on the
  existing fixtures; and today's capture output is the oracle for each accepted item's promoted result.
- **Order.** The mechanism with filed declarations and justificantes; then IVA wallet history and cartera; then
  notifications, documents, expedientes and identity checks.

**Open for the operator's ruling.**

1. Standing choice: may the person's selection carry a standing choice such as "adopt identical and new without asking,
   ask only for differs and conflicts"? Either way every item is still recorded and shown afterwards.
2. The agent's role: (a) decide stays a person act, and the agent may attach a non-binding recommended decision set
   with reasons to a proposal, which the person applies or edits in one step; or (b) under a standing choice the agent
   may itself decide `new` and `identical` items, while `differs` and `conflicts_with_local` always wait for the person.
3. Retention of superseded evidence: kept as long as the profile's other filed evidence (removed only by profile reset
   or deletion), or for a fixed period.

## Rationale

Splitting fetch from decision is the only option that survives restarts, lets the person decide what an agent fetched,
gives per-item and bulk decisions, and keeps evidence for every outcome, while reusing each family's existing promotion
code unchanged. It generalises the census's own workaround instead of extending the session-bound interaction that the
rejected approval-step decision refused to widen.

## Consequences

- Synced values stop reaching calculations until the person decides, so readiness and verification gain an "awaiting
  your decision" state, and a first sync on a fresh profile needs one bulk decision.
- Every family's capture changes behaviour as it moves; until then it reports "saved directly".
- Two new encrypted stores and a manifest state add persistence surface that the inventories and censuses must cover.
- Reconsider if a family's promotion cannot be separated from its capture without changing the promoted result.
