---
tags:
  - "#adr"
  - "#export-archive"
date: '2026-12-01'
related:
  - "[[2026-07-04-recipient-encryption-adr]]"
  - "[[2026-07-04-recipient-encryption-research]]"
supersedes:
  - '2026-07-04-recipient-encryption-adr'
modified: '2026-12-01'
body_schema: 'body-v2'
body_hash: 'sha256:e83d830bcd1d0eb583110e33c413442f70c78e0161dd1dc4e34344da55f8c669'
---
# `export-archive` adr: `Export archive replaces the review package` | (**status:** `accepted`)

## Problem Statement

The Modelo "review package" was framed as something the person prepares for
their gestor or accountant. Around it grew a recipient-fingerprint registry,
recipient encryption, Ed25519 signing and counter-signing, an encrypted
feedback round trip and runtime doors that verified packages, signatures and
receipts, all governed by `2026-07-04-recipient-encryption-adr`. Beside it, the
evidence-bundle export (`app modelo audit export`, operation
`modelo.audit.export`) wrote a second ZIP of the same declaration. On
2026-12-01 the operator ruled that this is condescending to a person who may
be a gestor, overcomplicated, and duplicated.

## Considerations

- Operator ruling of 2026-12-01: "export archive is what it should be called";
  scrub the "sending to gestor" framing; "keep plain zip only"; "export is a
  user choice so we shouldn't assume responsibility how the user will export
  it"; "no backwards compatibility"; "exports are for humans not machines";
  "delete duplicated behaviour. every functionality must be singular and
  reused".
- Profiles already store the retired features' secure objects and bucket
  events; a profile must still open and a full portable export must still
  classify every stored namespace.
- The profile's Ed25519 keypair also signs the calculation report PDF
  (`src/cadrumo/application/modelo/calculation_report_certification.py`).

## Considered options

- Keep the review package and only reword its text: rejected, it keeps the
  crypto and exchange machinery the ruling calls overcomplicated.
- Version the package format and keep the old verifier for existing files:
  rejected by "no backwards compatibility".
- Replace it with one plain export archive and delete every exchange,
  signing, encryption and duplicate export path: chosen.

## Constraints

- One Modelo archive export exists: the export archive. It is a plain,
  unencrypted, unsigned ZIP whose file names and contents are written for a
  person in their language; no internal identifiers, checksum manifests or
  machine descriptors are visible in it.
- Removed with no compatibility window: review-package signing,
  counter-signing, recipient encryption and decryption, feedback encryption
  and import, the trusted-recipient registry (`config collab`), the review
  package and signature and receipt verify doors (CLI and installation acts),
  and the evidence-bundle export. Old packages and envelopes need not verify.
- Product text makes no assumption about who receives an export or how it is
  sent; it gives no trusted-channel advice. A gestor or colaborador social is
  named only where official text names that legal role.
- Exception, kept: the profile's Ed25519 keypair and its secure-object
  namespace, because the calculation report signature and its verification
  use them.
- Kept so stored profiles still read: the retired secure-object namespace
  definitions and the retired bucket event types. Nothing writes them.
- Evidence-bundle audit reads (`app modelo audit view`, `check`) are removed
  as well: nothing in production ever produced a bundle, so under the same
  2026-12-01 rulings (test-only code is dead) the service, both verbs and
  their store reads go. The bundle namespace stays registered so stored
  profiles still open and a full profile export still carries its rows.
- The profile Ed25519 keypair is renamed the profile signing key; its stored
  namespace, object key, schema and encryption context do not change.
- The off-host evidence bar formerly called gestor mode is real behaviour and
  is renamed `CADRUMO_EVIDENCE_OFF_HOST_BARRED`, with no alias.

## Implementation

We will rename the review package to the export archive throughout (Spanish
"Archivo de exportación"), build it as a plain ZIP of the localized summary
and the official filing file under a readable localized name, expose it as
operation `modelo.export_archive.build` and command `app modelo export-archive
build`, and delete the removed paths with their adapters, composition,
commands, desktop and TUI doors, locale keys and tests. The operation contract
manifest is regenerated at landing.

## Rationale

The operator's ruling is the knockout criterion: one export, readable by a
person, with the delivery left to them. The only cryptographic part another
feature needs, the profile keypair, stays where that feature uses it.

## Consequences

- Fewer operations, commands, secure namespaces in use and locale keys; no
  key exchange for anyone to verify out of band.
- An archive carries no integrity or authenticity proof of its own; a person
  who needs one uses the signed calculation report.
- Existing review packages, signatures and envelopes can no longer be
  verified or opened by Cadrumo.
- This record supersedes `2026-07-04-recipient-encryption-adr`.
