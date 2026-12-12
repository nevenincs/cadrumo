import type { StageFieldName } from "../../../shell/ledgerMovementCheckContract";
// The review and apply of what is staged, as the page runs it: the period is
// read again and every staged movement compared with how the page read it,
// the plan is built from that read, the apply runs once, and whatever did
// not save stays staged. A write whose outcome was not observed pauses
// every write on the page until the person reads the ledger again; nothing
// is retried.

import { useCallback, useRef, useState } from "react";
import type { CatalogueInvoiceSnapshot } from "../../../shell/ledgerInvoiceContract";
import type { LedgerPort } from "../../../shell/ledger";
import {
  changedSinceRead,
  resolveUnknown,
  runPlan,
  stageAfterApply,
  UNKNOWN_RESOLUTIONS,
  type ApplyReport,
  type StepReport,
  type UnknownResolution,
} from "../../../shell/ledgerApply";
import type { LedgerPeriod } from "../../../shell/ledgerGrammar";
import type { LedgerPlan, PlanStep } from "../../../shell/ledgerPlan";
import {
  actionRows,
  stagedMovements,
  type StageEvent,
  type StagedContent,
  type StagedValue,
} from "../../../shell/ledgerStage";
import {
  readAnswer,
  readFailure,
  readWindow,
  rowsById,
  type LedgerReadFailure,
} from "../../../shell/ledgerWindow";
import { readLedgerKeyed } from "../useLedgerPages";
import { useStrings, type Translate } from "../../../shell/strings";
import type { SealedProgress, SealedRead } from "../useSealedMovements";
import type { Finding, WritePause } from "../WritePause";
import { askedConflicts, type AskedConflict } from "./editingModel";
import { actionText } from "./ReviewActions";
import type { LedgerTransactionReviewProjection } from "../../../shell/ledgerReadContract";

/** How far a read of the staged movements' locks has got. */
export type LockProgress = { done: number; total: number };

export type ReviewState =
  | { phase: "closed" }
  | {
      phase: "reading";
      /** Once the rows are read, the locks being read. */
      locks: LockProgress | null;
    }
  | { phase: "failed"; failure: LedgerReadFailure }
  | {
      phase: "ready";
      /** The stored rows as read now, which the plan is built from. */
      rows: Map<string, LedgerTransactionReviewProjection>;
      /** Movements changed elsewhere in a field the person changed, or
       * gone, still to be looked at. */
      conflicts: AskedConflict[];
      /** The invoices staged links name, read for the review; null where
       * the catalogue could not be read. */
      invoices: CatalogueInvoiceSnapshot[] | null;
      /** The staged movements a finalized declaration cites, as read. */
      sealed: ReadonlySet<string>;
      /** The staged movements whose sealed state could not be read: held
       * back until a read answers for them. */
      unread: ReadonlySet<string>;
      /** While those are read again, how far it has got. */
      locks: LockProgress | null;
    }
  | {
      phase: "applying";
      plan: LedgerPlan;
      reports: StepReport[];
      rows: Map<string, LedgerTransactionReviewProjection>;
    }
  | {
      phase: "done";
      plan: LedgerPlan;
      report: ApplyReport;
      /** The rows read after the apply, for what was unchanged. */
      fresh: Map<string, LedgerTransactionReviewProjection> | null;
      rows: Map<string, LedgerTransactionReviewProjection>;
      /** When the readiness checks ran again. */
      checkedAt: number;
    };

/** The name of a movement or new movement, as the page shows it. */
function movementName(
  id: string,
  rows: ReadonlyMap<string, LedgerTransactionReviewProjection>,
  content: StagedContent,
): string {
  return (
    rows.get(id)?.transaction.description ||
    content.drafts.find((draft) => draft.key === id)?.fields.description ||
    id.slice(0, 12)
  );
}

/** What a step whose outcome is unknown wrote, in words: its movement
 * where it names one. */
function stepName(
  t: Translate,
  step: PlanStep,
  rows: ReadonlyMap<string, LedgerTransactionReviewProjection>,
  content: StagedContent,
): string {
  const ids =
    step.kind === "bulk" || step.kind === "batch"
      ? step.rows.map((row) => row.transactionId)
      : step.kind === "classify" || step.kind === "update"
        ? [step.transactionId]
        : step.kind === "add"
          ? [step.draftKey]
          : actionRows(step.action);
  return ids.length === 1
    ? movementName(ids[0]!, rows, content)
    : t("desktop.ledger.paused.what_movements", { count: ids.length });
}

/** Reads the invoices the staged links and unlinks name, each by its id;
 * null where they could not be read. */
async function readInvoices(
  port: LedgerPort,
  staged: StagedContent,
): Promise<CatalogueInvoiceSnapshot[] | null> {
  const named = staged.actions.flatMap((action) =>
    action.kind === "link" || action.kind === "unlink"
      ? [action.invoiceId]
      : [],
  );
  const listed = await readLedgerKeyed(
    port,
    "ledger.invoice.list",
    {},
    "invoice_ids",
    named,
  );
  return listed.kind === "answer" ? listed.result : null;
}

/** Reads the rows of `ids` not in `rows` one by one, as the movements
 * staged outside the period shown. */
async function readMissing(
  port: LedgerPort,
  ids: readonly string[],
  rows: Map<string, LedgerTransactionReviewProjection>,
  read: ReadonlyMap<string, LedgerTransactionReviewProjection>,
): Promise<LedgerReadFailure | null> {
  for (const id of ids) {
    if (rows.has(id)) continue;
    try {
      const answer = readAnswer(
        await port.submit("ledger.view", { transaction_prefix: id }),
      );
      if (answer.kind === "failed") {
        // Not found is a movement that left: the plan says so.
        if (answer.failure.kind === "refused") continue;
        return answer.failure;
      }
      if (answer.result.transaction.transaction_id !== id) continue;
      rows.set(id, {
        transaction: answer.result.transaction,
        review_status: answer.result.review_status,
        group_label: read.get(id)?.group_label ?? null,
        own_account_id: read.get(id)?.own_account_id ?? null,
        // The view does not serve a reason's words; a row read through it
        // carries those of the list's row when there is one. Nothing shows
        // them: the staged plan reads movements, not their reasons.
        classification_reason_source:
          read.get(id)?.classification_reason_source ?? "none",
        classification_reason_words:
          read.get(id)?.classification_reason_words ?? "",
        classification_reason_words_language:
          read.get(id)?.classification_reason_words_language ?? null,
        withholding: read.get(id)?.withholding ?? [],
        gasto_capital_inmobiliario_words:
          read.get(id)?.gasto_capital_inmobiliario_words ?? null,
        gasto_capital_inmobiliario_words_language:
          read.get(id)?.gasto_capital_inmobiliario_words_language ?? null,
        iva_scope_words: read.get(id)?.iva_scope_words ?? null,
        iva_scope_words_language:
          read.get(id)?.iva_scope_words_language ?? null,
        public_payee_classification:
          read.get(id)?.public_payee_classification ?? null,
        // Nor whether it reads a spending category: the plan locks no cell.
        takes_expense_category: read.get(id)?.takes_expense_category ?? true,
        linked_invoice_classification:
          read.get(id)?.linked_invoice_classification ?? null,
      });
    } catch (error) {
      return readFailure(error);
    }
  }
  return null;
}

/** Every staged movement, as stored now. */
async function readStaged(
  port: LedgerPort,
  period: LedgerPeriod | null,
  content: StagedContent,
  read: ReadonlyMap<string, LedgerTransactionReviewProjection>,
): Promise<
  | { kind: "read"; rows: Map<string, LedgerTransactionReviewProjection> }
  | { kind: "failed"; failure: LedgerReadFailure }
> {
  const answer = await readWindow(port, period);
  if (answer.kind === "failed") return answer;
  const rows = rowsById(answer.rows);
  const failure = await readMissing(
    port,
    [...stagedMovements(content)],
    rows,
    read,
  );
  return failure ? { kind: "failed", failure } : { kind: "read", rows };
}

/** Whether two staged values are the same change. */
function sameValue(
  left: StagedValue | undefined,
  right: StagedValue | undefined,
): boolean {
  if (!left || !right) return left === right;
  return (
    left.kind === right.kind &&
    (left.kind === "clear" ||
      (right.kind === "set" && left.value === right.value))
  );
}

/** Whether two plain staged records hold the same content, whatever the
 * order their keys were written in. */
function sameJson(left: unknown, right: unknown): boolean {
  if (left === right) return true;
  if (
    typeof left !== "object" ||
    typeof right !== "object" ||
    left === null ||
    right === null ||
    Array.isArray(left) !== Array.isArray(right)
  )
    return false;
  const a = left as Record<string, unknown>;
  const b = right as Record<string, unknown>;
  const keys = Object.keys(a).filter((key) => a[key] !== undefined);
  const others = Object.keys(b).filter((key) => b[key] !== undefined);
  return (
    keys.length === others.length &&
    keys.every((key) => sameJson(a[key], b[key]))
  );
}

/** The fields a step saves on each movement it names. */
export function stepFields(step: PlanStep): Map<string, StageFieldName[]> {
  switch (step.kind) {
    case "bulk":
    case "batch":
      return new Map(step.rows.map((row) => [row.transactionId, row.fields]));
    case "classify":
    case "update":
      return new Map([[step.transactionId, step.fields]]);
    default:
      return new Map();
  }
}

export function useLedgerApply({
  port,
  period,
  content,
  read,
  dispatch,
  afterApply,
  rebase,
  pause,
  sealedOf,
  locale,
}: {
  port: LedgerPort;
  period: LedgerPeriod | null;
  content: StagedContent;
  /** The rows as the page read them when the changes were staged. */
  read: () => ReadonlyMap<string, LedgerTransactionReviewProjection>;
  dispatch: (event: StageEvent) => void;
  /** Reads the window again, with the readiness checks after it, and
   * follows new ids. */
  afterApply: (
    report: ApplyReport,
    rows: ReadonlyMap<string, LedgerTransactionReviewProjection>,
  ) => void;
  /** Compares what stays staged with the rows a re-read found. */
  rebase: (
    rows: ReadonlyMap<string, LedgerTransactionReviewProjection>,
  ) => void;
  /** The page's one write pause. */
  pause: WritePause;
  /** Which of `ids` a finalized declaration cites, read where not known. */
  sealedOf: (
    ids: readonly string[],
    progress?: SealedProgress,
  ) => Promise<SealedRead>;
  locale: string;
}) {
  const t = useStrings();
  const [state, setState] = useState<ReviewState>({ phase: "closed" });
  const paused = pause.held;
  const latest = useRef(content);
  latest.current = content;
  const asked = useRef(0);

  const open = useCallback(async () => {
    asked.current += 1;
    const mine = asked.current;
    setState({ phase: "reading", locks: null });
    const staged = latest.current;
    const before = read();
    const answer = await readStaged(port, period, staged, before);
    if (asked.current !== mine) return;
    if (answer.kind === "failed") {
      setState({ phase: "failed", failure: answer.failure });
      return;
    }
    const conflicts = askedConflicts(
      changedSinceRead(staged, before, answer.rows),
      staged,
    );
    const invoices = await readInvoices(port, staged);
    const { sealed, unread } = await sealedOf(
      [...stagedMovements(staged)],
      (done, total) => {
        if (asked.current !== mine) return;
        setState((current) =>
          current.phase === "reading"
            ? { ...current, locks: { done, total } }
            : current,
        );
      },
    );
    if (asked.current !== mine) return;
    setState({
      phase: "ready",
      rows: answer.rows,
      conflicts,
      invoices,
      sealed,
      unread,
      locks: null,
    });
  }, [port, period, read, sealedOf]);

  /** Reads again the sealed state the review could not read. */
  const rereadSealed = useCallback(async () => {
    if (state.phase !== "ready" || state.unread.size === 0 || state.locks)
      return;
    const mine = asked.current;
    const showing = (locks: LockProgress) =>
      setState((current) =>
        current.phase === "ready" && asked.current === mine
          ? { ...current, locks }
          : current,
      );
    showing({ done: 0, total: state.unread.size });
    const found = await sealedOf([...state.unread], (done, total) =>
      showing({ done, total }),
    );
    if (asked.current !== mine) return;
    setState((current) =>
      current.phase === "ready"
        ? {
            ...current,
            sealed: new Set([...current.sealed, ...found.sealed]),
            unread: found.unread,
            locks: null,
          }
        : current,
    );
  }, [state, sealedOf]);

  /** Reads the catalogue again where the review could not read it. */
  const rereadInvoices = useCallback(async () => {
    const mine = asked.current;
    const invoices = await readInvoices(port, latest.current);
    if (asked.current !== mine) return;
    setState((current) =>
      current.phase === "ready" ? { ...current, invoices } : current,
    );
  }, [port]);

  const close = useCallback(() => {
    asked.current += 1;
    setState((current) =>
      current.phase === "applying" ? current : { phase: "closed" },
    );
  }, []);

  /** The person looked at a conflict and chose: theirs drops the staged
   * fields, mine keeps them over what is stored now. */
  const resolve = useCallback(
    (id: string, keep: "mine" | "theirs", fields: StageFieldName[]) => {
      if (keep === "theirs")
        for (const field of fields)
          dispatch({ type: "revert_cell", id, field });
      setState((current) =>
        current.phase === "ready"
          ? {
              ...current,
              conflicts: current.conflicts.filter(
                (conflict) => conflict.transactionId !== id,
              ),
            }
          : current,
      );
    },
    [dispatch],
  );
  const resolveAll = useCallback(() => {
    setState((current) =>
      current.phase === "ready" ? { ...current, conflicts: [] } : current,
    );
  }, []);

  /** Drops from the stage what `step` was found to have saved on `id`,
   * which `sent` is the stage it was sent from: staged again, it would be
   * a change to the value already stored. A value or an action staged
   * again since, while writes were paused, is the person's newer change
   * and stays. */
  const dropSaved = useCallback(
    (step: PlanStep, id: string, sent: StagedContent) => {
      const now = latest.current;
      for (const field of stepFields(step).get(id) ?? [])
        if (sameValue(now.rows[id]?.[field], sent.rows[id]?.[field]))
          dispatch({ type: "revert_cell", id, field });
      if (step.kind !== "action" && step.kind !== "answer") return;
      // A re-staged approval keeps its id, so its content tells it apart.
      const staged = now.actions.find((action) => action.id === step.action.id);
      if (staged && sameJson(staged, step.action))
        dispatch({ type: "drop_action", id: step.action.id });
    },
    [dispatch],
  );

  const settle = useCallback(
    async (
      step: PlanStep,
      staged: StagedContent,
      seen: ReadonlySet<string>,
    ): Promise<Finding[] | null> => {
      const answer = await readStaged(port, period, staged, read());
      if (answer.kind === "failed") return null;
      const found = resolveUnknown(step, staged, answer.rows);
      // What the read after the apply saw saved was saved, whatever changed
      // it since.
      for (const id of seen) found.set(id, "saved");
      for (const [id, resolution] of found)
        if (resolution === "saved") dropSaved(step, id, staged);
      rebase(answer.rows);
      // A rules apply is keyed by its action, which is worded.
      const nameOf = (id: string) => {
        const action = staged.actions.find((found) => found.id === id);
        return action
          ? actionText(t, locale, action)
          : movementName(id, answer.rows, staged);
      };
      // One movement is named; several are counted by outcome, and the
      // banner shows them, since a name does not tell one from another.
      if (found.size === 1)
        return [...found].map(([id, resolution]) =>
          t(`desktop.ledger.paused.found_${resolution}`, {
            movement: nameOf(id),
          }),
        );
      const by = new Map<UnknownResolution, string[]>();
      for (const [id, resolution] of found)
        by.set(resolution, [...(by.get(resolution) ?? []), id]);
      return UNKNOWN_RESOLUTIONS.flatMap((resolution): Finding[] => {
        const ids = by.get(resolution) ?? [];
        return ids.length
          ? [
              {
                text: t(`desktop.ledger.paused.counted_${resolution}`, {
                  count: ids.length,
                }),
                ids,
              },
            ]
          : [];
      });
    },
    [port, period, read, dropSaved, rebase, t, locale],
  );

  const apply = useCallback(
    async (plan: LedgerPlan) => {
      if (state.phase !== "ready" || paused) return;
      const rows = state.rows;
      const staged = latest.current;
      setState({ phase: "applying", plan, reports: [], rows });
      dispatch({ type: "apply_started" });
      const report = await runPlan(port, plan, (step) =>
        setState((current) =>
          current.phase === "applying"
            ? { ...current, reports: [...current.reports, step] }
            : current,
        ),
      );
      for (const event of stageAfterApply(staged, report)) dispatch(event);
      // The paused write is the one whose outcome was not observed, which
      // may be a write that followed an action rather than a planned one.
      const unobserved = report.steps.find(
        (step) =>
          step.outcome.kind === "unknown" ||
          step.outcome.kind === "saved_unread",
      );
      const seen = new Set<string>();
      if (report.paused && unobserved) {
        const step = unobserved.step;
        pause.hold({
          what: stepName(t, step, rows, staged),
          outcome:
            unobserved.outcome.kind === "saved_unread"
              ? "saved_unread"
              : "unknown",
          settle: () => settle(step, staged, seen),
        });
      }
      // What was unchanged is shown as stored, read again.
      const after = await readWindow(port, period);
      const fresh = after.kind === "read" ? rowsById(after.rows) : null;
      if (fresh) await readMissing(port, report.reread, fresh, rows);
      // A held write this read already shows saved leaves the stage now, so
      // no staged value stands equal to the stored one. Writes stay paused
      // until the person's re-read, which reports it as saved.
      if (report.paused && unobserved && fresh)
        for (const [id, resolution] of resolveUnknown(
          unobserved.step,
          staged,
          fresh,
        ))
          if (resolution === "saved") {
            seen.add(id);
            dropSaved(unobserved.step, id, staged);
          }
      setState({
        phase: "done",
        plan,
        report,
        fresh,
        rows,
        checkedAt: Date.now(),
      });
      afterApply(report, fresh ?? rows);
    },
    [
      state,
      paused,
      port,
      period,
      dispatch,
      afterApply,
      pause,
      t,
      settle,
      dropSaved,
    ],
  );

  return {
    state,
    open,
    close,
    resolve,
    resolveAll,
    apply,
    paused,
    rereadInvoices,
    rereadSealed,
  };
}
