import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ComponentProps,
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
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import { ledgerFailure, type LedgerOutcome } from "../../../shell/ledger";
import type { PublicPeriod } from "../../../shell/ledgerInvoiceContract";
import {
  createWorkRequest,
  MODELO_ACTOR,
  modeloEditBody,
  type ModeloPort,
} from "../../../shell/modelo";
import type {
  OutputLanguage,
  ProjectUnresolvedBindingProjection,
  ProjectUnresolvedCasillaProjection,
} from "../../../shell/modeloContract/modelo";
import type { ModeloAmendmentCorrectionContextV1 } from "../../../shell/modeloContract/modeloWorkAmendmentContext";
import type {
  ModeloFormIssueLine,
  ModeloWorkbenchFormProjectionV1,
  OperationNextStepV1,
} from "../../../shell/modeloContract/modeloWorkForm";
import { usePanePreference } from "../../../shell/panePreference";
import type { WindowPlace } from "../../../shell/refusal";
import { useStrings } from "../../../shell/strings";
import {
  keptRead,
  ownerOf,
  useKeptReadHold,
  type KeptWorkspaceRead,
} from "./keptRead";
import type { LeaveGuard } from "../../ledger/editing/LedgerEditing";
import { Details, type OpenableSurface } from "../details/Details";
import { TodoRail } from "../details/TodoRail";
import { FilingView } from "../dialogs/FilingView";
import { runOperation, type OperationRun } from "../dialogs/operationRun";
import { useRereadFiling } from "./useRereadFiling";
import { runNotice } from "./runNotice";
import {
  opensFromReview,
  opensIvaWallet,
  NoticeDoors,
  useStandingNotice,
} from "./RefusalStanding";
import {
  createModeloWriteHolds,
  declarationWriteKey,
  walletWriteKey,
  type ModeloWriteHold,
  type ModeloWriteHolds,
} from "../../../shell/modeloWriteHolds";
import {
  ModeloWriteScope,
  ScopedWriteHoldNotice,
  useModeloOperation,
} from "../WriteScope";
import { useModeloReading } from "../WriteHoldNotice";
import { ReviewDialog } from "../dialogs/ReviewDialog";
import { FormView } from "../form/FormView";
import { useFormSession, type FormSession } from "../form/session";
import type { BorradorPort } from "../../../shell/borrador";
import { CheckView } from "./CheckView";
import { NoteRecoveries } from "./NoteRecoveries";
import type { CounterpartyAsk } from "../../../shell/counterpartyAsk";
import { ComparisonView, offersComparison } from "./ComparisonView";
import { CalculationEvidenceDialog } from "./CalculationEvidenceDialog";
import {
  calculateWithEvidence,
  calculationEvidenceMemory,
  calculationStart,
  type CalculationEvidenceAnswer,
} from "./calculationEvidence";
import type { CorrectionAnswer, CorrectionResult } from "./CorrectionDialog";
import { CreditsPanel } from "./CreditsPanel";
import { DisagreementAnswers } from "./DisagreementAnswers";
import {
  DisagreementDialog,
  type DisagreementAnswer,
  type DisagreementResult,
} from "./DisagreementDialog";
import {
  activeAnswer,
  refusalWords,
  useDisagreements,
} from "./disagreementRead";
import { useEstimate } from "./estimateRead";
import { hasIvaWallet, useOpeningBalanceAsk } from "./ivaWalletRead";
import { HistoryView, type HistoryNotice } from "./HistoryView";
import { RelatedFilingsDialog } from "../declarations/RelatedFilingsDialog";
import {
  ProfileCompanions,
  type ProfileCompanionKit,
} from "./ProfileCompanions";
import { useHistoryRead } from "./historyRead";
import { useEditKeeping } from "./keptStagedEdits";
import { SourcesView } from "./SourcesView";
import { BoxName } from "./BoxName";
import { languageName, UnresolvedFindings } from "./UnresolvedFindings";
import { ACTION_VIEW, ModeloWorkspace, type WorkspaceView } from "./Workspace";
import { WORKSPACE_PANE_IDS } from "./WorkspacePanes";
import type { ModeloFormNextAction } from "../../../shell/modeloContract/modeloWork";

type OpenMovement = (id: string, period?: PublicPeriod | null) => void;
type OpenInvoice = (id: string, period?: PublicPeriod | null) => void;

type Read =
  | { phase: "reading" }
  | { phase: "failed"; code: string }
  | { phase: "ready"; envelope: ModeloWorkbenchFormProjectionV1 };

type CalculationUnresolved = {
  revision: string;
  bindings: ProjectUnresolvedBindingProjection[];
  casillas: ProjectUnresolvedCasillaProjection[];
  language: OutputLanguage;
};

function Ready({
  envelope,
  port,
  language,
  locale,
  reread,
  rereadFiling,
  onBack,
  onOpenSurface,
  canOpenSurface,
  openLink,
  onOpenWork,
  onOpenMovement,
  onOpenInvoice,
  onOpenCounterparty,
  initialView,
  shownView,
  onViewShown,
  onLeaveGuard,
  profileCompanions,
  borrador,
  historyMemory,
  profileMemory,
}: {
  envelope: ModeloWorkbenchFormProjectionV1;
  port: ModeloPort;
  /** Where the History view's answers are held while the page is away. */
  historyMemory: KeptWorkspaceRead;
  /** Where the profile's answers are held while the declaration is open. */
  profileMemory: NonNullable<
    ComponentProps<typeof ProfileCompanions>["memory"]
  >;
  language: OutputLanguage;
  locale: string;
  /** Reads the declaration again; false when the read failed and the one
   * shown stays. */
  reread(): Promise<boolean>;
  /** Reads what the Export and record view and the header rest on; false
   * when it failed. */
  rereadFiling(): Promise<boolean>;
  onBack(): void;
  onOpenSurface(surface: OpenableSurface): void;
  canOpenSurface: (surface: OpenableSurface) => boolean;
  openLink(url: string): void;
  onOpenWork?: (workUnitId: string) => void;
  /** Opens one ledger movement in the Libro, where the shell has one. */
  onOpenMovement?: OpenMovement;
  onOpenInvoice?: OpenInvoice;
  onOpenCounterparty?: (ask: CounterpartyAsk) => void;
  initialView: WorkspaceView;
  shownView?: WorkspaceView | null;
  onViewShown?: (view: WorkspaceView) => void;
  onLeaveGuard?: (guard: LeaveGuard | null) => void;
  profileCompanions?: ProfileCompanionKit;
  borrador?: BorradorPort;
}) {
  const t = useStrings();
  const operation = useModeloOperation();
  const held = operation.hold !== undefined;
  // A write the window has not read the result of holds the form: its boxes
  // are shown and take no edit until the read lands, the last read of a
  // declaration put away included.
  const session: FormSession = useFormSession({
    envelope,
    port,
    language,
    locked: held,
    keeping: useEditKeeping(historyMemory, envelope.work_unit_id),
  });
  const [ownView, setOwnView] = useState<WorkspaceView>(initialView);
  // Where the window holds the view, as its back and forward do, the view
  // shown is the window's; otherwise the workspace's own.
  const view = shownView ?? (onViewShown ? initialView : ownView);
  const setView = (next: WorkspaceView) => {
    if (next === view) return;
    setOwnView(next);
    onViewShown?.(next);
  };
  const panes = {
    side: usePanePreference(WORKSPACE_PANE_IDS.side),
    details: usePanePreference(WORKSPACE_PANE_IDS.details),
  };
  const [reviewing, setReviewing] = useState(false);
  const [correcting, setCorrecting] = useState(false);
  const [relatedOpen, setRelatedOpen] = useState(false);
  const correctionGeneration = useRef(0);
  useLayoutEffect(
    () => () => {
      ++correctionGeneration.current;
    },
    [correcting, envelope, port],
  );
  const [atRisk, setAtRisk] = useState<ModeloWorkbenchFormProjectionV1 | null>(
    null,
  );
  const [evidence, setEvidence] =
    useState<ModeloWorkbenchFormProjectionV1 | null>(null);
  const [calculating, setCalculating] = useState(false);
  const calculationPending = useRef(false);
  const latestEnvelope = useRef(envelope);
  useLayoutEffect(() => {
    latestEnvelope.current = envelope;
  }, [envelope]);
  const [prerequisiteHeld, setPrerequisiteHeld] = useState(false);
  const busy = operation.hold?.phase === "running";
  // The window's own read of its own settled write has not answered yet.
  const reading = useModeloReading(operation.holds, operation.target);
  const [said, setNotice] = useStandingNotice(envelope, latestEnvelope);
  // A check this window ran has finished: what it concluded is the read
  // model's, taken from the declaration read after it.
  const [checkFinished, setCheckFinished] = useState(false);
  const checked = envelope.verdict;
  const notice: HistoryNotice =
    said ??
    (checkFinished && checked.checked_words !== null
      ? {
          tone: checked.checked_resolves ? "warning" : "success",
          words: checked.checked_words,
        }
      : null);
  const clearNotice = () => {
    setNotice(null);
    setCheckFinished(false);
  };
  const [openingBalanceAsk, openOpeningBalance] = useOpeningBalanceAsk(() =>
    setView("credits"),
  );
  // What the last calculation could give no value for, as the application
  // said it. It belongs to the calculation it came with.
  const [unresolved, setUnresolved] = useState<CalculationUnresolved | null>(
    null,
  );
  const { unit, entries } = useHistoryRead({
    port,
    envelope,
    language,
    wanted: view === "history",
    memory: historyMemory,
  });
  const [correctionRead, setCorrectionRead] = useState<{
    filingRecord: string;
    language: OutputLanguage;
    port: ModeloPort;
    context: ModeloAmendmentCorrectionContextV1 | null;
  } | null>(null);
  const workUnit = envelope.work_unit_id;

  // Staged edits live only in this window: leaving asks before dropping them,
  // and asks nothing while none are staged or a profile step keeps them.
  const [leaving, setLeaving] = useState<{
    proceed: () => void;
    stay?: () => void;
  } | null>(null);
  const staged = session.stagedCount;
  const guard = useRef<LeaveGuard>(() => false);
  guard.current = (proceed, stay) => {
    if (!staged || session.keeping?.leaving()) return false;
    setLeaving({ proceed, stay });
    return true;
  };
  useEffect(() => {
    if (!onLeaveGuard) return;
    onLeaveGuard((proceed, stay) => guard.current(proceed, stay));
    return () => onLeaveGuard(null);
  }, [onLeaveGuard]);
  // A browser asks on its own before a page with staged edits unloads.
  useEffect(() => {
    if (!staged) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [staged]);

  // Unmounted, the workspace stops following what it sent.
  const alive = useRef(true);
  const generation = useRef(0);
  useLayoutEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      generation.current += 1;
    };
  }, [operation.holds, port, workUnit]);
  /** Sends one write once; whatever it came to, the form is read again
   * unless nothing was sent. */
  const run = async <Result,>(
    send: () => Promise<LedgerOutcome<Result>>,
  ): Promise<OperationRun<Result> | null> => {
    if (held || busy) return null;
    const mine = generation.current;
    const current = () => alive.current && mine === generation.current;
    clearNotice();
    const outcome = await operation.run(send, current);
    if (!outcome || !current()) return null;
    setNotice(runNotice(t, outcome));
    if (
      outcome.kind !== "unknown" &&
      outcome.kind !== "not_sent" &&
      !(await reread()) &&
      current()
    )
      setNotice(
        (said) =>
          said ?? {
            tone: "warning",
            words: t("workspace.modelo.outcome.failed"),
          },
      );
    return current() ? outcome : null;
  };
  const estimate = useEstimate({
    port,
    year: envelope.form.form.filing_year,
    projectable: envelope.form.form.projectable,
    run,
    open: onOpenWork,
  });
  const settledThenReread = async <Result,>(
    send: () => Promise<LedgerOutcome<Result>>,
  ) => (await run(send))?.kind === "settled";
  // A declaration this one sums that is not filed yet: the one the
  // application names is created here, or opened in the shell, where its own
  // form says what is left; nothing else is sent from this declaration.
  const takeSourceStep = (step: OperationNextStepV1) => {
    if (step.kind === "open_work") onOpenWork?.(step.work_unit_id);
    else if (step.kind === "create_work")
      void run(() =>
        port.submit("modelo.work.create", createWorkRequest(step)),
      );
  };

  // What a correction of the recorded filing offers, read once it is
  // recorded, so the offer says beforehand what a correction waits on.
  const filingRecord = unit?.current_filing_record_id ?? null;
  const currentCorrection =
    correctionRead?.filingRecord === filingRecord &&
    correctionRead?.language === language &&
    correctionRead?.port === port
      ? correctionRead
      : null;
  const correction = currentCorrection?.context ?? null;
  useEffect(() => {
    if (envelope.form.form.edit_closure === null || !filingRecord) return;
    let current = true;
    port
      .submit("modelo.work.amendment_context", {
        filing_record_id: filingRecord,
        output_language: language,
      })
      .then(
        (outcome) => {
          if (current)
            setCorrectionRead({
              filingRecord,
              language,
              port,
              context:
                outcome.kind === "settled" ? outcome.result.correction : null,
            });
        },
        () => {
          if (current)
            setCorrectionRead({ filingRecord, language, port, context: null });
        },
      );
    return () => {
      current = false;
    };
  }, [envelope.form.form.edit_closure, filingRecord, port, language]);

  /** Has the application read each corrected figure as typed, then sends
   * the correction with the figures it read. */
  const baseline = envelope.admitted_baseline;
  const correct = async (
    answer: CorrectionAnswer,
  ): Promise<CorrectionResult> => {
    // No correction may bypass the declaration's shared write hold.
    if (held) return { kind: "unknown" };
    const mine = correctionGeneration.current;
    const version = operation.holds.admissionVersion(operation.target);
    if (!baseline || !correction)
      return { kind: "not_sent", code: "not_admitted" };
    let parsed;
    try {
      const outcome = await port.edit(
        "modelo.edit.preflight",
        modeloEditBody({
          input_version: 2,
          output_language: language,
          submission: {
            baseline,
            mutation_family: baseline.mutation_family,
            lexemes: answer.entries.map(({ row, lexeme }) => ({
              address: row.edit_address,
              entry_locale: language,
              lexeme,
            })),
          },
        }),
      );
      if (outcome.kind !== "settled")
        return { kind: "not_sent", code: outcome.kind };
      const read = outcome.result;
      if (read.outcome.outcome === "refused")
        return read.refusal_words
          ? { kind: "said", words: read.refusal_words }
          : { kind: "refused", code: read.outcome.refusal.kind };
      parsed = read.parsed;
    } catch (error) {
      return { kind: "not_sent", code: ledgerFailure(error).code };
    }
    if (
      !alive.current ||
      mine !== correctionGeneration.current ||
      operation.holds.admissionVersion(operation.target) !== version
    )
      return { kind: "not_sent", code: "not_admitted" };
    const refused: Record<string, string> = {};
    const overrides: { casilla_id: string; value: string }[] = [];
    for (const entry of parsed) {
      if (entry.address.kind !== "correction") continue;
      if (entry.refusal || entry.value === null)
        refused[entry.address.casilla_id] =
          entry.refusal_words ?? t("workspace.modelo.editor.unreadable");
      else
        overrides.push({
          casilla_id: entry.address.casilla_id,
          value: String(entry.value),
        });
    }
    if (Object.keys(refused).length)
      return { kind: "entries", entries: refused };
    const outcome = await run(() =>
      port.submit(
        "modelo.work.amend",
        {
          baseline: {
            from_filing_record_id: correction.filed.filing_record_id,
          },
          amendment_kind: answer.kind,
          overrides,
          reason: answer.reason,
          m303_rectificativa_motive: answer.motive,
          actor: MODELO_ACTOR,
        },
        workUnit,
      ),
    );
    if (outcome === null) return { kind: "unknown" };
    switch (outcome.kind) {
      // Committed: the declaration is read again, read answer or not.
      case "settled":
      case "saved_unread":
        return { kind: "done" };
      case "refused":
        return outcome.words
          ? { kind: "said", words: outcome.words }
          : { kind: "refused", code: outcome.reason ?? "refused" };
      case "not_sent":
        return { kind: "not_sent", code: outcome.code };
      case "unknown":
        return { kind: "unknown" };
    }
  };

  // A disagreement's line offers its answer; the dialog sends it once and
  // the declaration is read again, whatever it came to.
  const [answering, setAnswering] = useState<ModeloFormIssueLine | null>(null);
  const disagreements = useDisagreements({
    port,
    envelope,
    language,
    wanted: view === "check" || answering !== null,
  });
  const answerDisagreement = async (
    answer: DisagreementAnswer,
  ): Promise<DisagreementResult> => {
    // No answer may bypass the declaration's shared write hold.
    if (held) return { kind: "unknown" };
    const revision = envelope.calculation_revision_id;
    if (revision === null) return { kind: "not_sent" };
    const outcome = await run(() =>
      answer.kind === "accept"
        ? port.submit(
            "modelo.work.accept_disagreement",
            {
              calculation_revision_id: revision,
              finding_id: answer.finding_id,
              reason: answer.reason,
              output_language: language,
            },
            workUnit,
          )
        : port.submit(
            "modelo.work.revoke_disagreement",
            {
              calculation_revision_id: revision,
              finding_id: answer.finding_id,
              expected_revision_id: answer.expected_revision,
              output_language: language,
            },
            workUnit,
          ),
    );
    if (outcome === null) return { kind: "unknown" };
    switch (outcome.kind) {
      case "settled": {
        if (outcome.result.outcome !== "refused") return { kind: "done" };
        const words = refusalWords(outcome.result);
        return words ? { kind: "said", words } : { kind: "refused" };
      }
      // Committed: the declaration is read again, read answer or not.
      case "saved_unread":
        return { kind: "done" };
      case "refused": {
        const words = refusalWords(outcome.detail) ?? outcome.words;
        if (words) setNotice({ tone: "warning", words });
        return words ? { kind: "said", words } : { kind: "refused" };
      }
      case "not_sent":
        return { kind: "not_sent" };
      case "unknown":
        return { kind: "unknown" };
    }
  };
  const onAnswer = held ? null : setAnswering;

  const sameCalculation = (shown: ModeloWorkbenchFormProjectionV1) => {
    const latest = latestEnvelope.current;
    return (
      shown.profile_id === latest.profile_id &&
      shown.work_unit_id === latest.work_unit_id &&
      shown.calculation_revision_id === latest.calculation_revision_id &&
      shown.registry_revision_id === latest.registry_revision_id &&
      shown.form.form.operator_entries_known ===
        latest.form.form.operator_entries_known &&
      shown.asks_m303_evidence === latest.asks_m303_evidence &&
      shown.asks_modelo_390 === latest.asks_modelo_390
    );
  };
  const calculate = async (
    shown: ModeloWorkbenchFormProjectionV1,
    answer: CalculationEvidenceAnswer | null = null,
  ) => {
    if (
      calculationPending.current ||
      operation.holds.blocking(operation.target)
    )
      return;
    if (!sameCalculation(shown)) {
      setEvidence(null);
      setNotice({
        tone: "warning",
        words: t("workspace.modelo.calculate.evidence.stale"),
      });
      return;
    }
    calculationPending.current = true;
    setCalculating(true);
    const mine = generation.current;
    let writeVersion = operation.holds.admissionVersion(operation.target);
    const current = () =>
      alive.current &&
      mine === generation.current &&
      sameCalculation(shown) &&
      operation.holds.admissionVersion(operation.target) === writeVersion;
    clearNotice();
    setUnresolved(null);
    try {
      const outcome = await calculateWithEvidence({
        envelope: shown,
        answer,
        memory: calculationEvidenceMemory(
          operation.holds,
          shown.profile_id,
          shown.work_unit_id,
        ),
        port,
        write: (send, isCurrent) =>
          operation.run(() => {
            writeVersion = operation.holds.admissionVersion(operation.target);
            return send();
          }, isCurrent),
        reread,
        current,
      });
      if (!current() || !outcome) return;
      if (outcome.kind === "evidence_unavailable") {
        setNotice({
          tone: "warning",
          words: t("workspace.modelo.calculate.evidence.unavailable"),
        });
        setEvidence(null);
        return;
      }
      setNotice(runNotice(t, outcome));
      if (outcome.kind === "settled")
        setUnresolved({
          revision: outcome.result.calculation_revision_id,
          bindings: outcome.result.unresolved_bindings,
          casillas: outcome.result.unresolved_casillas,
          language: outcome.result.words_language,
        });
      if (
        outcome.kind !== "unknown" &&
        outcome.kind !== "saved_unread" &&
        outcome.kind !== "not_sent"
      )
        await reread();
      if (alive.current && mine === generation.current) setEvidence(null);
    } finally {
      calculationPending.current = false;
      if (alive.current && mine === generation.current) setCalculating(false);
    }
  };
  const beginCalculation = (shown: ModeloWorkbenchFormProjectionV1) => {
    if (operation.holds.blocking(operation.target)) return;
    // A new attempt: what the earlier one said no longer stands.
    operation.holds.newAttempt(operation.target);
    clearNotice();
    setUnresolved(null);
    if (!sameCalculation(shown)) {
      setNotice({
        tone: "warning",
        words: t("workspace.modelo.calculate.evidence.stale"),
      });
      return;
    }
    // While the served form says the Modelo 390 confirmation cannot be
    // given yet, the dialog asking it is not offered; its reason is shown.
    const start = calculationStart(shown);
    if (start.kind === "held")
      setNotice({ tone: "warning", words: start.words });
    else if (start.kind === "ask") setEvidence(shown);
    else void calculate(shown);
  };
  const onRun = (action: ModeloFormNextAction) => {
    if (action === "calculate" || action === "recalculate") {
      if (held || prerequisiteHeld || calculationPending.current) return;
      if (envelope.form.form.operator_entries_known) beginCalculation(envelope);
      else setAtRisk(envelope);
    } else if (action === "verify" && envelope.calculation_revision_id) {
      const revision = envelope.calculation_revision_id;
      void settledThenReread(() =>
        port.submit(
          "modelo.work.verify",
          { calculation_revision_id: revision, actor: MODELO_ACTOR },
          workUnit,
        ),
      ).then((settled) => {
        if (settled && alive.current) setCheckFinished(true);
      });
    }
  };

  /** Takes an action the read model names, as its next action does: in the
   * view that holds it, at the box it starts on, or by running it. */
  const takeAction = (action: ModeloFormNextAction) => {
    const target = ACTION_VIEW[action];
    if (!target) onRun(action);
    else {
      setView(target);
      if (target === "form") session.selectFirstAttention();
    }
  };

  const rename = async (name: string) => {
    if (!unit) return false;
    // The write retires the record read before it; the form read after it
    // has the History view ask once more.
    return settledThenReread(() =>
      port.submit("modelo.work.rename", {
        work_unit_id: workUnit,
        new_name: name,
        observed_name: unit.name,
        observed_updated_at: unit.updated_at,
        actor: MODELO_ACTOR,
      }),
    );
  };
  const discard = async (reason: string) => {
    if (!unit) return false;
    const outcome = await run(() =>
      port.submit("modelo.work.discard", {
        baseline: {
          work_unit_id: workUnit,
          name: unit.name,
          observed_updated_at: unit.updated_at,
        },
        reason: reason || null,
        actor: MODELO_ACTOR,
      }),
    );
    if (outcome?.kind !== "settled") return false;
    onBack();
    return true;
  };

  // The door is offered where the declaration shown keeps the IVA balance of
  // the modelo the step names. The period it opens at is the one the backend
  // served, the period whose closing balance the carry reads, which can be an
  // earlier one than the declaration's; the window works out none of its own.
  const openingBalanceDoor =
    notice?.openingBalance &&
    hasIvaWallet(envelope) &&
    notice.openingBalance.modelo === envelope.form.form.modelo
      ? notice.openingBalance
      : null;
  const door = notice?.movement;
  // The balance door opens only the declaration on screen; a step naming
  // another work unit offers nothing here.
  const ivaWalletDoor =
    notice?.ivaWallet &&
    hasIvaWallet(envelope) &&
    notice.ivaWallet.workUnitId === envelope.work_unit_id
      ? notice.ivaWallet
      : null;
  const left =
    unresolved &&
    unresolved.revision === envelope.calculation_revision_id &&
    (unresolved.bindings.length > 0 || unresolved.casillas.length > 0)
      ? unresolved
      : null;
  const notified = (notice || left) && (
    <>
      {notice && (
        <div className="px-6 pt-3">
          <Alert
            tone={notice.tone}
            icon={<Icon name={notice.tone === "success" ? "check" : "alert"} />}
          >
            <span>{notice.words}</span>
            {door && onOpenMovement && (
              <Button
                variant="link"
                className="min-h-control-xs"
                data-refusal-step="open_movement"
                onClick={() => onOpenMovement(door.transactionId, door.period)}
              >
                {door.words}
              </Button>
            )}
            {openingBalanceDoor && (
              <Button
                variant="link"
                className="min-h-control-xs"
                data-refusal-step="open_iva_wallet_opening_balance"
                onClick={() =>
                  openOpeningBalance(
                    openingBalanceDoor.filingYear,
                    openingBalanceDoor.periodCode,
                  )
                }
              >
                {openingBalanceDoor.words}
              </Button>
            )}
            {ivaWalletDoor && (
              <Button
                variant="link"
                className="min-h-control-xs"
                data-refusal-step="open_iva_wallet"
                onClick={() => setView("credits")}
              >
                {ivaWalletDoor.words}
              </Button>
            )}
            <NoticeDoors notice={notice} onOpenForm={() => setView("form")} />
          </Alert>
        </div>
      )}
      {left && (
        <div
          data-calculation-unresolved=""
          className="flex flex-col gap-3 px-6 pt-3"
        >
          <UnresolvedFindings
            bindings={left.bindings}
            casillas={left.casillas}
            bindingsTitle={t("workspace.modelo.calculate.unresolved.inputs")}
            casillasTitle={t(
              "desktop.modelo.credits.estimate.unresolved_boxes",
            )}
            boxName={(row) => (
              <BoxName
                box={row.box}
                field={
                  row.casilla_id
                    ? session.fieldAt({
                        kind: "casilla",
                        casilla_id: row.casilla_id,
                      })
                    : null
                }
              />
            )}
          />
          {left.language !== locale && (
            <p className="text-xs text-faint">
              {t("desktop.modelo.credits.estimate.words_language", {
                language: languageName(locale, left.language),
              })}
            </p>
          )}
        </div>
      )}
    </>
  );

  return (
    <ModeloWorkspace
      envelope={envelope}
      locale={locale}
      view={view}
      onViewChange={setView}
      stagedCount={session.stagedCount}
      panes={panes}
      busy={busy}
      reading={reading}
      writeHeld={held}
      prerequisiteHeld={prerequisiteHeld || evidence !== null}
      notice={
        (operation.hold &&
          (operation.hold.phase !== "running" ||
            operation.hold.key !== operation.target)) ||
        operation.reviewedFailure ? (
          <>
            <div className="px-6 pt-3">
              <ScopedWriteHoldNotice />
            </div>
            {view === "history" ? null : notified}
          </>
        ) : view === "history" ? null : (
          notified
        )
      }
      onRun={onRun}
      onReview={() => setReviewing(true)}
      onDiscardStaged={session.discardAll}
      onJumpToFirstAttention={session.selectFirstAttention}
      onCorrect={() => {
        setView("history");
        setCorrecting(true);
      }}
      onBack={onBack}
      slots={{
        form: (
          <FormView
            envelope={envelope}
            session={session}
            onOpenSurface={(surface) => {
              if (surface !== "none") onOpenSurface(surface);
            }}
            canOpenSurface={canOpenSurface}
            opensRefusalPlace={opensFromForm}
            onRefusalAction={() => {
              // The declarations list, where an earlier return the
              // application holds is opened; staged edits are asked about
              // before they are left.
              if (!guard.current(onBack)) onBack();
            }}
          />
        ),
        rail: (
          <TodoRail
            envelope={envelope}
            session={session}
            onPicked={() => setView("form")}
            onOpenCheck={() => setView("check")}
            onOpenMovement={onOpenMovement}
            onOpenInvoice={onOpenInvoice}
            onOpenProfile={
              canOpenSurface("profile")
                ? () => onOpenSurface("profile")
                : undefined
            }
            onSourceStep={takeSourceStep}
            onWalletPlace={(place) =>
              place.kind === "opening_balance"
                ? openOpeningBalance(place.year, place.code)
                : setView("credits")
            }
          />
        ),
        details: (
          <Details
            envelope={envelope}
            port={port}
            language={language}
            session={session}
            openLink={openLink}
            onOpenSurface={onOpenSurface}
            canOpenSurface={canOpenSurface}
            onClose={() => panes.details.setOpen(false)}
          />
        ),
        filing: (
          <FilingView
            envelope={envelope}
            port={port}
            language={language}
            session={session}
            openLink={openLink}
            onTakeAction={takeAction}
            onReread={reread}
            onRereadFiling={rereadFiling}
          />
        ),
        check: (
          <CheckView
            verdict={envelope.verdict}
            lines={envelope.issue_lines}
            stagedCount={session.stagedCount}
            onGo={(line) => {
              if (!line.address) return;
              setView("form");
              session.selectAddress(line.address);
            }}
            onOpenSurface={onOpenSurface}
            canOpenSurface={canOpenSurface}
            onRecalculate={
              envelope.form.form.edit_closure === null && !held
                ? () => onRun("recalculate")
                : null
            }
            onAnswer={onAnswer}
            onOpenInvoice={onOpenInvoice ?? null}
            onOpenMovement={onOpenMovement ?? null}
            onOpenWork={onOpenWork ?? null}
            onAmend={
              !held &&
              envelope.form.form.issues.some(
                (issue) => issue.door_action_id === AMEND_DOOR,
              )
                ? () => {
                    setView("history");
                    setCorrecting(true);
                  }
                : null
            }
            recoveries={
              <NoteRecoveries
                notes={envelope.form.form.calculation_notes}
                onOpenInvoice={onOpenInvoice ?? null}
                onOpenCounterparty={onOpenCounterparty ?? null}
              />
            }
            answers={<DisagreementAnswers read={disagreements} />}
          />
        ),
        creditsLabel: hasIvaWallet(envelope)
          ? t("desktop.modelo.view.iva_wallet")
          : undefined,
        credits:
          envelope.form.form.withholding_credits.length > 0 ||
          hasIvaWallet(envelope) ? (
            <CreditsPanel
              envelope={envelope}
              session={session}
              estimate={estimate}
              locale={locale}
              openingBalanceAsk={openingBalanceAsk}
              onGo={(address) => {
                setView("form");
                session.selectAddress(address);
              }}
              onOpenSurface={onOpenSurface}
              canOpenSurface={canOpenSurface}
              onAnswer={onAnswer}
            />
          ) : undefined,
        compare: offersComparison(envelope, borrador) ? (
          <ComparisonView
            envelope={envelope}
            port={port}
            borrador={borrador}
            session={session}
            language={language}
            locale={locale}
            onOpenLink={openLink}
            onGo={(address) => {
              setView("form");
              session.selectAddress(address);
            }}
            onOpenSurface={onOpenSurface}
            canOpenSurface={canOpenSurface}
          />
        ) : undefined,
        sources: (
          <SourcesView
            groups={envelope.form.form.source_groups}
            fieldAt={session.fieldAt}
            onGo={(address) => {
              setView("form");
              session.selectAddress(address);
            }}
            onOpenSurface={onOpenSurface}
            canOpenSurface={canOpenSurface}
            profileCompanions={
              profileCompanions &&
              envelope.form.form.asks_imputation_election && (
                <ProfileCompanions
                  kit={profileCompanions}
                  memory={profileMemory}
                  profile={envelope.profile_id}
                  taxYear={envelope.form.form.filing_year}
                  language={language}
                />
              )
            }
          />
        ),
        history: (
          <HistoryView
            entries={entries}
            unit={unit}
            recorded={envelope.form.form.edit_closure !== null}
            locale={locale}
            notice={notice}
            disabled={held}
            correcting={correcting}
            onCorrectingChange={setCorrecting}
            correction={correction}
            correctionState={
              correction
                ? null
                : {
                    kind: currentCorrection ? "unavailable" : "loading",
                    words: t(
                      currentCorrection
                        ? "workspace.modelo.correction.unavailable"
                        : "workspace.modelo.correction.loading",
                    ),
                  }
            }
            onRename={rename}
            onDiscard={discard}
            onCorrect={baseline && correction ? correct : null}
            onRelated={filingRecord ? () => setRelatedOpen(true) : undefined}
            onAddReceipt={() => setView("file")}
          />
        ),
        dialogs: (
          <>
            {relatedOpen && filingRecord && (
              <RelatedFilingsDialog
                key={filingRecord}
                port={port}
                filingId={filingRecord}
                language={language}
                locale={locale}
                title={
                  unit?.name ??
                  t("workspace.declarations.related_filings.title")
                }
                onClose={() => setRelatedOpen(false)}
              />
            )}
            <DisagreementDialog
              key={answering?.finding_id ?? "none"}
              line={answering}
              answer={activeAnswer(
                disagreements,
                answering?.finding_id ?? null,
              )}
              onOpenChange={(open) => {
                if (!open) setAnswering(null);
              }}
              onAnswer={answerDisagreement}
              disabled={busy}
            />
            <ReviewDialog
              open={reviewing}
              onOpenChange={setReviewing}
              envelope={envelope}
              session={session}
              port={port}
              language={language}
              onReread={reread}
              onPrerequisiteHeld={setPrerequisiteHeld}
              opensRefusalPlace={opensFromReview(hasIvaWallet(envelope))}
              onRefusalAction={(intent) => {
                setReviewing(false);
                // A correction opens on the history; the IVA balance on its
                // Saldo de IVA view; a statement on the form, which the
                // closed review leaves in view.
                if (intent.place.definition === "modelo.work.amend") {
                  setView("history");
                  setCorrecting(true);
                } else if (opensIvaWallet(intent.place)) setView("credits");
              }}
            />
            {leaving && (
              <Dialog
                open
                onOpenChange={(open) => {
                  if (open) return;
                  setLeaving(null);
                  leaving.stay?.();
                }}
              >
                <DialogContent
                  className="w-dialog-md"
                  closeLabel={t("desktop.ledger.leave.cancel")}
                >
                  <DialogHeader>
                    <DialogTitle>{t("desktop.ledger.leave.title")}</DialogTitle>
                    <DialogDescription>
                      {t("desktop.ledger.leave.description", { count: staged })}
                    </DialogDescription>
                  </DialogHeader>
                  <DialogFooter>
                    <Button
                      variant="ghost"
                      onClick={() => {
                        setLeaving(null);
                        leaving.stay?.();
                      }}
                    >
                      {t("desktop.ledger.leave.cancel")}
                    </Button>
                    <Button
                      variant="outline"
                      onClick={() => {
                        setLeaving(null);
                        session.discardAll();
                        leaving.proceed();
                      }}
                    >
                      {t("workspace.modelo.leave.discard")}
                    </Button>
                    <Button
                      autoFocus
                      onClick={() => {
                        setLeaving(null);
                        leaving.stay?.();
                        setView("form");
                        setReviewing(true);
                      }}
                    >
                      {t("workspace.modelo.next_button.apply")}
                    </Button>
                  </DialogFooter>
                </DialogContent>
              </Dialog>
            )}
            {evidence && (
              <CalculationEvidenceDialog
                asksModelo390={evidence.asks_modelo_390}
                busy={calculating}
                held={held}
                onCancel={() => setEvidence(null)}
                onConfirm={(answer) => void calculate(evidence, answer)}
              />
            )}
            <Dialog
              open={atRisk !== null}
              onOpenChange={(open) => {
                if (!open) setAtRisk(null);
              }}
            >
              <DialogContent closeLabel={t("workspace.modelo.key.close")}>
                <DialogHeader>
                  <DialogTitle>
                    {t("workspace.modelo.calculate.at_risk_title")}
                  </DialogTitle>
                  <DialogDescription>
                    {t("workspace.modelo.calculate.operator_entries_unknown")}
                  </DialogDescription>
                </DialogHeader>
                <DialogFooter>
                  <Button variant="ghost" onClick={() => setAtRisk(null)}>
                    {t("workspace.modelo.calculate.at_risk_cancel")}
                  </Button>
                  <Button
                    onClick={() => {
                      setAtRisk(null);
                      if (atRisk) beginCalculation(atRisk);
                    }}
                  >
                    {t("workspace.modelo.calculate.at_risk_proceed")}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
          </>
        ),
      }}
    />
  );
}

/** The served operator action a check finding names as its door when the
 * finding is resolved by amending the recorded filing. */
const AMEND_DOOR = "operator.modelo.work.amend";

/** The place a refused statement's served way out can open from the form:
 * the list of declarations, where an earlier return is opened. */
const opensFromForm = (place: WindowPlace) =>
  place.page === "declarations" && place.definition === "modelo.work.list";

/**
 * One declaration's workspace over the modelo port: reads its form in the
 * page's language, mounts the form view, the details, the dialogs and the
 * views into the workspace, and reads the form again after anything that
 * may have changed it. The form and staged edits live in memory only.
 *
 * Coming back to a declaration put away draws its last read at once, on the
 * view the window holds, and reads it again behind it: the person returns
 * to the form as they left it rather than to an empty pane while a large
 * read (a Modelo 100's) arrives.
 */
export function WorkspaceScreen({
  port,
  workUnitId,
  language,
  locale,
  onBack,
  onOpenSurface,
  canOpenSurface = () => false,
  openLink,
  onOpenWork,
  onOpenMovement,
  onOpenInvoice,
  onOpenCounterparty,
  initialView = "form",
  view,
  onViewChange,
  onLeaveGuard,
  onWritten,
  holds: suppliedHolds,
  profileCompanions,
  borrador,
  kept,
}: {
  port: ModeloPort;
  workUnitId: string;
  language: OutputLanguage;
  locale: string;
  /** Where the last read is kept while the workspace is put away. */
  kept?: KeptWorkspaceRead;
  onBack(): void;
  /** Opens the area a source is kept and corrected in. */
  onOpenSurface(surface: OpenableSurface): void;
  /** Whether the window can open an area; none is offered otherwise. */
  canOpenSurface?: (surface: OpenableSurface) => boolean;
  /** Opens a legal reference's page outside the window. */
  openLink(url: string): void;
  /** Opens another declaration, where the shell can; the estimate offers the
   * step that opens one only with it. */
  onOpenWork?: (workUnitId: string) => void;
  /** Opens one ledger movement in the Libro, where the shell has one; a
   * refusal that names a movement offers it only with this. */
  onOpenMovement?: OpenMovement;
  /** The invoice a check line asks a document for; only a window with a Libro can open it. */
  onOpenInvoice?: OpenInvoice;
  /** The counterparty a calculation note asks a statement for; only a
   * window with a Libro can open it. */
  onOpenCounterparty?: (ask: CounterpartyAsk) => void;
  /** The view the declaration opens on. */
  initialView?: WorkspaceView;
  /** The view the window holds shown, where it holds one; null is the one
   * it opens on. */
  view?: WorkspaceView | null;
  /** Told when the viewer moves to another view; with it, the window holds
   * the view. */
  onViewChange?: (view: WorkspaceView) => void;
  /** Hands the shell the guard that asks before staged edits are dropped. */
  onLeaveGuard?: (guard: LeaveGuard | null) => void;
  /** Told whenever the workspace sends a write, whatever its outcome. */
  onWritten?: () => void;
  holds?: ModeloWriteHolds;
  /** The profile's reads and write door, for the elements a profile source
   * group holds; none are drawn without it. */
  profileCompanions?: ProfileCompanionKit;
  /** The profile's AEAT drafts, for the comparison with the calculation;
   * that comparison is not offered without it. */
  borrador?: BorradorPort;
}) {
  const t = useStrings();
  const [localHolds] = useState(createModeloWriteHolds);
  const holds = suppliedHolds ?? localHolds;
  // The History view's answers outlive the page where the caller keeps the
  // form read; the profile's are asked again on each return, since the
  // profile can be changed on its own page meanwhile.
  const [ownMemory] = useState<KeptWorkspaceRead>(() => ({}));
  const historyMemory: KeptWorkspaceRead = kept ?? ownMemory;
  const [profileMemory] = useState<
    NonNullable<ComponentProps<typeof ProfileCompanions>["memory"]>
  >(() => ({}));
  const written = useCallback(() => {
    historyMemory.written = (historyMemory.written ?? 0) + 1;
    onWritten?.();
  }, [historyMemory, onWritten]);
  const target = declarationWriteKey(workUnitId);
  const [read, setRead] = useState<Read>(() =>
    keptRead(kept, workUnitId, language),
  );
  const owner = useMemo(
    () =>
      read.phase === "ready" ? ownerOf(workUnitId, read.envelope) : undefined,
    [read, workUnitId],
  );
  const latest = useRef(0);
  // The declaration shown now, for the read that takes only a part of it.
  const shownEnvelope = useRef<ModeloWorkbenchFormProjectionV1 | null>(null);
  useLayoutEffect(
    () => () => {
      latest.current += 1;
    },
    [port, workUnitId, language, holds],
  );
  // A read that fails while a declaration is shown keeps it, with what the
  // filer staged on it, and says so to the caller; with nothing shown yet,
  // the failure is the page.
  const shown = useRef(false);
  // The newest read begun. A read that a newer one overtakes does not report
  // a failure of its own: the newer read answers for it, and releases the
  // hold it captured. A read retired with no newer one (the declaration or
  // language changed away) has nothing to answer with.
  const newest = useRef<{ ticket: number; result: Promise<boolean> } | null>(
    null,
  );
  const reread = useCallback(() => {
    const ticket = ++latest.current;
    const before = holds.get(target);
    // While this read runs, the hold it will release asks nobody to read.
    const marked = before ? holds.readBegan(before) : false;
    const overtaken = () =>
      newest.current !== null && newest.current.ticket > ticket
        ? newest.current.result
        : false;
    const result = (async () => {
      try {
        const envelope = await port.form(workUnitId, language);
        if (ticket !== latest.current) return overtaken();
        shown.current = true;
        shownEnvelope.current = envelope;
        if (kept) kept.form = { workUnitId, language, envelope };
        setRead({ phase: "ready", envelope });
        if (before) holds.readCompleted(before);
        return true;
      } catch (error) {
        if (ticket !== latest.current) return overtaken();
        if (!shown.current)
          setRead({ phase: "failed", code: ledgerFailure(error).code });
        return false;
      } finally {
        if (marked && before) holds.readEnded(before);
      }
    })();
    newest.current = { ticket, result };
    return result;
  }, [port, workUnitId, language, holds, target, kept]);
  const show = useCallback(
    (envelope: ModeloWorkbenchFormProjectionV1) =>
      setRead({ phase: "ready", envelope }),
    [],
  );
  const rereadFiling = useRereadFiling({
    port,
    workUnitId,
    language,
    holds,
    target,
    kept,
    reads: { latest, newest, shownEnvelope },
    reread,
    show,
  });
  const reloadHold = useCallback(
    async (hold: ModeloWriteHold) => {
      if (hold.phase !== "refresh") return false;
      if (hold.key === target) return reread();
      const heldOwner = hold.owner;
      if (hold.key !== walletWriteKey || heldOwner?.workUnitId !== workUnitId)
        return false;
      const ticket = latest.current;
      const balance = await runOperation(
        port,
        () =>
          port.submit("modelo.iva-wallet.balance", {
            as_of_year: heldOwner.filingYear,
          }),
        () => ticket === latest.current,
      );
      if (balance.kind !== "settled" || ticket !== latest.current) return false;
      const fresh = await reread();
      if (fresh) holds.readCompleted(hold);
      return fresh;
    },
    [port, workUnitId, holds, target, reread],
  );
  useKeptReadHold(kept, workUnitId, language, holds, target);
  useEffect(() => {
    const first = keptRead(kept, workUnitId, language);
    shown.current = first.phase === "ready";
    shownEnvelope.current = first.phase === "ready" ? first.envelope : null;
    setRead(first);
    void reread();
  }, [reread, kept, workUnitId, language]);

  const content =
    read.phase === "reading" ? (
      <div className="flex h-full items-center justify-center">
        <Spinner />
      </div>
    ) : read.phase === "failed" ? (
      <div className="mx-auto flex max-w-xl flex-col gap-3 p-6">
        <Alert tone="warning" icon={<Icon name="alert" />}>
          {t("workspace.modelo.outcome.failed")}
        </Alert>
        <Button
          variant="outline"
          className="self-start"
          onClick={() => void reread()}
        >
          {t("workspace.modelo.read_again")}
        </Button>
      </div>
    ) : (
      <Ready
        key={read.envelope.work_unit_id}
        envelope={read.envelope}
        port={port}
        language={language}
        locale={locale}
        reread={reread}
        rereadFiling={rereadFiling}
        onBack={onBack}
        onOpenSurface={onOpenSurface}
        canOpenSurface={canOpenSurface}
        openLink={openLink}
        onOpenWork={onOpenWork}
        onOpenMovement={onOpenMovement}
        onOpenInvoice={onOpenInvoice}
        onOpenCounterparty={onOpenCounterparty}
        initialView={initialView}
        shownView={view}
        onViewShown={onViewChange}
        onLeaveGuard={onLeaveGuard}
        profileCompanions={profileCompanions}
        borrador={borrador}
        historyMemory={historyMemory}
        profileMemory={profileMemory}
      />
    );
  return (
    <ModeloWriteScope
      holds={holds}
      target={target}
      port={port}
      onWritten={written}
      reload={reread}
      reloadHold={reloadHold}
      owner={owner}
      onOpenOwner={
        onOpenWork ? (heldOwner) => onOpenWork(heldOwner.workUnitId) : undefined
      }
    >
      {read.phase !== "ready" && <ScopedWriteHoldNotice />}
      {content}
    </ModeloWriteScope>
  );
}
