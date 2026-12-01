// The documents a ledger movement or a catalogue invoice holds, worked out
// the way the backend's review queue works them out, for the fixtures that
// stand in for it.

import type { JsonObject } from "../shell/ledger";
import type { FixtureLedger, FixtureMovement } from "./fixtures/ledger";

/** The evidence and attachment ids the movements hold: a document attached
 * to a movement no longer waits in the review queue. */
export function heldReferences(
  movements: readonly FixtureMovement[],
): ReadonlySet<string> {
  return new Set(
    movements.flatMap(({ transaction }) => [
      ...(transaction.purchase_invoice_evidence_id
        ? [transaction.purchase_invoice_evidence_id]
        : []),
      ...transaction.attachment_ids,
    ]),
  );
}

/** `ledger.invoice.attach_document` for a document kept as evidence: the
 * invoice keeps it as its own, and it leaves the review queue. `kept` holds
 * the evidence ids catalogue invoices keep. */
export function attachDocument(
  ledger: FixtureLedger,
  kept: Set<string>,
  profileId: string,
  request: JsonObject,
): JsonObject {
  const invoice = ledger.invoices.find(
    (found) => found.invoice_id === request.invoice_id,
  );
  const record = ledger.evidence.find(
    (found) => found.evidence_id === request.evidence_id,
  );
  if (!invoice || !record) throw new Error("not_found");
  const already = kept.has(record.evidence_id);
  kept.add(record.evidence_id);
  return {
    profile_id: profileId,
    invoice_id: invoice.invoice_id,
    attachment_id: record.attachment_id,
    already_linked: already,
  };
}
