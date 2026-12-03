import { useEffect, useMemo, useState } from "react";
import type {
  CatalogueInvoiceSnapshot,
  OutputLanguage,
} from "../../../shell/ledgerInvoiceContract";
import { useNavigationGuard } from "../../../shell/navigation/hooks";
import { useStrings } from "../../../shell/strings";
import { useVocabulary } from "../suggestions/SuggestionsProvider";
import type { InvoiceEditorProps } from "./InvoiceEditor";
import { useInvoiceEditorDraft } from "./invoiceEditorDraft";
import {
  checkCorrection,
  checkDraft,
  correctionOf,
  correctionPreview,
  readDraft,
  type CorrectionDraft,
  type InvoiceDraft,
  type Problem,
} from "./invoiceModel";
import { useInvoicePreview } from "./invoicePreview";
import { problemText } from "./invoiceWords";
import { useInvoiceEditorWrites } from "./useInvoiceEditorWrites";
import {
  addedDates,
  correctedDates,
  usePresentedDeclarations,
} from "./usePresentedDeclarations";

/** Draft validation, preview correlation and review-stage state for the invoice sheet. */
export function useInvoiceEditor({
  port,
  locale,
  invoices,
  target,
  onClose,
  onWritten,
  say,
}: Pick<
  InvoiceEditorProps,
  "port" | "locale" | "invoices" | "target" | "onClose" | "onWritten" | "say"
>) {
  const t = useStrings();
  const vocabulary = useVocabulary();
  const opened =
    target.kind === "open"
      ? (invoices.find((found) => found.invoice_id === target.invoiceId) ??
        null)
      : null;
  // The stored invoice as it was opened: a write closes the editor.
  const [stored] = useState<CatalogueInvoiceSnapshot | null>(opened);
  const draftState = useInvoiceEditorDraft(
    vocabulary.defaultClass,
    vocabulary.defaultCurrency,
  );
  const { draft, setDraft } = draftState;
  const [correction, setCorrection] = useState<CorrectionDraft | null>(() =>
    opened ? correctionOf(opened) : null,
  );
  const [chosen, setStage] = useState<"edit" | "remove">("edit");
  // Review waits for the ledger's answer to the draft as it stands: asked
  // for here, it opens once that answer would accept.
  const [wantsReview, setWantsReview] = useState(false);
  // A review the ledger's answer did not let open: counted, so each refusal
  // is said and focused again, until the person changes the draft.
  const [held, setHeld] = useState(0);
  const backToEdit = () => {
    setStage("edit");
    setWantsReview(false);
    setHeld(0);
  };
  const [asking, setAsking] = useState(false);
  const [tried, setTried] = useState(false);
  const [touched, setTouched] = useState<ReadonlySet<string>>(new Set());
  const [duplicate, setDuplicate] = useState<string | null>(null);
  const writes = useInvoiceEditorWrites({
    port,
    stored,
    onClose,
    onWritten,
    say,
    backToEdit,
    setDuplicate,
  });
  const { sending, outcome, setOutcome } = writes;
  const isNew = target.kind === "new";
  const reading = useMemo(
    () => readDraft(draft, vocabulary.correctiveClass),
    [draft, vocabulary.correctiveClass],
  );
  const asked = useMemo(
    () =>
      isNew
        ? reading.preview
        : stored && correction
          ? correctionPreview(stored, correction, vocabulary.correctiveClass)
          : {},
    [isNew, reading, stored, correction, vocabulary.correctiveClass],
  );
  const preview = useInvoicePreview(port, asked);
  const answered = preview.current;
  const check = useMemo(
    () => checkDraft(draft, reading, answered),
    [draft, reading, answered],
  );
  const corrected = useMemo(
    () =>
      stored && correction
        ? checkCorrection(
            stored,
            correction,
            answered,
            vocabulary.correctiveClass,
          )
        : null,
    [stored, correction, answered, vocabulary.correctiveClass],
  );
  const ready = isNew ? check.request : (corrected?.request ?? null);
  const stage =
    chosen === "edit" && wantsReview && ready && duplicate === null
      ? "confirm"
      : chosen;
  // Up for review, the write is weighed against the declarations registered
  // as presented: the ledger names any whose period its dates fall in.
  const presented = usePresentedDeclarations(
    port,
    locale as OutputLanguage,
    stage !== "confirm"
      ? null
      : isNew
        ? check.request
          ? addedDates(check.request)
          : null
        : stored && corrected?.request
          ? correctedDates(stored, corrected.request)
          : null,
  );
  // Once the answer to the draft as it stands is in, or its read failed, a
  // review it does not let open is held, never left silent.
  const settled =
    !preview.updating && (preview.current !== null || preview.failed);
  useEffect(() => {
    if (!wantsReview || chosen !== "edit" || !settled) return;
    if (ready && duplicate === null) return;
    setWantsReview(false);
    setHeld((count) => count + 1);
  }, [wantsReview, chosen, settled, ready, duplicate]);
  const problems: Record<string, Problem> = isNew
    ? check.problems
    : (corrected?.problems ?? {});
  const unknown = outcome?.kind === "unknown";
  const dirty = isNew ? draftState.dirty : (corrected?.changed.length ?? 0) > 0;
  // The editor weighs its own work before a navigation takes the section
  // down, instead of holding the window as a sheet does.
  useNavigationGuard(
    "ledger/invoices",
    sending ? "busy" : dirty ? "dirty" : "clean",
    { discard: onClose },
  );

  const touch = (field: string) =>
    setTouched((held) => (held.has(field) ? held : new Set(held).add(field)));
  const shown = (field: string) => {
    const problem = problems[field];
    if (!problem) return null;
    if (
      tried ||
      (problem.kind === "finding" && !problem.quiet) ||
      (touched.has(field) &&
        (problem.kind === "grammar" || problem.kind === "finding"))
    )
      return problemText(t, problem);
    return null;
  };
  const edit = <K extends keyof InvoiceDraft>(
    key: K,
    value: InvoiceDraft[K],
  ) => {
    setDraft((held) => ({ ...held, [key]: value }));
    if (key === "number") setDuplicate(null);
    if (outcome?.kind !== "unknown") setOutcome(null);
    backToEdit();
  };
  const correct = <K extends keyof CorrectionDraft>(
    key: K,
    value: CorrectionDraft[K],
  ) => {
    setCorrection((held) => (held ? { ...held, [key]: value } : held));
    if (outcome?.kind !== "unknown") setOutcome(null);
    backToEdit();
  };

  const close = () => {
    if (sending) return;
    if (asking) {
      setAsking(false);
      return;
    }
    if (dirty) setAsking(true);
    else onClose();
  };

  return {
    ...writes,
    stored,
    draft,
    correction,
    setStage,
    stage,
    asking,
    setAsking,
    tried,
    touched,
    duplicate,
    isNew,
    preview,
    check,
    corrected,
    unknown,
    shown,
    touch,
    edit,
    correct,
    close,
    dirty,
    setTried,
    setWantsReview,
    held,
    presented,
  };
}

export type InvoiceEditorState = ReturnType<typeof useInvoiceEditor>;
