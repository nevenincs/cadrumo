// How the Documents section says what a reading holds: a field's name,
// where its value came from in plain words, a finding's reason, a batch
// item's outcome and an attachment's source. Nothing here decides anything.

import type {
  AttachmentSource,
  LedgerEvidenceBatchItemSnapshot,
} from "../../../shell/ledgerDocumentContract";
import type {
  FieldGroundingOutcome,
  FieldOrigin,
  FieldProvenanceProjectionV1,
} from "../../../shell/ledgerDocumentReviewContract";
import { labelled, listed } from "../../../shell/compose";
import type { Translate } from "../../../shell/strings";
import type {
  ConfirmHold,
  CorrectionField,
  ReadingField,
} from "./documentsModel";

export const FIELD_NAMES = [
  "supplier_name",
  "supplier_tax_id",
  "customer_name",
  "customer_tax_id",
  "counterparty_name",
  "counterparty_tax_id",
  "invoice_number",
  "series",
  "invoice_series",
  "invoice_date",
  "taxable_base",
  "iva_rate",
  "iva_amount",
  "recargo_amount",
  "retention_rate",
  "retencion_rate",
  "retention_amount",
  "retencion_amount",
  "grand_total",
  "currency",
] as const;

/** A field's name, from the reading or the confirmation. A field the page
 * does not know is shown as itself. */
export function fieldLabel(
  t: Translate,
  field: ReadingField | CorrectionField | string,
): string {
  return (FIELD_NAMES as readonly string[]).includes(field)
    ? t(`desktop.ledger.documents.field.${field}`)
    : field;
}

const ORIGINS: readonly FieldOrigin[] = [
  "exact_structured",
  "text_layer",
  "text_rules",
  "vision",
  "tabular_mapped",
  "operator",
  "derived",
];
const GROUNDINGS: readonly FieldGroundingOutcome[] = [
  "reconciled",
  "anchored",
  "unanchored",
  "ambiguous",
  "contradicted",
];

/** Where a value came from and whether the page agrees, in plain words:
 * "Read from the PDF, totals agree". */
export function provenanceText(
  t: Translate,
  found: FieldProvenanceProjectionV1,
): string {
  const origin = ORIGINS.includes(found.origin)
    ? t(`desktop.ledger.documents.origin.${found.origin}`)
    : found.origin;
  // A value read from a record's own data was found in that record, never on
  // a page, so the page's word for it is not used.
  const grounding = GROUNDINGS.includes(found.grounding)
    ? t(
        found.origin === "exact_structured" && found.grounding === "anchored"
          ? "desktop.ledger.documents.grounding.anchored_record"
          : `desktop.ledger.documents.grounding.${found.grounding}`,
      )
    : found.grounding;
  return t("desktop.ledger.documents.provenance", { origin, grounding });
}
/** The fields a confirm needs that the reading left empty, as the queue
 * serves them, in a line; null when the reading states them all. */
export function unreadFieldsText(
  t: Translate,
  fields: readonly string[] | null | undefined,
): string | null {
  if (!fields?.length) return null;
  return labelled(
    t,
    t("desktop.ledger.documents.not_read"),
    listed(
      t,
      fields.map((field) => fieldLabel(t, field)),
    ),
  );
}

/** Whether a value's grounding asks the person to look again. */
export const doubtful = (found: FieldProvenanceProjectionV1 | null) =>
  found !== null &&
  (found.grounding === "ambiguous" ||
    found.grounding === "contradicted" ||
    found.grounding === "unanchored");

/** A finding's reason in words: the sentence the backend served for it, else
 * the generic line for a question to answer. */
export const reasonLabel = (t: Translate, served: string | null | undefined) =>
  served || t("desktop.ledger.documents.findings");

type EvidenceBatchItemStatus = LedgerEvidenceBatchItemSnapshot["status"];

const STATUSES: readonly EvidenceBatchItemStatus[] = [
  "ingested",
  "no_op",
  "refused",
  "pending_review",
  "paused",
];
export const batchStatusLabel = (t: Translate, status: string) =>
  (STATUSES as readonly string[]).includes(status)
    ? t(`desktop.ledger.documents.batch_status.${status}`)
    : status;

const SOURCES: readonly AttachmentSource[] = [
  "LOCAL_FILE",
  "GMAIL",
  "GOOGLE_DRIVE",
  "URL",
  "INLINE",
];
export const sourceLabel = (t: Translate, source: string) =>
  (SOURCES as readonly string[]).includes(source)
    ? t(`desktop.ledger.documents.source.${source.toLowerCase()}`)
    : source;

export const holdText = (t: Translate, hold: ConfirmHold) =>
  t(`desktop.ledger.documents.hold.${hold}`);
