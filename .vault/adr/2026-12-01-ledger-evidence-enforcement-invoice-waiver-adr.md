---
tags:
  - '#adr'
  - '#ledger-evidence-enforcement'
date: '2026-12-01'
modified: '2026-12-12'
body_schema: 'body-v2'
body_hash: 'sha256:2e987a70a2b75541f05ddb1a27fdd46a845e9cb55fdbdac3c65e88c3cf52bb9d'
related:
  - "[[2026-06-10-ledger-evidence-enforcement-adr]]"
  - '[[2026-06-10-ledger-evidence-enforcement-research]]'
  - '[[2026-12-12-local-read-latency-adr]]'
  - '[[2026-12-12-local-read-latency-plain-index-columns-adr]]'
---

# `ledger-evidence-enforcement` adr: `invoice waiver` | (**status:** `proposed`)

## Problem Statement

A finished business bank charge, such as a bank fee, keeps the mark "Movimientos empresariales sin factura vinculada" for good. The mark comes from `awaits_invoice` (`src/cadrumo/domain/transactions/classification_effects.py:153`). That rule checks only the movement's lifecycle, direction, classification and invoice link. For many bank charges no invoice will ever exist, and the bank's statement is the document the law accepts. The ledger has no way to record either fact. Attaching the statement as a document does not clear the mark, so the person cannot finish such a row.

The fact must be stored on the movement. That makes it a persisted schema addition and a new legal claim in the registry, so it needs its own decision. `2026-06-10-ledger-evidence-enforcement-adr` does not cover it. Its Decision 2 governs only the evidence advisory, whose evidence is `purchase_invoice_evidence_id` or `attachment_ids`. It mentions a per-category "evidence-free escape hatch" only as future work, and it says nothing about `awaits_invoice`.

## Considerations

- Reglamento de facturación art. 3.2 (`src/cadrumo/_data/corpus/normatives/html/rd-1619-2012.html.extracted.md:100-104`): there is no obligation to issue an invoice for the services of LIVA art. 20.Uno.16.º and 18.º, letters a) to n). Two exceptions apply:
  - (a) the service is located in Spain or another member state and is subject and not exempt;
  - (b) the service is located in Spain, Canarias, Ceuta or Melilla, is subject but exempt, and is performed by a provider other than an insurer, fund manager, pension fund manager, securitisation fund or credit entity (line 102).
  A credit entity's exempt fee therefore needs no invoice. A subject, non-exempt fee does need one.
- Reglamento art. 3.1.a (lines 93-94) alone does not ground the case. It excepts the cases of art. 2.2 (line 74), and a business recipient is one of them.
- RD 1619/2012 art. 2.2, the approving decree itself and not the Reglamento it approves (line 9): "Los gastos y deducciones por operaciones realizadas por entidades de crédito podrán justificarse a través del documento, extracto o nota de cargo expedido por la entidad en el que consten los datos propios de una factura salvo su número y serie." This covers expenses only, charged by a credit entity, on a document that carries the invoice data except number and series.
- Neither provision applies to income. Both apply only to OUTGOING movements.
- Transactions already store the exemption article (`src/cadrumo/domain/transactions/models.py:660`), from the registry vocabulary that declares `art_20_uno_16` and `art_20_uno_18` (`src/cadrumo/_data/registry/aeat/facts/0098-iva-statutory-schema-vocabulary.toml:93-119`).
- The registry declares no legal id for either provision. `src/cadrumo/_data/registry/aeat/legal/iva.toml:1782-1900` declares only `rd-1619-2012:art-6`, `art-6.1.a`, `art-6.1.d`, `art-6.1.i`, `art-7` and `disp-adicional-4`. Those ids address articles of the Reglamento.
- Operator rulings already in force: every fact is editable by hand, and an explicit operator attestation is sufficient where the law allows it.

## Considered options

- **Exclude exempt IVA categories from `awaits_invoice`.** Rejected. `domestic_exempt` also covers exempt operations that still require an invoice: Reglamento art. 3.1.a lists 20.Uno.2.º-5.º, 15.º, 20.º, 22.º, 24.º, 25.º and 28.º (line 94). It would silence rows that are truly missing invoices.
- **A free-text note on the movement.** Rejected. Notes carry no typed value, legal reference or provenance, and the readiness rule cannot read them.
- **An explicit per-movement attested fact with two typed values, each grounded in its provision.** Chosen.

## Constraints

- The fact has exactly two values:
  - `no_invoice_issued`: "no invoice exists for this charge";
  - `statement_is_justificante`: "the statement is the justificante".
- Each value is offered only where its provision supports it:
  - `no_invoice_issued`: OUTGOING movements classified BUSINESS or MIXED whose stored `exemption_article` is `art_20_uno_16` or `art_20_uno_18`.
  - `statement_is_justificante`: OUTGOING movements classified BUSINESS or MIXED.
  - Neither value is offered on INCOMING movements.
- The person attests the credit-entity condition. The attestation is recorded with the fact, and the ledger does not infer it from the counterparty name.
- The fact carries actor and time provenance and its registry legal reference. It is written, changed and cleared only through the ledger's revision-guarded write path, with an `edit_lineage` entry and a bucket event that carries no private value.
- The fact does not satisfy the evidence advisory of `2026-06-10-ledger-evidence-enforcement-adr`. Attaching the statement remains the evidence path. This ADR leaves that advisory unchanged.
- Surfaces render the served values, conditions and legal references. They hold no copy of the conditions.

## Implementation

We will add an attested invoice waiver to the movement and honour it in the one rule that decides whether a movement waits for its invoice.

- Domain:
  - Add `Transaction.invoice_waiver`: a strict frozen record of `kind` (`no_invoice_issued` | `statement_is_justificante`), `attested_by`, `attested_at`, `legal_ref`, and the attested credit-entity condition. Its default is `None`, so stored movements load unchanged.
  - Validation refuses a kind outside its conditions, and refuses `no_invoice_issued` without a stored `art_20_uno_16` or `art_20_uno_18` exemption article.
- Rule: `awaits_invoice` gains the waiver as an input and returns false when a waiver is stored. The readiness readers, list readers and the generated `AWAITING_INVOICE` frontend contract take it through that rule alone.
- Write path: the ledger manual update gains a set or clear of the waiver, guarded by the current revision. The read projection serves:
  - the stored waiver;
  - for each kind, whether it is offered and why not, with its legal reference.
- Registry:
  - Add `rd-1619-2012:art-3.2` for the Reglamento art. 3.2.
  - Add a distinct id for the approving decree's own article, for example `rd-1619-2012:rd-art-2.2`, so that it cannot be read as Reglamento art. 2.2.
  - Each entry gets its corpus reference into `rd-1619-2012.html` and its required text, and is reviewed in the usual way.
  - Prove the edit with `just check-registry` and `just check-registry-gate`, then publish with `just registry-publish-authority-if-authority-stale`.
  - Report the registry edit, publication and runtime adoption separately.
- Desktop: the Factura cell of a movement that waits for its invoice offers the two values with their served references. Choosing one stages it as an ordinary change for the review.
- Operations whose schema changes are the ledger manual update and the ledger review read projection, plus the generated frontend ledger contracts. The operation contract manifest is regenerated at landing.
- Today the "Exenta" IVA calculation (`ledger.classify.iva-derive`, `src/cadrumo/application/ledger/llm_classification.py:736`) writes the IVA category and figures but not `exemption_article`. That article is set only by editing the classification field (`src/cadrumo/application/ledger/classify_patch.py:142`). So `no_invoice_issued` is first offered after the person records the article. Whether the calculation should also ask for the article is a separate change; this ADR does not settle it.

## Rationale

The chosen fact clears the mark only where an official provision says no invoice is owed, or says the statement takes the invoice's place. Keying the first value to the stored exemption article keeps it within Reglamento art. 3.2. Excluding exempt categories wholesale would not. Recording the credit-entity condition as an attestation follows the operator's ruling that an explicit attestation is sufficient, and it keeps the claim visible and reversible. Keeping the statement attachment as the evidence path leaves the accepted evidence advisory intact.

## Consequences

- Benefit: bank fees and similar charges can be finished, with the legal basis on the record.
- Accepted cost: a new persisted field, a schema change to two ledger operations, and two new registry legal entries that must be published.
- `no_invoice_issued` is unavailable until the movement records its exemption article.
- Reconsider if the Reglamento art. 3.2 or decree art. 2.2 wording changes, or if the evidence advisory is later raised to blocking for these categories.

## Amendment 2026-12-12: readiness stored at write

Accepted 2026-12-12 by the operator; `2026-12-12-local-read-latency-plain-index-columns-adr` (amendment 2026-12-12) owns it. `awaits_invoice` stays the one rule. Its outcome is now stored with each row as a readiness enumeration in the plaintext index, computed at write; setting or clearing a waiver, and any linked-input or authority generation change, recomputes it, and a read reports an outcome computed before such a change as stale. The ledger summary counts those stored outcomes with SQL instead of calling the rule per row.
