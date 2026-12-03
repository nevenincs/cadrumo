import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Icon, type IconName } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import type {
  FilePicks,
  FileToken,
  LedgerDecision,
  LedgerOutcome,
  LedgerReview,
} from "../../../shell/ledger";
import { failureCode } from "../../../errors";
import {
  MODELO_ACTOR,
  type ModeloPort,
  type ModeloResult,
  type ModeloReviewDocument,
  type ModeloSaveFormat,
} from "../../../shell/modelo";
import type {
  ModeloExportArtefact,
  OutputLanguage,
  RecordedCalculationNote,
} from "../../../shell/modeloContract/modelo";
import type {
  ModeloExportDisclosure,
  ModeloExportRequest,
} from "../../../shell/modeloContract/modeloExport";
import type { ModeloWorkbenchFormProjectionV1 } from "../../../shell/modeloContract/modeloWorkForm";
import { formatTime } from "../../../shared/dateFormats";
import { AEAT_SEDE } from "../../../shell/links";
import { useStrings } from "../../../shell/strings";
import type { FormSession } from "../form/session";
import { CalculationNotes } from "../workspace/CalculationNotes";
import { Settlement } from "../workspace/Settlement";
import { useModeloOperation } from "../WriteScope";
import { useModeloReading } from "../WriteHoldNotice";
import { servedRefusal, type WindowPlace } from "../../../shell/refusal";
import { RefusalNotice } from "../../RefusalNotice";
import { servedNextStep, type LedgerErrorDetail } from "../../../shell/ledger";
import { exportWarnings, type ExportWarning } from "./exportDisclosures";
import {
  ReconciliationResult,
  type ReconciliationReport,
} from "./ReconciliationResult";
import type { OperationRun } from "./operationRun";
import { endBusy, writeEndLine } from "./writeEnd";
import type {
  ModeloExportRequestField,
  ModeloFormArtefactOption,
  ModeloFormElection,
  ModeloFormNextAction,
} from "../../../shell/modeloContract/modeloWork";

// Export and record: the official file written to a place the filer picks,
// the filing recorded here, the AEAT's receipt added, and the other copies.
// Nothing here is sent to the AEAT: export writes a local file the filer
// uploads themselves, and recording the filing is local. The saved
// calculation can also be published, after the filer reviews what leaves,
// as a readable copy in the profile's Google Drive folder. Whether a step may
// be taken is the read model's: its export hold, its file view and its
// recorded filing. Each write is sent once; one whose outcome was not seen
// holds every write until completion is confirmed and the declaration is read again.

type Write =
  | "export"
  | "record"
  | "receipt"
  | "declaration"
  | Exclude<ModeloExportArtefact, "fichero_boe">
  | "export_archive"
  | "google";

/** What the last write on this view came to, for its notice. */
type Notice =
  | { kind: "busy"; write: Write }
  | {
      kind: "saved";
      write: Write;
      name: string;
      /** What the result warns of beside the file. */
      warnings: readonly ExportWarning[];
    }
  | { kind: "recorded" }
  /** The readable copy is in Google Drive, at `url`. */
  | { kind: "published"; url: string }
  /** It committed, and what it answered could not be read. */
  | { kind: "done" }
  | { kind: "comparison"; report: ReconciliationReport }
  /** `words` is why, as the backend served it; null when it served none.
   * `detail` is the error detail it settled with, null when it carried
   * none. */
  | {
      kind: "refused";
      write: Write;
      words: string | null;
      detail: LedgerErrorDetail | null;
    }
  /** `malformed` is true where the runtime refused what the window sent as
   * a request its contract does not accept: the window's fault, not the
   * filer's data. `choice` is why a file dialog led to nothing being sent. */
  | { kind: "not_sent"; write: Write; malformed?: boolean; choice?: Choice }
  /** The saved file could not be shown in its folder; `code` is why. */
  | { kind: "reveal_failed"; code: string };

/** Why a file dialog's answer led to nothing being sent: it was closed
 * without a file, its file was not of a kind the step takes, the host could
 * not use the file it answered, or the declaration changed while it was open. */
type Choice = "not_made" | "wrong_kind" | "refused" | "overtaken";
const CHOICE_WORDS = {
  not_made: "workspace.modelo.outcome.choice_not_made",
  wrong_kind: "workspace.modelo.outcome.choice_wrong_kind",
  refused: "workspace.modelo.outcome.choice_refused",
  overtaken: "workspace.modelo.outcome.choice_overtaken",
} as const satisfies Record<Choice, string>;

/** The runtime's code for a request its registered contract does not accept. */
const REQUEST_NOT_ACCEPTED = "invalid";

type Stage = {
  word: string;
  when: string;
  detail: string;
  state: "done" | "stale" | "open";
};
const STAGE_ICON: Record<Stage["state"], IconName> = {
  done: "check",
  stale: "alert",
  open: "clock",
};
const STAGE_TONE: Record<Stage["state"], string> = {
  done: "text-success",
  stale: "text-warning",
  open: "text-faint",
};

const COPY_ICON: Record<Write, IconName> = {
  export: "page",
  record: "tick",
  receipt: "paste",
  declaration: "page",
  calculation_report_pdf: "page",
  calculation_report_csv: "sheet",
  calculation_review_xlsx: "sheet",
  export_archive: "fileArchive",
  google: "sheet",
};

type GoogleReviewDocument = LedgerReview<
  ModeloReviewDocument<"export.google-review">
>;

function Card({
  icon,
  title,
  lead,
  describedBy,
  children,
}: {
  icon: IconName;
  title: string;
  lead: string;
  describedBy?: string;
  children: ReactNode;
}) {
  return (
    <section
      aria-label={title}
      aria-describedby={describedBy}
      className="flex flex-col gap-3 rounded-xl border border-border bg-card p-5"
    >
      <div className="flex items-start gap-3">
        <Icon name={icon} size="lg" className="mt-0.5 text-muted-foreground" />
        <div className="flex flex-1 flex-col gap-1">
          <h3 className="text-md font-medium">{title}</h3>
          <p className="text-base text-muted-foreground">{lead}</p>
        </div>
      </div>
      {children}
    </section>
  );
}

/**
 * The Export and record view of one declaration. `onTakeAction` takes the
 * action the read model names as lifting the export hold; `onReread` reads the declaration again after a write and when
 * the filer asks after an unknown outcome; `openLink` opens a public address
 * in the system browser.
 */
export function FilingView({
  envelope,
  port,
  language,
  session,
  onTakeAction,
  onReread,
  onRereadFiling,
  openLink,
}: {
  envelope: ModeloWorkbenchFormProjectionV1;
  port: ModeloPort;
  language: OutputLanguage;
  session: FormSession;
  onTakeAction: (action: ModeloFormNextAction) => void;
  onReread: () => Promise<boolean>;
  /** Reads only what this view rests on, which an export, a local filing or
   * a receipt changes; the whole declaration is read for anything else. */
  onRereadFiling: () => Promise<boolean>;
  openLink: (url: string) => void;
}) {
  const t = useStrings();
  const form = envelope.form.form;
  const header = envelope.header;
  const file = header.file;
  const recorded = form.filing;
  const hold = header.export_hold;
  const calculation = envelope.calculation_revision_id;
  const offer = envelope.export_offer;
  const receipt = envelope.receipt;
  const verifiedReceipt = receipt?.verified === true;
  const pending = session.stagedCount > 0;
  // Which artefacts are offered and whether each, and recording, can be
  // done now is the read model's, from the same gates the operations apply.
  const filing =
    offer?.file_format !== null
      ? (offer?.artefacts.find((option) => option.artefact === "fichero_boe") ??
        null)
      : null;
  const copies = (offer?.artefacts ?? []).filter(
    (
      option,
    ): option is ModeloFormArtefactOption & {
      artefact: Exclude<ModeloExportArtefact, "fichero_boe">;
    } => option.artefact !== "fichero_boe",
  );
  // The elections the filing file is exported with, as the filer answers
  // them; each starts at the read model's default.
  const [answers, setAnswers] = useState<
    Partial<Record<ModeloFormElection, string>>
  >({});
  const elections = offer?.asks_elections ? offer.elections : [];
  // Only an answerable election is sent, in the request field the read model
  // names; one with no answer and no default leaves the export to resolve it.
  const answered = Object.fromEntries(
    elections.flatMap((question) => {
      const answer = answers[question.election] ?? question.default;
      return question.state === "available" && answer !== null
        ? [[question.request_field, answer]]
        : [];
    }),
  ) as Partial<Pick<ModeloExportRequest, ModeloExportRequestField>>;
  // The file this view last saved, while it is still shown here.
  const [saved, setSaved] = useState<{ token: FileToken; write: Write } | null>(
    null,
  );

  const [notice, setNotice] = useState<Notice | null>(null);
  // A refusal stands for the declaration as it was read when it was refused.
  // The next read of the declaration, after a recalculation or a check, may
  // have taken its cause away, so it is not said again over that read.
  const readEnvelope = useRef(envelope);
  useEffect(() => {
    if (readEnvelope.current === envelope) return;
    readEnvelope.current = envelope;
    setNotice((shown) => (shown?.kind === "refused" ? null : shown));
  }, [envelope]);
  // What the last filing file's calculation noted, kept beside the file
  // while this view shows it, whatever is done after.
  const [notes, setNotes] = useState<readonly RecordedCalculationNote[]>([]);
  // What the last filing file leaves out, as its result disclosed it, kept
  // beside the file the same way.
  const [disclosure, setDisclosure] = useState<ModeloExportDisclosure | null>(
    null,
  );
  const {
    holds,
    target,
    hold: writeHold,
    run: runWrite,
  } = useModeloOperation();
  const picking = useRef(false);
  // The write whose save or open dialog is waiting for the filer.
  const [pickerFor, setPickerFor] = useState<Write | null>(null);
  const generation = useRef(0);
  const [confirming, setConfirming] = useState(false);
  const alive = useRef(true);
  useLayoutEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      generation.current += 1;
    };
  }, [port, envelope, pending, holds, target]);
  // The write being waited for, whether it is at its dialog or its answer.
  const working = notice?.kind === "busy" ? notice.write : pickerFor;
  // The window's own read of its own settled write has not answered yet; the
  // steps stay closed, and say why, until it has.
  const reading = useModeloReading(holds, target);
  const quiet = working !== null || writeHold !== undefined || pending;
  // A write that is not made and has nothing of its own to say is still said.
  const notDone = (write: Write, choice?: Choice) => {
    if (alive.current)
      setNotice({ kind: "not_sent", write, ...(choice ? { choice } : {}) });
  };

  const run = useCallback(
    async <Result,>(
      write: Write,
      start: () => Promise<LedgerOutcome<Result>>,
      settled: (result: Result) => Notice,
      tokens: FileToken[],
      keep: FileToken | null = null,
      review?: (operation: string) => Promise<LedgerOutcome<Result>>,
    ) => {
      const mine = generation.current;
      setNotice({ kind: "busy", write });
      let outcome: OperationRun<Result> | null = null;
      try {
        outcome = await runWrite(start, () => alive.current, review);
      } finally {
        console.info(writeEndLine(write, outcome));
        // The view is busy only while its write runs. A write that ended
        // with nothing for this view to say no longer holds its steps; the
        // declaration's hold says what is still to be done.
        if (alive.current) setNotice((shown) => endBusy(shown, write));
      }
      if (!outcome || !alive.current) {
        void port.forgetFiles(tokens);
        if (alive.current && mine === generation.current)
          setNotice({ kind: "not_sent", write });
        return;
      }
      // A file written here stays named so it can be shown in its folder.
      const written = outcome.kind === "settled" ? keep : null;
      void port.forgetFiles(tokens.filter((token) => token !== written));
      if (written) setSaved({ token: written, write });
      if (outcome.kind === "settled") setNotice(settled(outcome.result));
      else if (outcome.kind === "saved_unread") setNotice({ kind: "done" });
      else if (outcome.kind === "refused")
        setNotice({
          kind: "refused",
          write,
          words: outcome.words,
          detail: outcome.detail,
        });
      else if (outcome.kind === "not_sent")
        setNotice({
          kind: "not_sent",
          write,
          malformed: outcome.reason === REQUEST_NOT_ACCEPTED,
        });
      else {
        setNotice(null);
        return;
      }
      if (outcome.kind === "settled" || outcome.kind === "saved_unread")
        await (write === "declaration" ? onReread() : onRereadFiling());
    },
    [port, onReread, onRereadFiling, runWrite],
  );

  const stem = `modelo-${form.modelo}-${form.period.filing_year}-${form.period.code}`;
  const choose = async (write: Write, pick: () => Promise<FilePicks>) => {
    if (picking.current || quiet || !alive.current) return null;
    picking.current = true;
    setPickerFor(write);
    const mine = generation.current;
    const version = holds.admissionVersion(target);
    try {
      const picks = await pick();
      if (
        !alive.current ||
        mine !== generation.current ||
        holds.blocking(target) ||
        holds.admissionVersion(target) !== version
      ) {
        void port.forgetFiles(picks.files.map((file) => file.token));
        if (mine === generation.current) notDone(write, "overtaken");
        return null;
      }
      void port.forgetFiles(picks.files.slice(1).map((file) => file.token));
      const chosen = picks.files[0] ?? null;
      // A dialog that answered no file writes nothing, and says why: it was
      // closed without one, or its file was not of a kind the step takes.
      if (!chosen)
        notDone(write, picks.refused > 0 ? "wrong_kind" : "not_made");
      return chosen;
    } catch {
      // The host could not use what the dialog answered, such as a place
      // it may not write to.
      if (alive.current && mine === generation.current)
        setNotice({ kind: "not_sent", write, choice: "refused" });
      return null;
    } finally {
      picking.current = false;
      if (alive.current) setPickerFor(null);
    }
  };
  const save = (write: Write, format: ModeloSaveFormat, name: string) =>
    choose(write, () =>
      port.saveFile(
        format,
        t(`workspace.modelo.filing.filter.${format}`),
        `${name}.${format}`,
      ),
    );

  const exportFile = async (
    write: "export" | Exclude<ModeloExportArtefact, "fichero_boe">,
  ) => {
    if (quiet) return;
    if (!calculation) return notDone(write);
    const artefact: ModeloExportArtefact =
      write === "export" ? "fichero_boe" : write;
    // The offer says what kind of file each artefact is saved as, and which
    // operation writes it.
    const option = offer?.artefacts.find(
      (offered) => offered.artefact === artefact,
    );
    const format: ModeloSaveFormat | null = option?.save_format ?? null;
    if (!option || format === null) return notDone(write);
    const picked = await save(write, format, stem);
    if (!picked) return;
    if (option.operation === "export.calculation-review-xlsx") {
      await run(
        write,
        () =>
          port.submit("export.calculation-review-xlsx", {
            calculation_revision_id: calculation,
            output_path: picked.token,
            // The save dialog asked before replacing a file it named.
            replace_existing: true,
            report_language: language,
          }),
        () => ({
          kind: "saved",
          write,
          name: picked.name,
          warnings: [],
        }),
        [picked.token],
        picked.token,
      );
      return;
    }
    await run(
      write,
      () =>
        port.submit(
          "modelo.export",
          {
            calculation_revision_id: calculation,
            output_path: picked.token,
            // The save dialog asked before replacing a file it named, so a
            // file exported again may be written over the earlier one.
            replace_existing: true,
            artefact,
            report_language: language,
            ...(write === "export" ? answered : {}),
            actor: MODELO_ACTOR,
          },
          envelope.work_unit_id,
        ),
      (result: ModeloResult<"modelo.export">) => {
        if (write === "export") {
          setNotes(result.fichero_boe?.calculation_notes ?? []);
          setDisclosure(result.disclosure);
        }
        return {
          kind: "saved",
          write,
          name: picked.name,
          warnings: exportWarnings(result),
        };
      },
      [picked.token],
      picked.token,
    );
  };

  const buildArchive = async () => {
    if (quiet) return;
    if (!calculation) return notDone("export_archive");
    const picked = await save("export_archive", "zip", stem);
    if (!picked) return;
    await run(
      "export_archive",
      () =>
        port.submit(
          "modelo.export_archive.build",
          {
            calculation_revision_id: calculation,
            output_path: picked.token,
            actor: MODELO_ACTOR,
          },
          envelope.work_unit_id,
        ),
      () => ({
        kind: "saved",
        write: "export_archive",
        name: picked.name,
        warnings: [],
      }),
      [picked.token],
      picked.token,
    );
  };

  // The review a Google publication waits on, while the filer reads it, and
  // the answer it waits for. A view that goes away declines it.
  const [reviewing, setReviewing] = useState<GoogleReviewDocument | null>(null);
  const answerReview = useRef<((decision: LedgerDecision) => void) | null>(
    null,
  );
  useEffect(
    () => () => {
      answerReview.current?.("reject");
      answerReview.current = null;
    },
    [],
  );
  const decide = (decision: LedgerDecision) => {
    const answer = answerReview.current;
    answerReview.current = null;
    setReviewing(null);
    if (answer) answer(decision);
    else console.info(`google review ${decision}: no review is waiting`);
  };

  const publishToGoogle = async () => {
    if (quiet) return;
    if (!calculation) return notDone("google");
    await run(
      "google",
      () =>
        port.submit("export.google-review", {
          calculation_revision_id: calculation,
          publication_id: crypto.randomUUID(),
        }),
      (result: ModeloResult<"export.google-review">) => ({
        kind: "published",
        url: result.spreadsheet_url,
      }),
      [],
      null,
      async (operation) => {
        const document =
          await port.review<ModeloReviewDocument<"export.google-review">>(
            operation,
          );
        const decision = await new Promise<LedgerDecision>((resolve) => {
          if (!alive.current) return resolve("reject");
          answerReview.current = resolve;
          setReviewing(document);
        });
        return (await port.answer(
          operation,
          document.review_digest,
          decision,
        )) as LedgerOutcome<ModeloResult<"export.google-review">>;
      },
    );
  };

  const record = async () => {
    setConfirming(false);
    const report = envelope.verification_report_id;
    if (quiet) return;
    if (!calculation || !report) return notDone("record");
    await run(
      "record",
      () =>
        port.submit(
          "modelo.work.file",
          {
            approval: {
              calculation_revision_id: calculation,
              verification_report_id: report,
            },
            actor: MODELO_ACTOR,
          },
          envelope.work_unit_id,
        ),
      () => ({ kind: "recorded" }),
      [],
    );
  };

  const importEvidence = async (sourceKind: "justificante" | "declaration") => {
    if (quiet) return;
    const write = sourceKind === "justificante" ? "receipt" : "declaration";
    const picked = await choose(write, () =>
      port.pickFile(
        "evidence",
        t(
          sourceKind === "justificante"
            ? "workspace.modelo.filing.filter.receipt"
            : "workspace.modelo.filing.filter.declaration",
        ),
      ),
    );
    if (!picked) return;
    await run(
      write,
      () =>
        port.submit("modelo.reconcile.import", {
          work_unit_id: envelope.work_unit_id,
          calculation_revision_id: calculation,
          source_kind: sourceKind,
          source_path: picked.token,
          actor: MODELO_ACTOR,
        }),
      (result: ModeloResult<"modelo.reconcile.import">) => ({
        kind: "comparison",
        report: {
          verdict: result.verdict,
          diffs: result.diffs,
          advisories: result.advisories,
          narrative: result.narrative,
        },
      }),
      [picked.token],
    );
  };

  /** Shows the file this view last wrote for `write` in its folder. */
  const reveal = (write: Write) =>
    saved?.write === write && (
      <Button
        variant="ghost"
        size="sm"
        onClick={() => {
          void port.revealFile(saved.token).catch((error: unknown) => {
            setSaved(null);
            setNotice({ kind: "reveal_failed", code: failureCode(error) });
          });
        }}
      >
        <Icon name="folder" size="xs" />
        {t("workspace.modelo.filing.show_in_folder")}
      </Button>
    );
  // The named file is forgotten when the view goes.
  const savedToken = saved?.token ?? null;
  useEffect(
    () => () => {
      if (savedToken) void port.forgetFiles([savedToken]);
    },
    [port, savedToken],
  );

  const fileStale = file !== null && !file.current;
  const mayExport = filing?.availability.available === true;
  const recordAvailability = offer?.record ?? null;
  const mayRecord = recordAvailability?.available === true;
  const holdId = useId();
  const recordHintId = useId();
  const sharedHold = !recorded ? hold : null;
  const sharedWords = sharedHold?.words ?? null;
  const sharesHold = (
    availability:
      { available: boolean; words: string | null } | null | undefined,
  ) =>
    sharedWords !== null &&
    availability?.available === false &&
    availability.words === sharedWords;
  const fileSharesHold = sharesHold(filing?.availability);
  const recordSharesHold = sharesHold(recordAvailability);
  // Why recording is closed while the served state offers it: the one
  // source of the button's disabled state is also the source of its words.
  const recordHeld = !recorded && mayRecord && quiet;
  const recordHeldWords = !recordHeld
    ? null
    : working !== null || reading
      ? // This view's own write or read is still running: it is progress,
        // not a refusal.
        t("desktop.navigation.in_progress")
      : writeHold?.phase === "running"
        ? t("desktop.navigation.busy")
        : writeHold?.phase === "refresh"
          ? t(
              writeHold.savedUnread
                ? "workspace.modelo.write_hold.saved_unread"
                : "workspace.modelo.write_hold.reload_needed",
            )
          : writeHold
            ? t(
                writeHold.operationId === null
                  ? "workspace.modelo.write_hold.unresolved"
                  : "workspace.modelo.write_hold.unknown",
              )
            : t("workspace.modelo.next.apply", { count: session.stagedCount });
  const copyOptions = [
    ...copies,
    ...(offer
      ? [{ artefact: "export_archive" as const, ...offer.export_archive }]
      : []),
  ];
  const notYet = t("workspace.modelo.filing.not_yet");
  const stages: Stage[] = [
    {
      word: t("workspace.modelo.origin.calculated"),
      when: calculation ? t("workspace.modelo.legend.name.done") : notYet,
      detail:
        header.result?.short_text ??
        t("workspace.modelo.header.own_calculation"),
      state: calculation ? "done" : "open",
    },
    {
      word: t("workspace.modelo.filing.file_exported"),
      when: file ? formatTime(language, file.exported_at) : notYet,
      detail: file ? file.stage_words : t("workspace.modelo.filing.file_local"),
      state: file ? (file.current ? "done" : "stale") : "open",
    },
    {
      word: t("workspace.declarations.calendar.user.filed"),
      when: recorded?.recorded_at
        ? formatTime(language, recorded.recorded_at)
        : notYet,
      detail: recorded
        ? t("workspace.modelo.filing.recorded_here")
        : t("workspace.modelo.filing.after_filing"),
      state: recorded ? "done" : "open",
    },
    {
      word: t("workspace.modelo.filing.at_aeat"),
      when: receipt?.verified_at
        ? formatTime(language, receipt.verified_at)
        : recorded
          ? t("workspace.modelo.filing.not_confirmed_yet")
          : "—",
      detail:
        receipt?.words ?? t("workspace.modelo.filing.add_receipt_to_confirm"),
      state: verifiedReceipt ? "done" : "open",
    },
  ];

  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-6">
      <div className="flex flex-col gap-1">
        <h2 className="font-serif text-lg text-foreground">
          {t("workspace.modelo.filing.title")}
        </h2>
        <p className="text-base text-muted-foreground">
          {t("workspace.modelo.filing.lead")}
        </p>
      </div>
      <ol className="grid grid-cols-2 gap-px overflow-hidden rounded-xl border border-border bg-border @3xl:grid-cols-4">
        {stages.map((stage) => (
          <li
            key={stage.word}
            className="flex flex-col gap-1 bg-card px-4 py-3"
          >
            <span className="flex items-center gap-1.5 text-sm font-medium">
              <Icon
                name={STAGE_ICON[stage.state]}
                size="xs"
                className={STAGE_TONE[stage.state]}
              />
              {stage.word}
            </span>
            <span className="text-sm text-muted-foreground">{stage.when}</span>
            <span className="text-xs text-faint">{stage.detail}</span>
          </li>
        ))}
      </ol>

      {/* What the last export, record or publication answered, and the
          work in progress, take turns in one place that keeps a line's
          height while empty, so their coming and going does not move the
          view. */}
      <div data-filing-status="" className="flex min-h-10 flex-col gap-3">
        {(working !== null || reading) && (
          <Alert tone="neutral" icon={<Spinner />}>
            {t("desktop.navigation.in_progress")}
          </Alert>
        )}
        {notice && notice.kind !== "busy" && (
          <FilingNotice
            notice={notice}
            openLink={openLink}
            onRecalculate={
              form.edit_closure === null && writeHold === undefined
                ? () => onTakeAction("recalculate")
                : null
            }
          />
        )}
      </div>
      {pending && (
        <Alert tone="warning" icon={<Icon name="edit" />}>
          {t("workspace.modelo.next.apply", { count: session.stagedCount })}
        </Alert>
      )}
      <ExportLimitations disclosure={disclosure} />
      <CalculationNotes notes={notes} />

      {sharedHold && (
        <Alert tone="warning" icon={<Icon name="alert" />}>
          <span className="flex flex-col items-start gap-1">
            <span id={holdId}>{sharedHold.words}</span>
            <Button
              size="xs"
              variant="link"
              className="p-0"
              data-hold-action={sharedHold.action}
              onClick={() => onTakeAction(sharedHold.action)}
            >
              {sharedHold.action !== "recorded" &&
                t(`workspace.modelo.next_button.${sharedHold.action}`)}
            </Button>
          </span>
        </Alert>
      )}

      <Card
        icon="page"
        title={t("workspace.modelo.filing.file_title")}
        describedBy={fileSharesHold ? holdId : undefined}
        lead={t("workspace.modelo.filing.file_format", {
          modelo: form.modelo,
        })}
      >
        {offer?.file_format_words && (
          <p className="text-sm text-muted-foreground">
            {offer.file_format_words}
          </p>
        )}
        {fileStale && !recorded && file.words !== sharedWords && (
          <Alert tone="warning" icon={<Icon name="alert" />}>
            {file.words}
          </Alert>
        )}
        {!recorded && (
          <Settlement
            questions={elections}
            answers={answers}
            disabled={quiet}
            onAnswer={(election, value) =>
              setAnswers((now) => ({ ...now, [election]: value }))
            }
          />
        )}
        <div className="flex flex-wrap items-center gap-2">
          {recorded && !offer?.export_again_words ? null : (
            <Button
              disabled={!mayExport || quiet}
              aria-describedby={fileSharesHold ? holdId : undefined}
              variant={file?.current ? "secondary" : "primary"}
              onClick={() => {
                void exportFile("export");
              }}
            >
              {working === "export" ? (
                <Spinner />
              ) : (
                <Icon name="download" size="xs" />
              )}
              {file
                ? t("workspace.modelo.filing.export_again")
                : t("workspace.modelo.filing.export_file")}
            </Button>
          )}
          {recorded && offer?.export_again_words && (
            <span className="text-sm text-muted-foreground">
              {offer.export_again_words}
            </span>
          )}
          {reveal("export")}
          {!recorded &&
            !fileSharesHold &&
            !mayExport &&
            filing?.availability.words && (
              <span className="text-sm text-muted-foreground">
                {filing.availability.words}
              </span>
            )}
          <Button
            variant="link"
            className="ml-auto"
            onClick={() => openLink(AEAT_SEDE)}
          >
            {t("workspace.modelo.filing.how_to_upload")}
            <Icon name="forward" size="xs" />
          </Button>
        </div>
      </Card>

      <section
        aria-label={t("workspace.modelo.filing.compare_declaration_title")}
        className="flex flex-col gap-2"
      >
        <h3 className="text-md font-medium">
          {t("workspace.modelo.filing.compare_declaration_title")}
        </h3>
        <p className="text-base text-muted-foreground">
          {t("workspace.modelo.filing.compare_declaration_lead")}
        </p>
        <div>
          <Button
            variant="outline"
            disabled={quiet}
            onClick={() => void importEvidence("declaration")}
          >
            {working === "declaration" ? (
              <Spinner />
            ) : (
              <Icon name="page" size="xs" />
            )}
            {t("workspace.modelo.filing.compare_declaration")}
          </Button>
        </div>
      </section>

      <Card
        icon="tick"
        title={t("workspace.modelo.filing.after_filed_title")}
        describedBy={recordSharesHold ? holdId : undefined}
        lead={t("workspace.modelo.filing.record_lead")}
      >
        <div className="flex flex-wrap items-center gap-2">
          {!recorded && (
            <Button
              variant="secondary"
              disabled={!mayRecord || quiet}
              aria-describedby={
                recordSharesHold
                  ? holdId
                  : recordHeldWords !== null
                    ? recordHintId
                    : undefined
              }
              onClick={() => setConfirming(true)}
            >
              {working === "record" && <Spinner />}
              {t("workspace.modelo.filing.record_as_filed")}
            </Button>
          )}
          <Button
            variant="outline"
            disabled={!recorded || verifiedReceipt || quiet}
            onClick={() => {
              void importEvidence("justificante");
            }}
          >
            {working === "receipt" ? (
              <Spinner />
            ) : (
              <Icon name="paste" size="xs" />
            )}
            {t("workspace.modelo.filing.add_receipt_pdf")}
          </Button>
          {!recordSharesHold && (
            <span
              id={recordHintId}
              data-record-hint={recordHeldWords !== null ? "held" : "served"}
              className="text-sm text-muted-foreground"
            >
              {!recorded
                ? mayRecord
                  ? (recordHeldWords ??
                    t("workspace.modelo.filing.also_other_way"))
                  : (recordAvailability?.words ??
                    t("workspace.modelo.filing.check_first"))
                : (receipt?.words ??
                  t("workspace.modelo.filing.receipt_missing"))}
            </span>
          )}
        </div>
      </Card>

      <section
        aria-label={t("workspace.modelo.filing.other_copies")}
        aria-describedby={
          copyOptions.some((option) => sharesHold(option.availability))
            ? holdId
            : undefined
        }
        className="flex flex-col gap-2"
      >
        <h3 className="text-sm font-medium text-muted-foreground">
          {t("workspace.modelo.filing.other_copies")}
        </h3>
        <ul className="grid grid-cols-1 gap-3 @3xl:grid-cols-2">
          {copyOptions.map((option) => {
            const { artefact: copy, words, availability } = option;
            // Each copy, the export archive too, is offered as the read
            // model says.
            const ready = availability.available;
            const shared = sharesHold(availability);
            const titleId = `${holdId}-${copy}`;
            return (
              <li
                key={copy}
                aria-labelledby={titleId}
                aria-describedby={shared ? holdId : undefined}
                className="flex flex-col gap-2 rounded-lg border border-border bg-card p-4"
              >
                <div className="flex items-center gap-2">
                  <Icon
                    name={COPY_ICON[copy]}
                    className="text-muted-foreground"
                  />
                  <span id={titleId} className="text-base font-medium">
                    {words}
                  </span>
                </div>
                <p className="text-sm text-muted-foreground">
                  {t(`workspace.modelo.filing.copy.${copy}.detail`)}
                </p>
                {availability?.words && !shared && (
                  <p className="text-xs text-faint">{availability.words}</p>
                )}
                <div className="mt-auto flex items-center gap-2 pt-1">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={!ready || quiet}
                    aria-describedby={shared ? holdId : undefined}
                    onClick={() => {
                      void (copy === "export_archive"
                        ? buildArchive()
                        : exportFile(copy));
                    }}
                  >
                    {working === copy && <Spinner />}
                    {t(`workspace.modelo.filing.copy.${copy}.action`)}
                  </Button>
                  {reveal(copy)}
                </div>
              </li>
            );
          })}
        </ul>
      </section>

      <Card
        icon="sheet"
        title={t("google_review.offer.title")}
        lead={t("google_review.notice.external_copy")}
      >
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            disabled={!calculation || quiet}
            aria-busy={working === "google"}
            onClick={() => {
              void publishToGoogle();
            }}
          >
            {working === "google" ? (
              <Spinner />
            ) : (
              <Icon name="upload" size="xs" />
            )}
            {t("google_review.publish")}
          </Button>
          {working === "google" && (
            <span
              role="status"
              className="flex items-center gap-2 text-sm text-muted-foreground"
              data-google-review="running"
            >
              <Spinner />
              {t("desktop.navigation.in_progress")}
            </span>
          )}
          {!calculation && (
            <span className="text-sm text-muted-foreground">
              {t("google_review.notice.calculation_required")}
            </span>
          )}
        </div>
      </Card>

      <GoogleReviewDialog document={reviewing} onDecide={decide} />

      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent
          windowName="modelo-file-confirm"
          closeLabel={t("workspace.modelo.key.close")}
        >
          <DialogHeader>
            <DialogTitle>
              {t("application.modelo.lifecycle.file_confirm_title")}
            </DialogTitle>
            <DialogDescription>
              {t("application.modelo.lifecycle.file_confirm_message")}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setConfirming(false)}>
              {t("application.modelo.lifecycle.file_confirm_cancel")}
            </Button>
            <Button
              onClick={() => {
                void record();
              }}
            >
              {t("application.modelo.lifecycle.file_confirm_accept")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function FilingNotice({
  notice,
  openLink,
  onRecalculate,
}: {
  notice: Exclude<Notice, { kind: "busy" }>;
  openLink: (url: string) => void;
  onRecalculate: (() => void) | null;
}) {
  const t = useStrings();
  switch (notice.kind) {
    case "saved":
      return (
        <Alert tone="success" icon={<Icon name="check" />}>
          <span className="flex flex-col gap-1">
            <span>
              {t("workspace.modelo.filing.saved", { name: notice.name })}
            </span>
            {notice.warnings.map((warning) => (
              <span
                key={warning.key}
                data-disclosure="warning"
                className="text-warning"
              >
                {t(warning.key)}
              </span>
            ))}
          </span>
        </Alert>
      );
    case "recorded":
      return (
        <Alert tone="success" icon={<Icon name="tick" />}>
          {t("workspace.modelo.filing.recorded_here")}
        </Alert>
      );
    case "done":
      return (
        <Alert tone="success" icon={<Icon name="check" />}>
          {t("workspace.modelo.operation.done")}
        </Alert>
      );
    case "published":
      return (
        <Alert tone="success" icon={<Icon name="check" />}>
          <span className="flex flex-col items-start gap-1">
            <span>{t("google_review.publication.published")}</span>
            <Button
              size="xs"
              variant="link"
              className="p-0"
              data-google-review="open"
              onClick={() => openLink(notice.url)}
            >
              {t("google_review.open_document")}
              <Icon name="forward" size="xs" />
            </Button>
          </span>
        </Alert>
      );
    case "comparison":
      return <ReconciliationResult report={notice.report} />;
    case "refused":
      // The served refusal, through the window's one refusal notice; a
      // refusal that served no words says only that nothing was done. The
      // ways out it offers are the step the refusal served, such as opening
      // the profile detail an export needs, where the window answers that
      // step, and the declaration's own calculation while it can be run
      // here. A served way out this page cannot take is not shown.
      return notice.words !== null ? (
        <RefusalNotice
          refusal={servedRefusal(notice.words, notice.detail)}
          step={servedNextStep(notice.detail)}
          hidesClosed
          opens={(place) => onRecalculate !== null && opensCalculation(place)}
          onAction={() => onRecalculate?.()}
        />
      ) : (
        <Alert tone="warning" icon={<Icon name="alert" />}>
          {t("workspace.modelo.outcome.not_done")}
        </Alert>
      );
    case "not_sent":
      return (
        <Alert tone="warning" icon={<Icon name="alert" />}>
          {t(
            notice.malformed
              ? "workspace.modelo.outcome.request_not_accepted"
              : notice.choice
                ? CHOICE_WORDS[notice.choice]
                : "workspace.modelo.outcome.not_done",
          )}
        </Alert>
      );
    case "reveal_failed":
      return (
        <Alert tone="warning" icon={<Icon name="alert" />}>
          {t("workspace.modelo.filing.show_in_folder_failed", {
            code: notice.code,
          })}
        </Alert>
      );
  }
}

/**
 * What the last filing file leaves out, as its result disclosed it: the lead
 * sentence and each limitation in the words its verification served. It is a
 * disclosure, drawn apart from the warnings and in no warning colour, and kept
 * beside the file while this view shows it.
 */
function ExportLimitations({
  disclosure,
}: {
  disclosure: ModeloExportDisclosure | null;
}) {
  if (!disclosure || disclosure.limitations.length === 0) return null;
  return (
    <Alert
      tone="neutral"
      icon={<Icon name="info" />}
      data-disclosure="limitation"
    >
      <span className="font-medium">{disclosure.lead_words}</span>
      {disclosure.limitations.map((limitation, at) => (
        <span
          key={`${limitation.message_locale_key}-${limitation.casilla_id ?? ""}-${at}`}
          data-limitation={limitation.message_locale_key}
          className="text-sm"
        >
          {limitation.words}
        </span>
      ))}
    </Alert>
  );
}

/**
 * What a Google publication will make readable outside this computer, as the
 * operation's review states it, and the filer's answer: publish or cancel.
 * The destination is the profile's own managed Drive folder, named as the
 * review serves it; what leaves is said by the categories the review names.
 */
function GoogleReviewDialog({
  document,
  onDecide,
}: {
  document: GoogleReviewDocument | null;
  onDecide: (decision: LedgerDecision) => void;
}) {
  const t = useStrings();
  const review = document?.review ?? null;
  return (
    <Dialog
      open={document !== null}
      onOpenChange={(open) => {
        if (!open) onDecide("reject");
      }}
    >
      <DialogContent
        windowName="google-review"
        closeLabel={t("google_review.cancel")}
      >
        <DialogHeader>
          <DialogTitle>{t("google_review.offer.title")}</DialogTitle>
          <DialogDescription>
            {t("google_review.notice.external_copy")}
          </DialogDescription>
        </DialogHeader>
        {review && (
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-muted-foreground">
              {t("google_review.label.destination")}
            </dt>
            <dd>
              {t("google_review.destination.managed_google_folder")}
              <span className="block font-medium" data-google-review="folder">
                {review.root_folder_name}
              </span>
            </dd>
            <dt className="text-muted-foreground">
              {t("google_review.label.payload_categories")}
            </dt>
            <dd>
              <ul data-google-review="categories">
                {review.payload_categories.map((category) => (
                  <li key={category}>
                    {t(`google_review.category.${category}`)}
                  </li>
                ))}
              </ul>
            </dd>
          </dl>
        )}
        <p className="text-sm text-muted-foreground">
          {t("google_review.notice.evidence_index")}
        </p>
        <DialogFooter>
          <Button variant="ghost" onClick={() => onDecide("reject")}>
            {t("google_review.cancel")}
          </Button>
          <Button onClick={() => onDecide("apply")}>
            {t("google_review.publish")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Whether a served way out is this declaration's own calculation. */
function opensCalculation(place: WindowPlace): boolean {
  return (
    place.page === "declarations" &&
    place.definition === "modelo.work.calculate"
  );
}
