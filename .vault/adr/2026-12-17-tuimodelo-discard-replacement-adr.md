---
tags:
  - '#adr'
  - '#tuimodelo'
date: '2026-12-17'
modified: '2026-12-17'
body_schema: 'body-v2'
body_hash: 'sha256:a0b77ee73e2838fc7dad7e4e1fa826530ad161d913b7202a402029846787553f'
related:
  - "[[2026-09-07-tuimodelo-reference]]"
  - "[[2026-09-07-tuimodelo-work-creator-adr]]"
  - "[[2026-07-24-evidence-revision-identity-adr]]"
---

# `tuimodelo` adr: `a new declaration replaces a discarded one` | (**status:** `accepted`)

## Problem Statement

Discarding a work unit locked its modelo and period for good. The unit's identity came
from its coordinates alone, so creating the period again resolved to the discarded unit
and was refused, and no other verb could reopen it. A filer who discarded a draft to
start again could no longer prepare that return in the application.

## Considerations

- Work-unit identity is content-addressed over profile, modelo, year, period and
  registry revision, and re-creation was refused (`2026-09-07-tuimodelo-reference`).
- Refusal at create was ruled to stop a discarded unit being handed back as usable, and
  was described there as an honest dead end (`2026-07-24-evidence-revision-identity-adr`).
- The discarded unit and its events are audit history and must stay readable.
- Stored unit identities are referenced by calculations, filings and events, so they
  cannot change.

## Considered options

- **Keep the refusal.** Rejected: a mistaken discard costs the filer the period.
- **Reopen the discarded unit.** Rejected: it erases the terminal state the audit record
  states.
- **A new unit that replaces the discarded one.** Chosen: the period opens again and the
  history stays as it was.

## Constraints

- Authorized by the operator on 2026-12-17, option "New unit replaces it".
- A discarded unit is never returned by creation, never reopened and never changed.
- At most one unit replaces a given discarded unit, and it has the same profile, modelo
  and period.
- The refusal at create in `2026-07-24-evidence-revision-identity-adr` and
  `2026-09-07-tuimodelo-work-creator-adr` no longer applies. Their other rulings stand.

## Implementation

We will let creation for a modelo and period whose unit was discarded open a new unit
that names the one it replaces, in the unit and in its creation event, committed
together as creation already is. The replaced unit's identifier enters the new unit's
identity only when there is one, so every stored identifier keeps its value and periods
locked before this decision open without migration. Repeated discards form a chain.

Readers that resolve the unit of a period use the one in use; a discarded unit is read by
its identifier or as history, or where a period has nothing else. Refusals on a discarded
unit offer the creation of its replacement. A filing recorded only locally from a
discarded unit no longer marks the period as filed in the calendar; one AEAT confirmed
still does.

## Rationale

It is the only option that gives the filer the period back and keeps the discard as a
recorded, terminal act. Deriving the identity from the replaced unit keeps creation
deterministic and repeatable without a separate counter.

## Consequences

- Coordinates no longer identify one unit. Code that needs the unit of a period asks the
  catalogue for the one in use instead of deriving the identifier.
- A period can hold several units, of which at most the last is in use per registry
  revision.
- A local filing of a discarded unit still supplies later periods until the replacement
  is filed. Reconsider if filers discard declarations they have recorded as filed.
