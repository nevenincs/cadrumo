// What the linked movements pay of a fixture invoice, the movement its
// payment reference names, and what a linked
// invoice says about classifying an unclassified movement. The backend serves
// both on its reads (`linked_payment` on each invoice of the catalogue list,
// `linked_invoice_classification` on each ledger row); the fixtures build
// their records from parts, so this stand-in states them by the same rules:
// a movement counts when it flows the invoice's way, in its currency, and is
// not a split parent; whole coverage offers PAID over a pending, overdue or
// partly paid status, partial coverage offers PARTIALLY_PAID over a pending or
// overdue one, and nothing else is offered.

import type {
  CatalogueInvoiceSnapshot,
  InvoiceLinkedPaymentSnapshot,
  InvoicePaymentReferenceSnapshot,
  LedgerTransactionProjection,
  PaymentCoverage,
  PaymentStatus,
  TransactionDirection,
  UncountedCause,
} from "../shell/ledgerInvoiceContract";
import type { LedgerLinkedInvoiceClassificationProjection } from "../shell/ledgerReadContract";

const TOLERANCE_CENTS = 1n;

function cents(text: string): bigint {
  const [whole = "0", fraction = ""] = text.split(".");
  const sign = whole.startsWith("-") ? -1n : 1n;
  const digits = whole.replace("-", "");
  return (
    sign * (BigInt(digits) * 100n + BigInt(fraction.padEnd(2, "0").slice(0, 2)))
  );
}

function decimal(value: bigint): string {
  const sign = value < 0n ? "-" : "";
  const magnitude = value < 0n ? -value : value;
  return `${sign}${magnitude / 100n}.${(magnitude % 100n).toString().padStart(2, "0")}`;
}

const settlingDirection = (kind: CatalogueInvoiceSnapshot["kind"]) =>
  kind === "issued" ? "INCOMING" : "OUTGOING";

function uncounted(
  movement: LedgerTransactionProjection,
  invoice: CatalogueInvoiceSnapshot,
): UncountedCause | null {
  if (movement.direction !== settlingDirection(invoice.kind))
    return "direction";
  if (movement.currency !== invoice.currency) return "currency";
  if (movement.lifecycle_state === "SPLIT") return "split";
  return null;
}

function coverageOf(covered: bigint, settlement: bigint): PaymentCoverage {
  if (covered <= 0n) return "none";
  if (covered < settlement - TOLERANCE_CENTS) return "partial";
  if (covered > settlement + TOLERANCE_CENTS) return "exceeds";
  return "whole";
}

function offerOf(
  coverage: PaymentCoverage,
  stored: PaymentStatus,
): PaymentStatus | null {
  if (coverage === "partial" && (stored === "PENDING" || stored === "OVERDUE"))
    return "PARTIALLY_PAID";
  if (
    (coverage === "whole" || coverage === "exceeds") &&
    (stored === "PENDING" ||
      stored === "OVERDUE" ||
      stored === "PARTIALLY_PAID")
  )
    return "PAID";
  return null;
}

/** What the movements linked to `invoice` pay of it. */
export function linkedPaymentOf(
  invoice: CatalogueInvoiceSnapshot,
  movements: readonly LedgerTransactionProjection[],
): InvoiceLinkedPaymentSnapshot {
  const byId = new Map(movements.map((each) => [each.transaction_id, each]));
  const linked = new Set<string>(invoice.linked_transaction_ids);
  for (const each of movements)
    if (each.invoice_id === invoice.invoice_id) linked.add(each.transaction_id);
  const found = [...linked]
    .map((id) => byId.get(id))
    .filter((each): each is LedgerTransactionProjection => each !== undefined)
    .sort(
      (a, b) =>
        a.booked_date.localeCompare(b.booked_date) ||
        a.transaction_id.localeCompare(b.transaction_id),
    );
  const shown = found.map((each) => ({
    transaction_id: each.transaction_id,
    date: each.value_date ?? each.booked_date,
    description: each.description,
    amount: { decimal: each.amount },
    currency: each.currency,
    direction: each.direction as TransactionDirection,
    uncounted: uncounted(each, invoice),
  }));
  const covered = shown
    .filter((each) => each.uncounted === null)
    .reduce((sum, each) => sum + cents(each.amount.decimal), 0n);
  const coverage = coverageOf(
    covered,
    cents(invoice.settlement_amount.decimal),
  );
  return {
    covered: { decimal: decimal(covered) },
    coverage,
    offer: offerOf(coverage, invoice.payment_status),
    movements: shown,
    missing: [...linked].filter((id) => !byId.has(id)),
    in_eur: shown.every((each) => each.currency === "EUR"),
    exchange_difference_eur: null,
    shared_with: [],
  };
}

/** The movement `transactionId` names as an invoice's payment, among
 * `movements`, as the catalogue reads serve it: found with its day, concept
 * and amount, or missing once no movement carries the id; null for none. */
export function paymentReferenceOf(
  transactionId: string | null,
  movements: readonly LedgerTransactionProjection[],
): InvoicePaymentReferenceSnapshot | null {
  if (transactionId === null) return null;
  const found = movements.find((each) => each.transaction_id === transactionId);
  return found
    ? {
        transaction_id: transactionId,
        state: "found",
        movement: {
          date: found.value_date ?? found.booked_date,
          description: found.description,
          amount: { decimal: found.amount },
          currency: found.currency,
          direction: found.direction as TransactionDirection,
        },
      }
    : { transaction_id: transactionId, state: "missing", movement: null };
}

/** What the invoice an unclassified `movement` is linked to says about
 * classifying it; null for a classified or unlinked movement. `pending` is
 * whether the movement still waits for its classification. */
export function linkedInvoiceClassificationOf(
  movement: LedgerTransactionProjection,
  invoices: readonly CatalogueInvoiceSnapshot[],
  pending: boolean,
): LedgerLinkedInvoiceClassificationProjection | null {
  if (movement.invoice_id === null || !pending) return null;
  const invoice = invoices.find(
    (each) => each.invoice_id === movement.invoice_id,
  );
  if (!invoice) return null;
  const cause =
    movement.direction !== settlingDirection(invoice.kind)
      ? "flow_differs"
      : invoice.kind === "issued"
        ? "issued_invoice_collected"
        : "received_invoice_share";
  return {
    invoice_id: invoice.invoice_id,
    invoice_number: invoice.invoice_number,
    invoice_kind: invoice.kind,
    cause,
    offered: cause === "issued_invoice_collected" ? "BUSINESS" : null,
  };
}
