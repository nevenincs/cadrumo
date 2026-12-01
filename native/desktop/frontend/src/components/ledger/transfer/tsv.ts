// Tab-separated text for a spreadsheet's paste: one header row, then one row
// per record, said as the page says it: headings, kinds, directions,
// classifications, categories and payment states in the catalogue's words,
// dates and amounts in the page's language, amounts without a currency mark
// so a spreadsheet takes them as numbers, the currency in its own column, and
// no internal identifier. A cell a spreadsheet would read as a formula starts
// with an apostrophe, as the product's own export writes it; a plain number,
// signed or written in the page's marks, stays a number. Tabs and line breaks inside a cell become spaces,
// so a value never spills into the next cell or row.

import type { CatalogueInvoiceSnapshot } from "../../../shell/ledgerInvoiceContract";
import type { PublicDecimal } from "../../../shell/ledgerInvoiceContract";
import type { LedgerTransactionReviewProjection } from "../../../shell/ledgerReadContract";
import type { Translate } from "../../../shell/strings";
import { formatDay } from "../../../shared/dateFormats";
import { formatAmount } from "../../../shared/numbers";
import { seriesAndNumber } from "../invoices/invoiceModel";
import { kindLabel, paymentLabel } from "../invoices/invoiceWords";
import {
  categoryLabel,
  classificationText,
  directionLabel,
} from "../movements/movementWords";

// The same rule as the backend's spreadsheet text owner: judge the text after
// any leading apostrophes, so removing one mark always restores the original.
const FORMULA = /^\s*[=+\-@\t\r]/;
const PLAIN_NUMBER = /^[+-]?\d(?:[\d.,]*\d)?$/;

/** One cell as a spreadsheet takes it literally. */
export function tsvCell(value: string | null | undefined): string {
  const text = (value ?? "").replace(/[\t\r\n]+/g, " ");
  const core = text.replace(/^'+/, "");
  return FORMULA.test(core) && !PLAIN_NUMBER.test(core) ? `'${text}` : text;
}

export const tsvText = (header: readonly string[], rows: string[][]) =>
  [header, ...rows].map((row) => row.map(tsvCell).join("\t")).join("\n");

const heading = (t: Translate, columns: readonly string[]) =>
  columns.map((column) => t(`desktop.ledger.export.tsv.${column}`));

const money = (locale: string, value: PublicDecimal | string | null) => {
  const canonical = typeof value === "string" ? value : value?.decimal;
  return canonical ? formatAmount(locale, canonical) : "";
};

/** The column names `invoicesTsv` writes, by chrome string key. */
export const INVOICE_TSV_COLUMNS = [
  "kind",
  "number",
  "date",
  "counterparty",
  "tax_id",
  "country",
  "base",
  "iva",
  "total",
  "currency",
  "payment",
] as const;

/** The invoices by their number, party and totals, as the page says them. */
export function invoicesTsv(
  t: Translate,
  locale: string,
  invoices: readonly CatalogueInvoiceSnapshot[],
): string {
  return tsvText(
    heading(t, INVOICE_TSV_COLUMNS),
    invoices.map((invoice) => [
      kindLabel(t, invoice.kind),
      seriesAndNumber(invoice),
      formatDay(locale, invoice.issued_at),
      invoice.counterparty_name,
      invoice.counterparty_tax_id ?? "",
      invoice.counterparty_country,
      money(locale, invoice.base_total),
      money(locale, invoice.iva_total),
      money(locale, invoice.grand_total),
      invoice.currency,
      paymentLabel(t, invoice.payment_status),
    ]),
  );
}

/** The column names `movementsTsv` writes, by chrome string key. */
export const MOVEMENT_TSV_COLUMNS = [
  "date",
  "description",
  "counterparty",
  "direction",
  "amount",
  "currency",
  "classification",
  "category",
  "group",
] as const;

/** The movements as the grid says them. */
export function movementsTsv(
  t: Translate,
  locale: string,
  rows: readonly LedgerTransactionReviewProjection[],
): string {
  return tsvText(
    heading(t, MOVEMENT_TSV_COLUMNS),
    rows.map(({ transaction, group_label }) => [
      formatDay(locale, transaction.date),
      transaction.description,
      transaction.counterparty,
      directionLabel(t, transaction.direction),
      money(locale, transaction.amount),
      transaction.currency,
      classificationText(t, locale, transaction),
      transaction.category_id ? categoryLabel(t, transaction.category_id) : "",
      group_label ?? "",
    ]),
  );
}
