// The names the catalogue holds for a reading's party identifiers, worked out
// the way the backend works them out, for the fixtures that stand in for it.

import type {
  EvidenceReviewKnownPartyNamesProjection,
  InvoiceDraftProjectionV1,
} from "../shell/ledgerDocumentReviewContract";
import type { CatalogueInvoiceSnapshot } from "../shell/ledgerInvoiceContract";

const sameId = (one: string | null, other: string) =>
  one !== null &&
  one.replace(/[\s.-]/g, "").toUpperCase() ===
    other.replace(/[\s.-]/g, "").toUpperCase();

function namesFor(
  invoices: readonly CatalogueInvoiceSnapshot[],
  taxId: string | null | undefined,
): string[] {
  if (!taxId) return [];
  const names: string[] = [];
  const newest = [...invoices].sort((one, other) =>
    other.issued_at.localeCompare(one.issued_at),
  );
  for (const invoice of newest) {
    const name = invoice.counterparty_name.trim();
    if (
      name &&
      !names.includes(name) &&
      sameId(invoice.counterparty_tax_id, taxId)
    )
      names.push(name);
    if (names.length === 4) break;
  }
  return names;
}

/** What a review view serves as the catalogue's names for each party. */
export function knownPartyNames(
  draft: InvoiceDraftProjectionV1,
  invoices: readonly CatalogueInvoiceSnapshot[],
): EvidenceReviewKnownPartyNamesProjection | null {
  const supplier = namesFor(invoices, draft.supplier_tax_id);
  const customer = namesFor(invoices, draft.customer_tax_id);
  return supplier.length || customer.length ? { supplier, customer } : null;
}
