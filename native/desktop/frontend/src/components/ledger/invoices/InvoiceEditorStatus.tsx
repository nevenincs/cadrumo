import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import type { Ref } from "react";
import { listOf } from "../../../shared/lists";
import type { InvoiceFiguresPreviewRateSlot } from "../../../shell/ledgerInvoiceContract";
import type { PresentedCheck } from "./usePresentedDeclarations";
import { useStrings } from "../../../shell/strings";
import { wordOrToken } from "../../../shell/tokenWords";
import type {
  PlacedFindings,
  PreviewFinding,
  Requirement,
} from "./invoiceModel";
import { findingText } from "./invoiceWords";
import type { Outcome } from "./useInvoiceEditorWrites";

/** What the ledger could not answer, or found with no field to show it on. */
export function PreviewNotes({
  failed,
  onRetry,
  refusedUnsaid,
  findings,
  slots,
}: {
  failed: boolean;
  onRetry(): void;
  refusedUnsaid: boolean;
  findings: PlacedFindings;
  slots: readonly InvoiceFiguresPreviewRateSlot[];
}) {
  const t = useStrings();
  const lineWarnings: PreviewFinding[] = Object.entries(
    findings.warnings,
  ).flatMap(([place, finding]) => (place.startsWith("line:") ? [finding] : []));
  const notes = [...findings.general, ...lineWarnings];
  return (
    <>
      {failed && (
        <Alert
          tone="warning"
          role="alert"
          icon={<Icon name="alert" />}
          className="ledger-invoice-unavailable"
        >
          <AlertTitle>
            {t("desktop.ledger.invoices.figures_unavailable")}
          </AlertTitle>
          <div className="mt-1">
            <Button size="xs" variant="outline" onClick={onRetry}>
              {t("desktop.ledger.invoices.figures_retry")}
            </Button>
          </div>
        </Alert>
      )}
      {refusedUnsaid && (
        <Alert
          tone="warning"
          icon={<Icon name="alert" />}
          className="ledger-invoice-would-refuse"
        >
          {t("desktop.ledger.invoices.would_refuse")}
        </Alert>
      )}
      {notes.length > 0 && (
        <Alert
          tone="warning"
          icon={<Icon name="alert" />}
          className="ledger-invoice-findings"
        >
          <ul className="flex flex-col gap-0.5 text-sm">
            {notes.map((finding) => (
              <li
                key={`${finding.code}-${finding.line_key ?? ""}`}
                data-finding={finding.code}
              >
                {findingText(t, finding, slots)}
              </li>
            ))}
          </ul>
        </Alert>
      )}
    </>
  );
}

export function OutcomeAlert({
  outcome,
  sending,
  onCheck,
}: {
  outcome: Outcome | null;
  sending: boolean;
  onCheck(): void;
}) {
  const t = useStrings();
  if (!outcome) return null;
  if (outcome.kind === "unknown")
    return (
      <Alert
        tone="danger"
        role="alert"
        icon={<Icon name="unknown" />}
        className="ledger-invoice-unknown"
      >
        <AlertTitle>{t("desktop.ledger.invoices.unknown")}</AlertTitle>
        <AlertDescription>
          {t(
            outcome.checked
              ? "desktop.ledger.invoices.unknown_unread"
              : "desktop.ledger.invoices.unknown_note",
          )}
        </AlertDescription>
        <div className="mt-1">
          <Button
            size="xs"
            variant="outline"
            pending={sending}
            onClick={onCheck}
          >
            {t("desktop.ledger.invoices.check")}
          </Button>
        </div>
      </Alert>
    );
  if (outcome.kind === "not_saved")
    return (
      <Alert
        tone="warning"
        icon={<Icon name="alert" />}
        className="ledger-invoice-not-saved"
      >
        {t("desktop.ledger.invoices.not_saved")}
      </Alert>
    );
  return (
    <Alert
      tone="danger"
      role="alert"
      icon={<Icon name="refused" />}
      className="ledger-invoice-refused"
    >
      {outcome.kind === "refused"
        ? outcome.text
        : t("desktop.ledger.invoices.failed")}
    </Alert>
  );
}

/** Why a review that was asked for did not open: the requirements still
 * unmet, by the checklist's own words, or else that the ledger did not
 * answer, or that a marked field holds it back. Focused when it is all the
 * editor can point at. */
export function ReviewHeld({
  requirements,
  unanswered,
  ref,
}: {
  requirements: readonly Requirement[];
  unanswered: boolean;
  ref?: Ref<HTMLParagraphElement>;
}) {
  const t = useStrings();
  const unmet = requirements
    .filter(({ met }) => !met)
    .map(({ name }) =>
      wordOrToken(t, "desktop.ledger.invoices.requirement.", name),
    );
  const words = unanswered
    ? t("desktop.ledger.invoices.review_held.unanswered")
    : unmet.length > 0
      ? t("desktop.ledger.invoices.review_held.missing", {
          missing: listOf(t.locale, unmet),
        })
      : t("desktop.ledger.invoices.review_held.marked");
  return (
    <p
      ref={ref}
      role="alert"
      tabIndex={-1}
      className="ledger-invoice-review-held flex items-start gap-1.5 text-sm text-destructive outline-none"
    >
      <Icon name="alert" size="xs" className="mt-0.5 shrink-0" />
      {words}
    </p>
  );
}

/** Before a write lands, each declaration registered as presented that its
 * dates fall in, by the ledger's answer: the write is allowed, and that
 * declaration will need a correction. A check that failed says so. */
export function PresentedWarning({
  check,
  onRetry,
}: {
  check: PresentedCheck;
  onRetry(): void;
}) {
  const t = useStrings();
  if (check.phase === "idle") return null;
  if (check.phase === "checking")
    return (
      <p className="ledger-invoice-presented-checking text-sm text-muted-foreground">
        {t("desktop.ledger.invoices.presented.checking")}
      </p>
    );
  if (check.phase === "failed")
    return (
      <Alert
        tone="warning"
        role="alert"
        icon={<Icon name="alert" />}
        className="ledger-invoice-presented-unchecked"
      >
        <AlertDescription className="flex flex-wrap items-center gap-2">
          {t("desktop.ledger.invoices.presented.unchecked")}
          <Button variant="link" size="xs" onClick={onRetry}>
            {t("desktop.ledger.invoices.presented.retry")}
          </Button>
        </AlertDescription>
      </Alert>
    );
  if (check.declarations.length === 0) return null;
  return (
    <Alert
      tone="warning"
      role="alert"
      icon={<Icon name="alert" />}
      className="ledger-invoice-presented"
    >
      <AlertTitle>{t("desktop.ledger.invoices.presented.title")}</AlertTitle>
      <AlertDescription>
        <ul className="flex flex-col gap-1">
          {check.declarations.map((declaration) => (
            <li
              key={declaration.calculation_revision_id}
              data-modelo={declaration.modelo}
              data-period={declaration.period}
            >
              {t("desktop.ledger.invoices.presented.item", {
                period: declaration.period_words,
                modelo: declaration.modelo,
              })}
            </li>
          ))}
        </ul>
      </AlertDescription>
    </Alert>
  );
}
