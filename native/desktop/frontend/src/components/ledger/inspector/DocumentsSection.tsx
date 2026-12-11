import { useMemo, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Combobox, type ComboboxOption } from "@/components/ui/combobox";
import { Icon } from "@/components/ui/icon";
import { facts, listed } from "@/shell/compose";
import type { LedgerEvidenceRecordProjection } from "../../../shell/ledgerDocumentContract";
import { PAGE_LIMIT_MAX, useLedgerPages } from "../useLedgerPages";
import { useLedgerRead } from "../documents/useLedgerRead";
import type { LedgerPort } from "../../../shell/ledger";
import type { LedgerStagedRowAnswer } from "../../../shell/ledgerMovementCheckContract";
import {
  newIdempotencyKey,
  type StageEvent,
  type StagedAction,
} from "../../../shell/ledgerStage";
import { useStrings } from "../../../shell/strings";
import { fileName } from "../documents/documentsModel";
import { formatTime } from "../../../shared/dateFormats";
import {
  documentAttachmentReference,
  movementDocuments,
  type DocumentRole,
} from "./movementDocuments";
import type { LedgerTransactionReviewProjection } from "../../../shell/ledgerReadContract";
import { DocumentReadability, PurchaseRelease } from "./EvidenceDoors";
import {
  PendingDocument,
  probeDocument,
  type PendingFile,
} from "./PendingDocument";

type DocumentAction = Extract<
  StagedAction,
  { kind: "attach" | "detach" | "attach_file" }
>;

/**
 * The inspector's Documents section: the movement's purchase invoice and
 * other attachments, each with what the ledger found about its stored file.
 * Supplementary attachments are detached through the staged changes; the
 * purchase evidence is released at once, unlinked or kept as an ordinary
 * document, against the movement as it was read. An existing document
 * to attach, and a document from this computer to add and attach. While the
 * movement has no purchase invoice, the person says what a document is
 * before it is staged: nothing makes a file the purchase invoice unasked. A
 * file picked before that choice waits beside it with what the ledger read
 * in its bytes, and the kind they support as a proposal the person may take
 * or leave. A missing document is shown with the ledger's advice. Every
 * other change is staged.
 */
export function DocumentsSection({
  port,
  row,
  answer,
  generation,
  actions,
  onStage,
  locale,
  onWritten,
  say,
}: {
  port: LedgerPort;
  row: LedgerTransactionReviewProjection;
  /** The ledger's answer about the movement; absent until it has answered. */
  answer: LedgerStagedRowAnswer | undefined;
  /** Names the movement's read, so documents are read again after a write. */
  generation: number | string;
  actions: readonly StagedAction[];
  onStage: (event: StageEvent) => void;
  locale: string;
  /** Reads the movement and its documents again after a write that saved. */
  onWritten: () => void;
  say: (text: string) => void;
}) {
  const t = useStrings();
  const tx = row.transaction;
  const id = tx.transaction_id;
  const [picking, setPicking] = useState(false);
  const [pickFailed, setPickFailed] = useState(false);
  const [chosenRole, setChosenRole] = useState<DocumentRole | null>(null);
  const [pending, setPending] = useState<PendingFile | null>(null);
  // The movement's own documents, each read by its key: the purchase
  // invoice by its evidence id and the attachments by their ids.
  const purchaseId = tx.purchase_invoice_evidence_id;
  const purchaseRead = useLedgerRead(
    port,
    "inspector",
    purchaseId !== null,
    "ledger.evidence.view",
    purchaseId !== null ? { evidence_id: purchaseId } : null,
    `${generation}:${purchaseId ?? ""}`,
  );
  const ownIds = tx.attachment_ids;
  const ownRead = useLedgerRead(
    port,
    "inspector",
    ownIds.length > 0,
    "ledger.evidence.list",
    ownIds.length > 0
      ? { attachment_ids: [...ownIds], limit: PAGE_LIMIT_MAX }
      : null,
    `${generation}:${ownIds.join(",")}`,
  );
  // The documents a movement can take, a page at a time, newest first.
  const free = useLedgerPages(
    port,
    "ledger.evidence.list",
    {},
    `inspector-free:${generation}`,
    true,
  );
  const purchaseOutcome = purchaseRead.read.value?.outcome;
  const records = useMemo(() => {
    const byId = new Map<string, LedgerEvidenceRecordProjection>();
    if (purchaseOutcome?.kind === "success")
      byId.set(purchaseOutcome.record.evidence_id, purchaseOutcome.record);
    for (const record of ownRead.read.value?.items ?? [])
      if (!byId.has(record.evidence_id)) byId.set(record.evidence_id, record);
    return [...byId.values()];
  }, [purchaseOutcome, ownRead.read.value]);
  const ownReading =
    purchaseRead.read.phase === "reading" || ownRead.read.phase === "reading";
  const freeReading = free.items === null && free.failure === null;
  const documents = movementDocuments(tx, records);
  const purchase = documents.purchase;
  const linked = purchase?.record ?? null;
  const lock = !answer
    ? t("desktop.ledger.apply.reading")
    : answer.takes_changes
      ? null
      : t("desktop.ledger.inspector.documents.active_only");
  const staged = actions.filter(
    (action): action is DocumentAction =>
      action.kind === "attach" ||
      action.kind === "detach" ||
      action.kind === "attach_file",
  );
  // Purchase evidence, once linked or staged, is the only one: any further
  // document can only be another document.
  const purchaseOpen =
    tx.purchase_invoice_evidence_id === null &&
    !staged.some(
      (action) =>
        (action.kind === "attach" && action.evidenceId !== null) ||
        (action.kind === "attach_file" && !action.supplementary),
    );
  const role: DocumentRole | null = purchaseOpen ? chosenRole : "other";
  const detaching = new Set(
    staged.flatMap((action) =>
      action.kind === "detach" ? action.attachmentIds : [],
    ),
  );
  const recordOf = (attachment: string) =>
    records.find((found) => found.attachment_id === attachment) ??
    free.items?.find((found) => found.attachment_id === attachment);
  const nameOf = (attachment: string) => {
    const record = recordOf(attachment);
    return record ? fileName(record.source_path) : attachment.slice(0, 12);
  };
  const needsEvidence = answer?.evidence_advised ?? false;

  const attachable: ComboboxOption[] = (free.items ?? [])
    .filter(
      (record) =>
        record.evidence_id !== tx.purchase_invoice_evidence_id &&
        !tx.attachment_ids.includes(record.attachment_id),
    )
    .map((record) => ({
      value: record.evidence_id,
      label: fileName(record.source_path),
      note: facts(t, [record.supplier, record.invoice_number]),
      // The number stays whole where the note wraps.
      ...(record.invoice_number ? { whole: record.invoice_number } : {}),
    }));

  const detach = (attachment: string) => {
    onStage({
      type: "stage_action",
      action: {
        id: `detach:${id}:${attachment}`,
        kind: "detach",
        transactionId: id,
        attachmentIds: [attachment],
      },
    });
    say(t("desktop.ledger.inspector.documents.detach_staged"));
  };
  const stageFile = (
    file: Pick<PendingFile, "token" | "name">,
    chosen: DocumentRole,
  ) => {
    onStage({
      type: "stage_action",
      action: {
        id: `attach_file:${id}:${file.token}`,
        kind: "attach_file",
        transactionId: id,
        file: file.token,
        name: file.name,
        idempotencyKey: newIdempotencyKey(),
        supplementary: chosen === "other",
      },
    });
    setChosenRole(null);
    setPending(null);
    say(
      t("desktop.ledger.inspector.documents.add_staged", {
        file: file.name,
      }),
    );
  };
  const choose = (choice: DocumentRole) => {
    if (pending && pending.probe.kind !== "refused") stageFile(pending, choice);
    else setChosenRole(choice);
  };
  const pick = async () => {
    setPicking(true);
    setPickFailed(false);
    try {
      const picks = await port.pickFiles(
        "documents",
        "file",
        t("desktop.ledger.import.filter.documents"),
      );
      const file = picks.files[0];
      if (!file) return;
      if (role) {
        stageFile(file, role);
        return;
      }
      // No kind is chosen yet: the file waits for the choice, beside what
      // the ledger reads in it.
      setPending({
        token: file.token,
        name: file.name,
        probe: { kind: "reading" },
      });
      const probe = await probeDocument(port, file);
      setPending((held) =>
        held?.token === file.token ? { ...held, probe } : held,
      );
    } catch {
      setPickFailed(true);
    } finally {
      setPicking(false);
    }
  };

  return (
    <div className="grid gap-3">
      {lock && <Alert icon={<Icon name="lock" />}>{lock}</Alert>}
      {purchase && (
        <div className="ledger-purchase-evidence flex items-start gap-2 text-sm">
          <Icon name={linked?.media_kind === "image" ? "image" : "page"} />
          <span className="grid min-w-0 flex-1">
            <span className="break-words">
              {linked
                ? fileName(linked.source_path)
                : t("desktop.ledger.inspector.documents.purchase_linked")}
            </span>
            <span className="text-xs text-muted-foreground">
              {linked
                ? t("desktop.ledger.inspector.documents.purchase_invoice", {
                    date: formatTime(locale, linked.created_at),
                  })
                : ownReading
                  ? t("desktop.ledger.loading")
                  : t(
                      "desktop.ledger.inspector.documents.purchase_details_unavailable",
                    )}
            </span>
            {linked && (
              <DocumentReadability
                port={port}
                record={linked}
                onWritten={onWritten}
                say={say}
              />
            )}
            <PurchaseRelease
              port={port}
              transaction={tx}
              locked={lock !== null}
              onWritten={onWritten}
              say={say}
            />
          </span>
        </div>
      )}
      {documents.supplementary.length > 0 ? (
        <ul className="ledger-attachments grid gap-1">
          {documents.supplementary.map((attachment) => {
            const record = recordOf(attachment);
            return (
              <li key={attachment} className="flex items-start gap-2 text-sm">
                <Icon name="page" />
                <span className="grid min-w-0 flex-1">
                  <span className="break-words">{nameOf(attachment)}</span>
                  {record && (
                    <DocumentReadability
                      port={port}
                      record={record}
                      onWritten={onWritten}
                      say={say}
                    />
                  )}
                </span>
                {detaching.has(attachment) ? (
                  <span className="text-xs">
                    {t("desktop.ledger.inspector.documents.detach_pending")}
                  </span>
                ) : (
                  <Button
                    variant="ghost"
                    size="xs"
                    disabled={lock !== null}
                    aria-label={t(
                      "desktop.ledger.inspector.documents.detach_named",
                      { file: nameOf(attachment) },
                    )}
                    onClick={() => detach(attachment)}
                  >
                    {t("desktop.ledger.inspector.documents.detach")}
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      ) : purchase ? null : needsEvidence ? (
        <Alert icon={<Icon name="info" />}>
          {t("desktop.ledger.inspector.documents.advisory")}
        </Alert>
      ) : (
        <p className="text-sm text-muted-foreground">
          {t("desktop.ledger.inspector.documents.none")}
        </p>
      )}

      {staged.length > 0 && (
        <ul className="grid gap-1">
          {staged.map((action) => (
            <li key={action.id} className="flex items-center gap-2 text-sm">
              <span
                aria-hidden="true"
                className="h-4 border-l-2 border-dashed border-foreground"
              />
              <span className="min-w-0 flex-1 break-words">
                {action.kind === "attach_file"
                  ? t(
                      action.supplementary
                        ? "desktop.ledger.inspector.documents.adding_other"
                        : "desktop.ledger.inspector.documents.adding_purchase",
                      { file: action.name },
                    )
                  : action.kind === "attach"
                    ? t(
                        action.evidenceId === null
                          ? "desktop.ledger.inspector.documents.attaching_other"
                          : "desktop.ledger.inspector.documents.attaching_purchase",
                        {
                          file: action.evidenceId
                            ? fileName(
                                [...records, ...(free.items ?? [])].find(
                                  (record) =>
                                    record.evidence_id === action.evidenceId,
                                )?.source_path ?? action.evidenceId,
                              )
                            : listed(t, action.attachmentIds.map(nameOf)),
                        },
                      )
                    : t("desktop.ledger.inspector.documents.detaching", {
                        file: listed(t, action.attachmentIds.map(nameOf)),
                      })}
              </span>
              <Button
                variant="ghost"
                size="xs"
                onClick={() => onStage({ type: "drop_action", id: action.id })}
              >
                {t("desktop.ledger.inspector.drop")}
              </Button>
            </li>
          ))}
        </ul>
      )}

      {purchaseOpen && (
        <div className="grid gap-1">
          <span
            id={`documents-kind-${id}`}
            className="text-xs text-muted-foreground"
          >
            {t("desktop.ledger.inspector.documents.kind.label")}
          </span>
          <div
            role="radiogroup"
            aria-labelledby={`documents-kind-${id}`}
            className="ledger-document-kind flex flex-wrap gap-1"
          >
            {(["purchase", "other"] as const).map((choice) => (
              <Button
                key={choice}
                role="radio"
                aria-checked={chosenRole === choice}
                variant={chosenRole === choice ? "outline" : "ghost"}
                size="xs"
                disabled={lock !== null || pending?.probe.kind === "refused"}
                onClick={() => choose(choice)}
              >
                {t(
                  choice === "purchase"
                    ? "desktop.ledger.inspector.documents.kind.purchase"
                    : "desktop.ledger.inspector.documents.kind.other",
                )}
              </Button>
            ))}
          </div>
          {pending ? (
            <>
              {pending.probe.kind !== "refused" && (
                <p className="text-xs text-muted-foreground">
                  {t("desktop.ledger.inspector.documents.kind.pending", {
                    file: pending.name,
                  })}
                </p>
              )}
              <PendingDocument
                file={pending}
                onUseProposal={() => stageFile(pending, "purchase")}
                onDrop={() => setPending(null)}
              />
            </>
          ) : (
            !chosenRole && (
              <p className="text-xs text-muted-foreground">
                {t("desktop.ledger.inspector.documents.kind.choose")}
              </p>
            )
          )}
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Combobox
          label={t("desktop.ledger.inspector.documents.attach_existing")}
          value={null}
          options={attachable}
          placeholder={t("desktop.ledger.inspector.documents.search")}
          footer={
            free.more !== null ? (
              <Button
                variant="ghost"
                size="sm"
                className="w-full"
                onClick={free.more}
              >
                {t("desktop.ledger.documents.more_records")}
              </Button>
            ) : undefined
          }
          emptyLabel={
            freeReading
              ? t("desktop.ledger.loading")
              : t("desktop.ledger.inspector.documents.no_free")
          }
          onCommit={(chosen) => {
            const record = free.items?.find(
              (record) => record.evidence_id === chosen,
            );
            if (!record || !role) return;
            onStage({
              type: "stage_action",
              action: {
                id: `attach:${id}:${chosen}`,
                kind: "attach",
                transactionId: id,
                ...documentAttachmentReference(record, role),
              },
            });
            setChosenRole(null);
            say(t("desktop.ledger.inspector.documents.attach_staged"));
          }}
        >
          <Button
            variant="outline"
            size="sm"
            disabled={lock !== null || role === null}
          >
            <Icon name="attach" />
            {t("desktop.ledger.inspector.documents.attach_existing")}
          </Button>
        </Combobox>
        <Button
          variant="outline"
          size="sm"
          disabled={lock !== null || picking}
          onClick={() => void pick()}
        >
          <Icon name="folder" />
          {t("desktop.ledger.inspector.documents.add_file")}
        </Button>
      </div>
      {pickFailed && (
        <p role="alert" className="text-sm">
          {t("desktop.ledger.inspector.documents.pick_failed")}
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        {t("desktop.ledger.inspector.documents.hint")}
      </p>
    </div>
  );
}
