import { useState } from "react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import type { LedgerPort } from "../../../shell/ledger";
import type { LedgerEvidenceRecordProjection } from "../../../shell/ledgerDocumentContract";
import type { CatalogueInvoiceSnapshot } from "../../../shell/ledgerInvoiceContract";
import type { InvoiceDuplicateView } from "../../../shell/ledgerInvoiceDuplicate";
import type { StageEvent, StagedAction } from "../../../shell/ledgerStage";
import { useStrings } from "../../../shell/strings";
import { seriesAndNumber } from "../invoices/invoiceModel";
import { write } from "../invoices/invoiceWrites";
import { landingSettle, useWritePause, WriteHold } from "../WritePause";
import { invoiceLine } from "../matching/matchingWords";
import type { DocumentReference } from "./documentsModel";

/**
 * The catalogue invoice the reading would repeat, or a duplicate check that
 * failed: the document can be attached to the invoice's movement instead,
 * or, where no movement pays it, to the invoice itself; or confirmed anyway.
 */
export function DuplicateNotice({
  port,
  onAttached,
  duplicateCheck,
  asked,
  duplicate,
  record,
  reference,
  actions,
  anyway,
  onAnyway,
  locale,
  onStage,
  say,
}: {
  port: LedgerPort;
  /** The document now belongs to the catalogue invoice: it leaves the
   * queue. */
  onAttached(): void;
  duplicateCheck: InvoiceDuplicateView;
  /** The reading states enough to ask about a duplicate. */
  asked: boolean;
  duplicate: CatalogueInvoiceSnapshot | null;
  record: LedgerEvidenceRecordProjection | null;
  reference: DocumentReference;
  actions: StagedAction[];
  anyway: boolean;
  onAnyway(anyway: boolean): void;
  locale: string;
  onStage(event: StageEvent): void;
  say(text: string): void;
}) {
  const t = useStrings();
  const attachTarget =
    duplicate && record && reference.kind === "evidence"
      ? (duplicate.linked_transaction_ids[0] ?? null)
      : null;
  const attachId = attachTarget
    ? `attach:${attachTarget}:${reference.id}`
    : null;
  const attachStaged = actions.some((action) => action.id === attachId);
  const pause = useWritePause();
  const [attaching, setAttaching] = useState(false);
  const [failed, setFailed] = useState(false);
  // With no movement to attach it to, the document is kept with the invoice
  // itself, as a document attached on the invoice is.
  const invoiceTarget =
    duplicate && record && reference.kind === "evidence" && !attachTarget
      ? duplicate
      : null;
  async function attachToInvoice(invoice: CatalogueInvoiceSnapshot) {
    setAttaching(true);
    setFailed(false);
    const number = seriesAndNumber(invoice);
    try {
      const sent = await write(port, "ledger.invoice.attach_document", {
        invoice_id: invoice.invoice_id,
        evidence_id: record!.evidence_id,
      });
      if (sent.kind === "unknown")
        pause.hold({
          what: number,
          outcome: sent.saved ? "saved_unread" : "unknown",
          // The document is kept by its content, so sending it again is safe.
          settle: landingSettle(t, number, async () => "repeatable"),
        });
      if (sent.kind === "done") {
        say(
          t(
            sent.result.already_linked
              ? "desktop.ledger.invoices.document_already"
              : "desktop.ledger.invoices.document_attached",
          ),
        );
        onAttached();
      } else setFailed(true);
    } catch {
      setFailed(true);
    } finally {
      setAttaching(false);
    }
  }
  return (
    <>
      {duplicateCheck.kind === "failed" && asked && (
        <Alert
          tone="warning"
          role="alert"
          icon={<Icon name="unknown" />}
          className="ledger-draft-duplicate-failed"
        >
          <span>{t("desktop.ledger.documents.duplicate_check_failed")}</span>{" "}
          <Button variant="ghost" onClick={duplicateCheck.retry}>
            {t("desktop.ledger.documents.duplicate_check_retry")}
          </Button>
        </Alert>
      )}
      {duplicate && (
        <Alert
          tone="warning"
          icon={<Icon name="alert" />}
          className="ledger-draft-duplicate"
        >
          <AlertTitle>
            {t("desktop.ledger.documents.duplicate", {
              number: seriesAndNumber(duplicate),
            })}
          </AlertTitle>
          <AlertDescription className="grid gap-2">
            <span>{invoiceLine(t, locale, duplicate)}</span>
            <span className="flex flex-wrap items-center gap-2">
              {attachTarget && record && !attachStaged && (
                <Button
                  size="xs"
                  className="ledger-draft-attach"
                  onClick={() => {
                    onStage({
                      type: "stage_action",
                      action: {
                        id: attachId!,
                        kind: "attach",
                        transactionId: attachTarget,
                        evidenceId: record.evidence_id,
                        attachmentIds: [record.attachment_id],
                        invoice: {
                          invoiceId: duplicate.invoice_id,
                          number: seriesAndNumber(duplicate),
                          counterparty: duplicate.counterparty_name,
                        },
                      },
                    });
                    say(t("desktop.ledger.documents.attach_staged"));
                  }}
                >
                  {t("desktop.ledger.documents.attach_to", {
                    number: seriesAndNumber(duplicate),
                  })}
                </Button>
              )}
              {attachStaged && (
                <span className="text-sm">
                  {t("desktop.ledger.documents.attach_staged")}
                </span>
              )}
              {invoiceTarget && (
                <WriteHold>
                  <Button
                    size="xs"
                    className="ledger-draft-attach-invoice"
                    disabled={attaching}
                    aria-busy={attaching || undefined}
                    onClick={() => void attachToInvoice(invoiceTarget)}
                  >
                    {attaching && <Spinner />}
                    {t("desktop.ledger.documents.attach_to", {
                      number: seriesAndNumber(invoiceTarget),
                    })}
                  </Button>
                </WriteHold>
              )}
              {!attachTarget && !invoiceTarget && (
                <span className="text-sm">
                  {t("desktop.ledger.documents.no_movement_to_attach")}
                </span>
              )}
              <Button
                size="xs"
                variant="outline"
                className="ledger-draft-anyway"
                aria-pressed={anyway}
                onClick={() => onAnyway(!anyway)}
              >
                {t("desktop.ledger.documents.confirm_anyway")}
              </Button>
            </span>
            {failed && (
              <span role="alert" className="text-sm text-destructive">
                {t("desktop.ledger.documents.not_done")}
              </span>
            )}
          </AlertDescription>
        </Alert>
      )}
    </>
  );
}
