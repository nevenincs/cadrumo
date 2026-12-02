import { useRef, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import type { FileToken, LedgerPort } from "../../../shell/ledger";
import { formatInstantDay } from "../../../shared/dateFormats";
import type {
  InvoiceDocumentSnapshot,
  InvoiceKind,
} from "../../../shell/ledgerInvoiceContract";
import { useStrings } from "../../../shell/strings";
import { landingSettle, useWritePause, WriteHold } from "../WritePause";
import { DocumentViewer } from "../documents/DocumentViewer";
import { EditorSection } from "./InvoiceFields";
import { write } from "./invoiceWrites";

/**
 * Stores the invoice's own document, its PDF or e-invoice, with the invoice.
 * The deduction a received invoice declares rests on that document, so the
 * check sends the person here when it is missing; an issued invoice's
 * document is the copy of what was billed. Sending the same file again
 * changes nothing: the document is kept by its content. Each document the
 * ledger keeps for the invoice is listed by its file name, what it is and
 * the day it was stored, and opens beside the list; once one is stored the
 * catalogue is read again, so the list shows it.
 */
export function InvoiceDocument({
  port,
  reader,
  invoiceId,
  kind,
  documents,
  locale,
  onAttached,
  say,
}: {
  port: LedgerPort;
  reader: string | null;
  invoiceId: string;
  /** Whether the invoice was issued or received: what its document is for. */
  kind: InvoiceKind;
  /** The documents the ledger keeps for the invoice, as it served them. */
  documents: readonly InvoiceDocumentSnapshot[];
  locale: string;
  /** Reads the catalogue again after a document was stored. */
  onAttached(): void;
  say(text: string): void;
}) {
  const t = useStrings();
  const [viewing, setViewing] = useState<string | null>(null);
  const pause = useWritePause();
  const [adding, setAdding] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const tokens = useRef<FileToken[]>([]);

  async function attach() {
    setAdding(true);
    setFailed(null);
    try {
      const picks = await port.pickFiles(
        "documents",
        "file",
        t("desktop.ledger.import.filter.documents"),
      );
      const file = picks.files[0];
      if (!file) return;
      tokens.current = [file.token];
      const sent = await write(port, "ledger.invoice.attach_document", {
        invoice_id: invoiceId,
        source_path: file.token,
      });
      if (sent.kind === "unknown")
        pause.hold({
          what: file.name,
          outcome: sent.saved ? "saved_unread" : "unknown",
          // The document is kept by its content, so sending it again is safe.
          settle: landingSettle(t, file.name, async () => "repeatable"),
        });
      await port.forgetFiles(tokens.current).catch(() => undefined);
      tokens.current = [];
      if (sent.kind === "done") onAttached();
      if (sent.kind === "done")
        say(
          t(
            sent.result.already_linked
              ? "desktop.ledger.invoices.document_already"
              : "desktop.ledger.invoices.document_attached",
          ),
        );
      else
        setFailed(
          sent.kind === "unknown"
            ? "unknown"
            : sent.kind === "refused"
              ? (sent.reason ?? "refused")
              : sent.code,
        );
    } catch {
      setFailed("unavailable");
    } finally {
      setAdding(false);
    }
  }

  return (
    <EditorSection title={t("desktop.ledger.invoices.source_document")}>
      <p className="text-xs text-muted-foreground">
        {t(`desktop.ledger.invoices.source_document_hint.${kind}`)}
      </p>
      {documents.length > 0 && (
        <ul className="ledger-invoice-documents grid gap-1.5">
          {documents.map((document) => {
            const name =
              document.name ?? t("desktop.ledger.invoices.documents.unnamed");
            const open = viewing === document.attachment_id;
            return (
              <li
                key={document.attachment_id}
                data-attachment-id={document.attachment_id}
                className="flex flex-col gap-2 rounded-md border border-border px-2 py-1.5"
              >
                <div className="flex items-center gap-3">
                  <Icon name="page" size="xs" />
                  <span className="min-w-0 flex-1 truncate">{name}</span>
                  <span className="text-xs text-muted-foreground">
                    {t(
                      `desktop.ledger.invoices.documents.format.${document.format}`,
                    )}
                  </span>
                  <span className="text-xs tabular-nums text-muted-foreground">
                    {t("desktop.ledger.invoices.documents.added", {
                      date: formatInstantDay(locale, document.added_at),
                    })}
                  </span>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="ledger-invoice-open-document"
                    aria-expanded={open}
                    aria-label={t(
                      open
                        ? "desktop.ledger.invoices.documents.close_named"
                        : "desktop.ledger.invoices.documents.open_named",
                      { name },
                    )}
                    onClick={() =>
                      setViewing(open ? null : document.attachment_id)
                    }
                  >
                    {t(
                      open
                        ? "desktop.ledger.invoices.documents.close"
                        : "desktop.ledger.invoices.documents.open",
                    )}
                  </Button>
                </div>
                {open && (
                  <DocumentViewer
                    key={document.attachment_id}
                    port={port}
                    reader={reader}
                    reference={{
                      kind: "attachment",
                      id: document.attachment_id,
                    }}
                    fileName={name}
                  />
                )}
              </li>
            );
          })}
        </ul>
      )}
      <WriteHold>
        <Button
          size="sm"
          variant="outline"
          data-invoice-action="attach_document"
          disabled={adding}
          aria-busy={adding || undefined}
          onClick={() => void attach()}
        >
          {adding ? <Spinner /> : <Icon name="plus" />}
          {t("desktop.ledger.invoices.attach_document")}
        </Button>
      </WriteHold>
      {failed && (
        <Alert tone="danger" role="alert" icon={<Icon name="refused" />}>
          {failed === "unknown"
            ? t("desktop.ledger.documents.unknown")
            : t("desktop.ledger.documents.not_done")}
        </Alert>
      )}
    </EditorSection>
  );
}
