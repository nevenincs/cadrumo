// The fields the backend names unread for one side of a reading, worked out
// the way it works them out, for the fixtures that stand in for it.

import type { LabelReadingFallbackProjectionV1 } from "../shell/ledgerDocumentContract";
import type {
  EvidenceReviewUnreadFieldsProjection,
  InvoiceDraftProjectionV1,
  UnreadConfirmField,
} from "../shell/ledgerDocumentReviewContract";
import type { InvoiceKind } from "../shell/ledgerInvoiceContract";

/** The confirm's needs for `kind`, then the figures the reading reported
 * it could not finish and that are still empty. */
export function unreadFields(
  draft: InvoiceDraftProjectionV1,
  fallback: LabelReadingFallbackProjectionV1 | null,
  kind: InvoiceKind | null,
): UnreadConfirmField[] {
  const unread: UnreadConfirmField[] = [];
  const party = kind === "issued" ? "customer" : "supplier";
  if (kind !== null) {
    if (draft[`${party}_tax_id`] == null) unread.push(`${party}_tax_id`);
    if (!draft[`${party}_name`]?.trim()) unread.push(`${party}_name`);
  }
  if (draft.invoice_number == null) unread.push("invoice_number");
  if (draft.invoice_date == null) unread.push("invoice_date");
  if (draft.taxable_base == null) unread.push("taxable_base");
  for (const field of ["iva_amount", "grand_total", "currency"] as const)
    if (fallback?.unread_fields.includes(field) && draft[field] == null)
      unread.push(field);
  return unread;
}

/** What a review view serves for each side. Fixture readings keep the
 * figures they print, so none is named as kept out. */
export function unreadBySide(
  draft: InvoiceDraftProjectionV1,
  fallback: LabelReadingFallbackProjectionV1 | null,
): EvidenceReviewUnreadFieldsProjection {
  return {
    received: unreadFields(draft, fallback, "received"),
    issued: unreadFields(draft, fallback, "issued"),
    undecided: unreadFields(draft, fallback, null),
    withheld: [],
    withheld_by: null,
  };
}
