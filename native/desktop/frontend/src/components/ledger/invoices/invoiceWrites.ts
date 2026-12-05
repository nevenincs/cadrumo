// How the invoice editor writes, and how it learns what a write whose
// outcome it did not see came to. Each write is sent once. An outcome that
// was not seen is unknown: it may have been saved, it is never sent again,
// and the editor holds further writes until the person checks the ledger,
// which reads the catalogue back and compares it with what was asked.

import {
  ledgerFailure,
  type LedgerDefinitionId,
  type LedgerPort,
  type LedgerRequest,
  type LedgerResult,
} from "../../../shell/ledger";
import type {
  CatalogueInvoiceSnapshot,
  InvoiceUpdateResult,
  InvoiceUpdateWindowRequest,
} from "../../../shell/ledgerInvoiceContract";
import { holdsCorrection } from "./invoiceModel";

export type WriteAnswer<Result> =
  | { kind: "done"; result: Result }
  /** Settled without writing, with the runtime's code and detail. */
  | { kind: "refused"; reason: string | null; detail: unknown }
  /** Sent, and not seen to settle: it may have been saved. `saved` where
   * it did save and only its answer was not read. */
  | { kind: "unknown"; saved: boolean; operationId: string | null }
  /** Not sent, or answered nothing: nothing was written. */
  | { kind: "failed"; code: string };

export async function write<D extends LedgerDefinitionId>(
  port: Pick<LedgerPort, "submit">,
  definition: D,
  payload: LedgerRequest<D>,
): Promise<WriteAnswer<LedgerResult<D>>> {
  try {
    const outcome = await port.submit(definition, payload);
    if (outcome.kind === "settled")
      return { kind: "done", result: outcome.result };
    if (outcome.kind === "refused")
      return {
        kind: "refused",
        reason: outcome.reason,
        detail: outcome.detail,
      };
    return { kind: "unknown", saved: false, operationId: outcome.operation_id };
  } catch (error) {
    const failure = ledgerFailure(error);
    if (failure.code === "unknown" || failure.code === "saved_unread")
      return {
        kind: "unknown",
        saved:
          failure.code === "saved_unread" ||
          failure.terminal_failure?.effect === "updated",
        operationId: failure.operation_id,
      };
    if (failure.code === "refused")
      return { kind: "refused", reason: failure.reason ?? null, detail: null };
    return { kind: "failed", code: failure.reason ?? failure.code };
  }
}

/** What a read-back found: the write landed, it did not, or the ledger
 * could not be read, in which case the outcome stays unknown. */
export type Landed =
  | { kind: "saved"; invoice: CatalogueInvoiceSnapshot | null }
  | { kind: "not_saved" }
  | { kind: "unreadable" };

async function view(
  port: Pick<LedgerPort, "submit">,
  invoiceId: string,
): Promise<CatalogueInvoiceSnapshot | null | "unreadable"> {
  try {
    const outcome = await port.submit("ledger.invoice.view", {
      invoice_id: invoiceId,
    });
    if (outcome.kind === "settled") {
      const found = outcome.result.outcome;
      return found.kind === "success" ? found.invoice : null;
    }
    if (outcome.kind === "refused") {
      const detail = outcome.detail as unknown as {
        outcome?: { reason?: string };
      } | null;
      return detail?.outcome?.reason === "not_found" ? null : "unreadable";
    }
    return "unreadable";
  } catch {
    return "unreadable";
  }
}

/** Whether an add whose outcome was not seen put its invoice in the
 * catalogue, looked up by the id the preview answered for that draft. */
export async function addLanded(
  port: LedgerPort,
  invoiceId: string | null,
): Promise<Landed> {
  if (invoiceId === null) return { kind: "unreadable" };
  const found = await view(port, invoiceId);
  if (found === "unreadable") return { kind: "unreadable" };
  return found === null
    ? { kind: "not_saved" }
    : { kind: "saved", invoice: found };
}

/** Whether a correction whose outcome was not seen is now stored. */
export async function updateLanded(
  port: Pick<LedgerPort, "observe" | "submit">,
  request: InvoiceUpdateWindowRequest,
  operationId: string | null,
): Promise<Landed> {
  if (operationId !== null) {
    // The old record can still be visible while the correction is running.
    const outcome = await port.observe(operationId).catch(() => null);
    if (outcome?.operation_id !== operationId) return { kind: "unreadable" };
    if (outcome.kind === "refused") return { kind: "not_saved" };
    if (outcome.kind !== "settled") return { kind: "unreadable" };
    const result = outcome.result as unknown as Partial<InvoiceUpdateResult>;
    const invoice = result.invoice;
    if (
      result.invoice_id !== request.invoice_id ||
      typeof invoice?.invoice_id !== "string" ||
      (invoice.invoice_id === request.invoice_id
        ? result.corrected_from_invoice_id != null
        : result.corrected_from_invoice_id !== request.invoice_id)
    )
      return { kind: "unreadable" };
    return { kind: "saved", invoice };
  }
  const found = await view(port, request.invoice_id);
  if (found === "unreadable" || found === null) return { kind: "unreadable" };
  return holdsCorrection(found, request)
    ? { kind: "saved", invoice: found }
    : { kind: "not_saved" };
}

/** Whether a removal whose outcome was not seen took the invoice away. */
export async function removeLanded(
  port: LedgerPort,
  invoiceId: string,
): Promise<Landed> {
  const found = await view(port, invoiceId);
  if (found === "unreadable") return { kind: "unreadable" };
  return found === null
    ? { kind: "saved", invoice: null }
    : { kind: "not_saved" };
}
