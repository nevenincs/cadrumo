import settings from "virtual:operational-settings";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Toast } from "@/components/ui/toast";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { facts } from "../../../shell/compose";
import type { LedgerPort } from "../../../shell/ledger";
import type { StageEvent, StageState } from "../../../shell/ledgerStage";
import { useNavigationGuard } from "../../../shell/navigation/hooks";
import { useStrings } from "../../../shell/strings";
import { SidePaneNotices } from "../../panes/SidePaneNotices";
import { formatInstantDay } from "../../../shared/dateFormats";
import {
  AttachmentQueue,
  ConsentHistory,
  FolderIntake,
  ReaderReadiness,
} from "./DocumentPanels";
import { DraftReview } from "./DraftReview";
import { typedEdits, type ReviewEdits } from "./documentsModel";
import { reasonLabel, unreadFieldsText } from "./documentWords";
import { EvidenceRecords } from "./EvidenceRecords";
import { ServedStep } from "./ServedStep";
import { useLedgerAllPages, useLedgerPages } from "../useLedgerPages";
import { useWritePause } from "../WritePause";
import { useLedgerRead } from "./useLedgerRead";
import type { LedgerTransactionReviewProjection } from "../../../shell/ledgerReadContract";

/** The viewer's share of the review's width, in percent, at first. */
const VIEWER_SHARE = 45;
export const DOCUMENT_TABS = [
  "review",
  "records",
  "attachments",
  "folder",
  "sent",
  "readers",
] as const;
export type DocumentTab = (typeof DOCUMENT_TABS)[number];

/**
 * The Documents section: the readings waiting for review, every evidence
 * record, the attachments waiting to be read, folder intake, what left this
 * computer to be read, and what can read documents here. A reading is a
 * proposal: it becomes an invoice only when the person confirms it.
 */
export function DocumentsSection({
  port,
  reader,
  locale,
  shown,
  rows,
  stage,
  onStage,
}: {
  port: LedgerPort;
  reader: string | null;
  locale: string;
  shown: boolean;
  /** The period's movements as read, for the links a confirmation offers
   * and the records attached to them. */
  rows: LedgerTransactionReviewProjection[] | null;
  stage: StageState;
  onStage(event: StageEvent): void;
}) {
  const t = useStrings();
  const [tab, setTab] = useState<DocumentTab>("review");
  const [current, setCurrent] = useState<string | null>(null);
  const [record, setRecord] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  // Readings confirmed here, kept in the list until another is chosen so
  // the confirmation and its link offer stay on screen.
  const [done, setDone] = useState<ReadonlySet<string>>(new Set());
  // What the person typed in each document's review, kept while they look
  // at another one: switching documents in the queue loses nothing.
  const [held, setHeld] = useState<ReadonlyMap<string, ReviewEdits>>(new Map());
  const hold = useCallback(
    (reference: string, edits: ReviewEdits | null) =>
      setHeld((before) => {
        if (
          edits === null
            ? !before.has(reference)
            : before.get(reference) === edits
        )
          return before;
        const after = new Map(before);
        if (edits === null) after.delete(reference);
        else after.set(reference, edits);
        return after;
      }),
    [],
  );
  const queueList = useRef<HTMLUListElement>(null);
  // With a document open the list folds to a rail of its documents and
  // their open findings, so the page and what was read get the width.
  const [listOpen, setListOpen] = useState(false);
  // The viewer's share of the review's width, kept while documents change.
  const [viewerShare, setViewerShare] = useState(VIEWER_SHARE);
  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(
      () => setToast(null),
      settings.ledger_toast_ms,
    );
    return () => window.clearTimeout(timer);
  }, [toast]);

  const { round } = useWritePause();
  // The queue is read a page at a time, newest first, and each row names
  // its document and says whether an evidence record keeps it.
  const queue = useLedgerPages(
    port,
    "ledger.evidence.review.list",
    {},
    `${reader}`,
    reader !== null && shown,
  );
  const queueFailed = queue.failure !== null && queue.items === null;
  const pending = useMemo(
    () =>
      new Map(
        (queue.items ?? []).map((row) => [
          row.evidence_reference,
          row.drafted_at,
        ]),
      ),
    [queue.items],
  );
  const reviewHasRows = (queue.items?.length ?? 0) > 0;
  // The records tab shows the records a page at a time.
  const recordPages = useLedgerPages(
    port,
    "ledger.evidence.list",
    {},
    `${reader}`,
    reader !== null && shown && tab === "records",
  );
  const recordsFailed =
    recordPages.failure !== null && recordPages.items === null;
  const recordsRead = recordPages.items !== null;
  const records = { reread: recordPages.reread };
  // A document in review is matched against every invoice of the profile.
  const [invoicesRound, setInvoicesRound] = useState(0);
  const invoicesAll = useLedgerAllPages(
    port,
    "ledger.invoice.list",
    {},
    `${reader}:${round}:${invoicesRound}`,
    reader !== null && shown && tab === "review" && reviewHasRows,
  );
  const invoices = useMemo(
    () => ({ reread: () => setInvoicesRound((count) => count + 1) }),
    [],
  );
  const attachments = useLedgerRead(
    port,
    reader,
    shown && tab === "attachments",
    "ledger.evidence.attachment_queue",
    {},
  );
  // Each half of what left this computer, a page at a time, each row named
  // by the backend.
  const sentShown = reader !== null && shown && tab === "sent";
  const dispatches = useLedgerPages(
    port,
    "ledger.evidence.consent.list",
    { part: "dispatches" },
    `${reader}:dispatches`,
    sentShown,
  );
  const artefacts = useLedgerPages(
    port,
    "ledger.evidence.consent.list",
    { part: "artefacts" },
    `${reader}:artefacts`,
    sentShown,
  );
  // The pause's re-read reads each paged list again in place: a list keyed
  // on it would start over, and the review or record open on one of its
  // rows (with what it says) would be taken down while it reads.
  const pausedRound = useRef(round);
  const { reread: rereadDispatches } = dispatches;
  const { reread: rereadArtefacts } = artefacts;
  const { reread: rereadQueuePages } = queue;
  const { reread: rereadRecordPages } = recordPages;
  useEffect(() => {
    if (pausedRound.current === round) return;
    pausedRound.current = round;
    rereadQueuePages();
    rereadRecordPages();
    rereadDispatches();
    rereadArtefacts();
  }, [
    round,
    rereadQueuePages,
    rereadRecordPages,
    rereadDispatches,
    rereadArtefacts,
  ]);
  const rereadAll = () => {
    queue.reread();
    records.reread();
    invoices.reread();
  };
  // An apply reads the page's movements again once it settles, and what it
  // saved (an attach, for one) can take a document out of the queue: the
  // queue and the lists are read again with them.
  const settledRows = stage.applied ? rows : null;
  const seenRows = useRef(settledRows);
  const { reread: rereadQueue } = queue;
  const { reread: rereadRecords } = records;
  const { reread: rereadInvoices } = invoices;
  useEffect(() => {
    if (settledRows === seenRows.current) return;
    seenRows.current = settledRows;
    if (settledRows === null) return;
    rereadQueue();
    rereadRecords();
    rereadInvoices();
  }, [settledRows, rereadQueue, rereadRecords, rereadInvoices]);

  const waiting = useMemo(() => queue.items ?? [], [queue.items]);
  // A profile fact every confirm needs and the profile does not state: said
  // once for the whole queue, in the backend's words, with the step that
  // supplies it. A draft with no finding of its own is not ready while it
  // stands.
  const precondition = queue.page?.confirm_precondition ?? null;
  const recordList = useMemo(
    () => recordPages.items ?? [],
    [recordPages.items],
  );
  const inReview = useMemo(
    () =>
      new Set(
        waiting
          .map((row) => row.evidence_reference)
          .filter((reference) => !done.has(reference)),
      ),
    [waiting, done],
  );
  // Edits kept for a document still in the queue are asked about before a
  // navigation takes the section down, as the shown one's are.
  useNavigationGuard(
    "ledger/documents",
    waiting.some((row) => {
      const edits = held.get(row.evidence_reference);
      return edits !== undefined && typedEdits(edits);
    })
      ? "dirty"
      : "clean",
    { discard: () => setHeld(new Map()) },
  );
  const choose = (reference: string) => {
    if (done.size) {
      setDone(new Set());
      queue.reread();
    }
    setCurrent(reference);
  };
  const selected =
    waiting.find((row) => row.evidence_reference === current) ??
    waiting[0] ??
    null;
  // The selected document's evidence record, read by its key.
  const selectedRecord = useLedgerRead(
    port,
    reader,
    shown && tab === "review" && selected?.reference_kind === "evidence",
    "ledger.evidence.view",
    selected?.reference_kind === "evidence"
      ? { evidence_id: selected.evidence_reference }
      : null,
    selected?.evidence_reference ?? "",
  );
  const selectedOutcome = selectedRecord.read.value?.outcome;
  const nameOf = (reference: string, index?: number) => {
    const found = waiting.find(
      (row) => row.evidence_reference === reference,
    )?.source_file_name;
    if (found) return found;
    // A document with no name is told apart by its place in the queue.
    const place =
      index ?? waiting.findIndex((row) => row.evidence_reference === reference);
    return t("desktop.ledger.documents.attachment_named", {
      n: place >= 0 ? place + 1 : waiting.length + 1,
    });
  };
  /** Moves the focus on to the next document still to review after the
   * one shown, wrapping round; with none left, to the one shown. */
  const focusNext = () => {
    const items = [
      ...(queueList.current?.querySelectorAll<HTMLElement>(
        ".ledger-review-item",
      ) ?? []),
    ];
    const at = items.findIndex(
      (item) => item.dataset.reference === selected?.evidence_reference,
    );
    const after = [...items.slice(at + 1), ...items.slice(0, Math.max(at, 0))];
    const next =
      after.find((item) => !done.has(item.dataset.reference ?? "")) ??
      items[at] ??
      null;
    next?.focus();
  };
  const openReview = (reference: string) => {
    rereadAll();
    setDone(new Set());
    setCurrent(reference);
    setTab("review");
  };

  let review;
  if (queueFailed || (tab === "records" && recordsFailed)) {
    review = (
      <EmptyState
        className="ledger-documents-failed"
        icon="alert"
        description={
          <span role="alert">{t("desktop.ledger.documents.read_failed")}</span>
        }
      >
        <Button variant="outline" onClick={rereadAll}>
          {t("desktop.ledger.retry")}
        </Button>
      </EmptyState>
    );
  } else if (queue.items === null || (tab === "records" && !recordsRead))
    review = (
      <EmptyState
        className="ledger-documents-loading"
        role="status"
        busy
        description={t("desktop.ledger.loading")}
      />
    );
  else if (waiting.length === 0)
    review = (
      <EmptyState
        className="ledger-review-empty"
        icon="check"
        description={t("desktop.ledger.documents.nothing_to_review")}
      >
        <Button variant="outline" onClick={() => setTab("folder")}>
          <Icon name="upload" />
          {t("desktop.ledger.documents.add_documents")}
        </Button>
      </EmptyState>
    );
  else
    review = (
      <div className="flex min-h-0 flex-1 flex-col">
        {precondition !== null && (
          <SidePaneNotices>
            <Alert
              tone="warning"
              icon={<Icon name="alert" />}
              className="ledger-review-precondition"
            >
              <span>{precondition.words}</span>
              <ServedStep
                step={precondition.next_step}
                className="justify-self-start"
              />
            </Alert>
          </SidePaneNotices>
        )}
        <div className="flex min-h-0 flex-1">
          <div
            className={`ledger-review-list flex min-h-0 shrink-0 flex-col border-r border-border ${
              listOpen ? "w-1/3" : "w-rail"
            }`}
            data-open={listOpen || undefined}
          >
            <div
              className={`flex border-b border-border p-1 ${listOpen ? "justify-end" : "justify-center"}`}
            >
              <IconButton
                className="ledger-review-list-toggle"
                label={
                  listOpen
                    ? t("desktop.ledger.documents.list_hide")
                    : t("desktop.ledger.documents.list_show")
                }
                aria-expanded={listOpen}
                onClick={() => setListOpen(!listOpen)}
              >
                <Icon name={listOpen ? "back" : "forward"} size="sm" />
              </IconButton>
            </div>
            <ul
              ref={queueList}
              className="ledger-review-queue min-h-0 flex-1 overflow-y-auto"
              aria-label={t("desktop.ledger.documents.queue")}
            >
              {waiting.map((row, index) => {
                const name = nameOf(row.evidence_reference, index);
                const confirmedHere = done.has(row.evidence_reference);
                // A row the backend says leaves fields a confirm needs unread
                // is not ready, whatever its findings.
                const unread = unreadFieldsText(t, row.unread_fields);
                const state = confirmedHere ? (
                  <span className="inline-flex items-center gap-1">
                    <Icon name="check" size="xs" className="text-success" />
                    {listOpen && t("desktop.ledger.documents.confirmed_short")}
                  </span>
                ) : row.blocking_count > 0 ? (
                  <Badge
                    variant="warning"
                    aria-label={t("desktop.ledger.documents.findings_open", {
                      count: row.blocking_count,
                    })}
                    title={facts(
                      t,
                      (row.reasons ?? []).map((_, at) =>
                        reasonLabel(t, row.reason_words?.[at]),
                      ),
                    )}
                  >
                    <Icon name="alert" size="xs" />
                    {row.blocking_count}
                  </Badge>
                ) : precondition !== null || unread !== null ? (
                  <span
                    className="inline-flex items-center gap-1 text-warning"
                    title={precondition?.words ?? unread ?? undefined}
                  >
                    <Icon name="alert" size="xs" />
                    <span className={listOpen ? undefined : "sr-only"}>
                      {precondition?.words ?? unread}
                    </span>
                  </span>
                ) : listOpen ? (
                  <span>{t("desktop.ledger.documents.ready_to_confirm")}</span>
                ) : (
                  <span className="sr-only">
                    {t("desktop.ledger.documents.ready_to_confirm")}
                  </span>
                );
                const item = (
                  <button
                    type="button"
                    className={`ledger-review-item grid w-full cursor-pointer gap-0.5 border-b border-border text-left hover-wash aria-[current=true]:bg-selected ${
                      listOpen ? "px-3 py-2" : "justify-items-center px-1 py-2"
                    }`}
                    aria-current={
                      row.evidence_reference === selected?.evidence_reference ||
                      undefined
                    }
                    data-reference={row.evidence_reference}
                    onClick={() => choose(row.evidence_reference)}
                  >
                    {listOpen ? (
                      <>
                        <span className="truncate font-medium">{name}</span>
                        <span className="flex flex-wrap items-center gap-1 text-sm text-muted-foreground">
                          {state}
                          <span className="ml-auto tabular-nums">
                            {formatInstantDay(locale, row.drafted_at)}
                          </span>
                        </span>
                      </>
                    ) : (
                      <>
                        <Icon name="page" size="sm" />
                        <span className="sr-only">{name}</span>
                        {state}
                      </>
                    )}
                  </button>
                );
                return (
                  <li key={row.evidence_reference}>
                    {listOpen ? (
                      item
                    ) : (
                      <Tooltip>
                        <TooltipTrigger asChild>{item}</TooltipTrigger>
                        <TooltipContent side="right">{name}</TooltipContent>
                      </Tooltip>
                    )}
                  </li>
                );
              })}
              {queue.more !== null && (
                <li>
                  <Button
                    variant="ghost"
                    className="ledger-review-more w-full"
                    onClick={queue.more}
                  >
                    {listOpen ? (
                      t("desktop.ledger.documents.more_to_review")
                    ) : (
                      <>
                        <Icon name="forward" size="sm" />
                        <span className="sr-only">
                          {t("desktop.ledger.documents.more_to_review")}
                        </span>
                      </>
                    )}
                  </Button>
                </li>
              )}
            </ul>
          </div>
          <div className="flex min-h-0 min-w-0 flex-1">
            {selected && (
              <DraftReview
                key={selected.evidence_reference}
                port={port}
                reader={reader}
                locale={locale}
                evidenceReference={selected.evidence_reference}
                reference={{
                  kind: selected.reference_kind,
                  id: selected.evidence_reference,
                }}
                record={
                  selectedOutcome?.kind === "success"
                    ? selectedOutcome.record
                    : null
                }
                fileName={nameOf(selected.evidence_reference)}
                held={held.get(selected.evidence_reference)}
                onHold={(edits) => hold(selected.evidence_reference, edits)}
                invoices={
                  invoicesAll?.kind === "ready" ? invoicesAll.items : null
                }
                rows={rows}
                stage={stage}
                onStage={onStage}
                onWritten={() => {
                  records.reread();
                  invoices.reread();
                }}
                onLeft={rereadAll}
                onConfirmed={(reference) => {
                  hold(reference, null);
                  setDone((before) => new Set([...before, reference]));
                }}
                onLinkStaged={focusNext}
                viewerShare={viewerShare}
                onViewerShare={setViewerShare}
                say={setToast}
              />
            )}
          </div>
        </div>
      </div>
    );

  return (
    <Tabs
      value={tab}
      onValueChange={(value) => setTab(value as DocumentTab)}
      className="ledger-documents flex min-h-0 flex-1 flex-col"
    >
      <TabsList
        aria-label={t("desktop.ledger.documents.tabs")}
        className="ledger-documents-tabs overflow-x-auto border-b border-border px-2"
      >
        {DOCUMENT_TABS.map((value) => (
          <TabsTrigger key={value} value={value} className="text-sm">
            {t(`desktop.ledger.documents.tab.${value}`)}
            {value === "review" && inReview.size > 0 && (
              <Badge
                className="tabular-nums"
                aria-label={t("desktop.ledger.documents.to_review", {
                  count: inReview.size,
                })}
              >
                {inReview.size}
              </Badge>
            )}
          </TabsTrigger>
        ))}
      </TabsList>
      <TabsContent value="review" className="flex min-h-0 flex-col">
        {review}
      </TabsContent>
      <TabsContent value="records" className="flex min-h-0 flex-col">
        {recordPages.items !== null ? (
          <EvidenceRecords
            more={recordPages.more}
            moreFailed={recordPages.failure !== null}
            port={port}
            locale={locale}
            records={recordList}
            rows={rows}
            inReview={inReview}
            pending={pending}
            readings={queueFailed ? null : waiting}
            precondition={precondition?.words ?? null}
            selected={record}
            onSelect={setRecord}
            onWritten={rereadAll}
            onReview={openReview}
            say={setToast}
          />
        ) : (
          review
        )}
      </TabsContent>
      <TabsContent value="attachments" className="overflow-y-auto">
        <AttachmentQueue
          port={port}
          locale={locale}
          read={attachments.read}
          pending={pending}
          onRetry={attachments.reread}
          onReview={openReview}
        />
      </TabsContent>
      <TabsContent value="folder" className="overflow-y-auto">
        <FolderIntake port={port} onWritten={rereadAll} />
      </TabsContent>
      <TabsContent value="sent" className="overflow-y-auto">
        <ConsentHistory
          locale={locale}
          dispatches={dispatches}
          artefacts={artefacts}
          onRetry={() => {
            dispatches.reread();
            artefacts.reread();
          }}
        />
      </TabsContent>
      <TabsContent value="readers" className="overflow-y-auto">
        <ReaderReadiness />
      </TabsContent>
      <Toast className="ledger-documents-toast">{toast}</Toast>
    </Tabs>
  );
}
