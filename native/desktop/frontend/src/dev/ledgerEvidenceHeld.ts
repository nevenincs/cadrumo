// The documents a ledger movement holds, worked out the way the backend's
// review queue works them out, for the fixtures that stand in for it.

import type { FixtureMovement } from "./fixtures/ledger";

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
