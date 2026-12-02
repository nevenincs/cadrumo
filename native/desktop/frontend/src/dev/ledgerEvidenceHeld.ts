// The documents a ledger movement or a catalogue invoice holds, worked out
// the way the backend's review queue works them out, for the fixtures that
// stand in for it.

import type { JsonObject, JsonValue } from "../shell/ledger";
import type { InvoiceDocumentFormat } from "../shell/ledgerInvoiceContract";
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

/** What a document is, read from its file name's extension, as the backend
 * reads it from the stored media type. */
function documentFormat(name: string): InvoiceDocumentFormat {
  const extension = name.toLowerCase().split(".").pop() ?? "";
  if (extension === "pdf") return "pdf";
  if (extension === "xml") return "einvoice";
  if (["png", "jpg", "jpeg", "webp", "heic"].includes(extension))
    return "image";
  return "other";
}

const MEDIA_TYPES: Record<InvoiceDocumentFormat, string> = {
  pdf: "application/pdf",
  einvoice: "application/xml",
  image: "image/png",
  other: "application/octet-stream",
};

/** `ledger.invoice.attach_document`: the invoice keeps the document as its
 * own, either a file the person picked or a document kept as evidence,
 * which leaves the review queue. The document is kept by its content, so
 * the same one twice is linked once; the catalogue lists it with the
 * invoice from then on, as the backend reads it from the manifests. `kept`
 * holds the evidence ids catalogue invoices keep. */
export function attachDocument(
  ledger: FixtureLedger,
  kept: Set<string>,
  profileId: string,
  request: JsonObject,
  tools: {
    hex64: (text: string) => string;
    fileOf: (token: JsonValue | undefined) => { name: string };
    now: () => string;
  },
): JsonObject {
  const invoice = ledger.invoices.find(
    (found) => found.invoice_id === request.invoice_id,
  );
  if (!invoice) throw new Error("not_found");
  let attachmentId: string;
  let name: string | null;
  if (request.evidence_id !== undefined && request.evidence_id !== null) {
    const record = ledger.evidence.find(
      (found) => found.evidence_id === request.evidence_id,
    );
    if (!record) throw new Error("not_found");
    kept.add(record.evidence_id);
    attachmentId = record.attachment_id;
    name = null;
  } else {
    name = tools.fileOf(request.source_path).name;
    attachmentId = tools.hex64(`document-bytes:${name}`);
  }
  const already = invoice.documents.some(
    (document) => document.attachment_id === attachmentId,
  );
  if (!already) {
    const format = documentFormat(name ?? "");
    invoice.documents = [
      ...invoice.documents,
      {
        attachment_id: attachmentId,
        name,
        media_type: MEDIA_TYPES[format],
        format,
        added_at: tools.now(),
      },
    ].sort((a, b) => a.attachment_id.localeCompare(b.attachment_id));
  }
  return {
    profile_id: profileId,
    invoice_id: invoice.invoice_id,
    attachment_id: attachmentId,
    already_linked: already,
  };
}
