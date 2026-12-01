// The scenario host's answer to `ledger.search`: the fixture ledger's
// movements, invoices and documents that carry every word of the query, in
// the shape the backend serves. It stands in for the backend's ranking only
// so the palette can be designed and tested without one; the product ranks in
// Python and the window draws what it is served.

import type { JsonObject } from "../shell/ledger";
import type {
  LedgerSearchHitV1,
  LedgerSearchResultV1,
} from "../shell/ledgerReadContract";
import {
  type FixtureLedger,
  LEDGER_FIXTURE_PROFILE_ID,
} from "./fixtures/ledger";

const words = (text: string) =>
  text
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .toLowerCase()
    .split(/[^\p{L}\p{N}]+/u)
    .filter(Boolean);

/** The quarter holding an ISO day, as the backend serves it. */
const quarter = (day: string | null) =>
  day && /^\d{4}-\d{2}-\d{2}$/.test(day)
    ? {
        filing_year: Number(day.slice(0, 4)),
        code: `${Math.floor((Number(day.slice(5, 7)) - 1) / 3) + 1}T`,
      }
    : null;

export function searchLedger(
  ledger: FixtureLedger,
  request: JsonObject,
): JsonObject {
  const asked = words(String(request.query ?? ""));
  const limit = typeof request.limit === "number" ? request.limit : 20;
  const carries = (...texts: (string | null | undefined)[]) => {
    const held = new Set(texts.flatMap((text) => (text ? words(text) : [])));
    return asked.length > 0 && asked.every((word) => held.has(word));
  };
  const found: Omit<LedgerSearchHitV1, "rank" | "score">[] = [
    ...ledger.movements
      .map(({ transaction }) => transaction)
      .filter((row) =>
        carries(row.counterparty, row.description, row.date, row.amount),
      )
      .map((row) => ({
        kind: "movement" as const,
        record_id: row.transaction_id,
        title: row.counterparty || row.description || row.date,
        detail: row.counterparty ? row.description || null : null,
        day: row.date,
        amount: row.amount,
        currency: row.currency,
        period: quarter(row.date),
      })),
    ...ledger.invoices
      .filter((invoice) =>
        carries(
          invoice.series,
          invoice.invoice_number,
          invoice.counterparty_name,
        ),
      )
      .map((invoice) => ({
        kind: "invoice" as const,
        record_id: invoice.invoice_id,
        title: invoice.counterparty_name,
        detail: invoice.invoice_number,
        day: invoice.issued_at,
        amount: invoice.grand_total.decimal,
        currency: invoice.currency,
        period: quarter(invoice.issued_at),
      })),
    ...ledger.evidence
      .filter((record) => carries(record.supplier, record.invoice_number))
      .map((record) => ({
        kind: "document" as const,
        record_id: record.evidence_id,
        title: record.supplier ?? record.invoice_number ?? record.evidence_id,
        detail: record.supplier ? record.invoice_number : null,
        day: quarter(record.invoice_date) ? record.invoice_date : null,
        amount: null,
        currency: null,
        period: quarter(record.invoice_date),
      })),
  ].sort((a, b) => (b.day ?? "").localeCompare(a.day ?? ""));
  const result: LedgerSearchResultV1 = {
    result_version: 1,
    profile_id: LEDGER_FIXTURE_PROFILE_ID,
    output_language: (request.output_language ??
      "es") as LedgerSearchResultV1["output_language"],
    hits: found
      .slice(0, limit)
      .map((hit, rank) => ({ ...hit, rank, score: 5 * asked.length })),
    total_matches: found.length,
  };
  return result as unknown as JsonObject;
}
