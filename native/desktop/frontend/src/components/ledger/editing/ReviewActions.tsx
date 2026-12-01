import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { facts } from "@/shell/compose";
import { actionRows, type StagedAction } from "../../../shell/ledgerStage";
import { useStrings, type Translate } from "../../../shell/strings";
import type { LedgerTransactionReviewProjection } from "../../../shell/ledgerReadContract";
import { formatPercent } from "../../../shared/numbers";
import {
  categoryLabel,
  classificationText,
  ivaCategoryLabel,
} from "../movements/movementWords";
import { valueText } from "./editingWords";
import { titleOf } from "./reviewLabels";

// ---- Actions in words -------------------------------------------------------

/** An action as the review and the tray name it, in plain words. */
export function actionText(
  t: Translate,
  locale: string,
  action: StagedAction,
): string {
  switch (action.kind) {
    case "iva_derive":
      return t("desktop.ledger.apply.action.iva_derive", {
        category: ivaCategoryLabel(t, action.ivaCategory),
      });
    case "allocate":
      return t("desktop.ledger.apply.action.allocate", {
        share: formatPercent(locale || "en", action.businessPct, {
          unit: "fraction",
        }),
      });
    case "attach_file":
      return t(
        action.supplementary
          ? "desktop.ledger.apply.action.attach_file_other"
          : "desktop.ledger.apply.action.attach_file_purchase",
        { name: action.name },
      );
    case "attach":
      // Where the person chose an invoice, the line names that invoice, not
      // only the movement it is linked to.
      if (action.invoice)
        return t("desktop.ledger.documents.attach_to", {
          number: facts(t, [
            action.invoice.number,
            action.invoice.counterparty,
          ]),
        });
      return t(
        action.evidenceId === null
          ? "desktop.ledger.apply.action.attach_other"
          : "desktop.ledger.apply.action.attach_purchase",
      );
    case "rule_apply":
      return t("desktop.ledger.apply.action.rule_apply", {
        count: action.transactionIds.length,
      });
    default:
      return t(`desktop.ledger.apply.action.${action.kind}`);
  }
}

/** An action's lines in the review: a split adds each part, with the
 * classification it is given once the split has made it. */
export function actionLines(
  t: Translate,
  locale: string,
  action: StagedAction,
): string[] {
  const lines = [actionText(t, locale, action)];
  if (action.kind === "split")
    for (const child of action.children)
      lines.push(
        facts(t, [
          valueText(t, locale, "amount", child.amount),
          child.description,
          child.classify
            ? classificationText(t, locale, {
                business_classification: child.classify.classification,
                business_pct: child.classify.business_pct ?? null,
              })
            : "",
          child.classify?.category_id
            ? categoryLabel(t, child.classify.category_id)
            : "",
        ]),
      );
  return lines;
}

/** Action kinds the review lists in a section of their own: links and
 * unlinks, model approvals and rule applies. */
const LISTED_ELSEWHERE: ReadonlySet<StagedAction["kind"]> = new Set([
  "link",
  "unlink",
  "suggestion",
  "rule_apply",
]);

/** Every other staged action, each with the movement it acts on: a
 * calculation or an attachment counts in the plan, so the review names it
 * beside the field changes rather than only inside the folded list. */
export function OtherActions({
  actions,
  rows,
  locale,
  onDrop,
}: {
  actions: readonly StagedAction[];
  rows: ReadonlyMap<string, LedgerTransactionReviewProjection>;
  locale: string;
  onDrop: (id: string) => void;
}) {
  const t = useStrings();
  const listed = actions.filter((action) => !LISTED_ELSEWHERE.has(action.kind));
  if (!listed.length) return null;
  return (
    <section
      className="ledger-review-actions grid gap-2"
      aria-labelledby="ledger-review-actions-heading"
    >
      <h3
        id="ledger-review-actions-heading"
        className="text-xs font-semibold tracking-wide text-muted-foreground uppercase"
      >
        {t("desktop.ledger.apply.actions_heading")}
      </h3>
      <ul className="grid gap-1.5">
        {listed.map((action) => {
          const [line, ...more] = actionLines(t, locale, action);
          const movement = facts(
            t,
            actionRows(action).map((id) => titleOf(t, rows, id)),
          );
          return (
            <li
              key={action.id}
              data-action={action.kind}
              className="flex items-start gap-2 border-b border-border pb-1.5"
            >
              <span className="grid min-w-0 flex-1 gap-0.5 text-sm">
                <span className="font-medium [overflow-wrap:anywhere]">
                  {movement}
                </span>
                <span>{line}</span>
                {more.map((text, at) => (
                  <span key={at} className="text-muted-foreground">
                    {text}
                  </span>
                ))}
              </span>
              <Button
                variant="ghost"
                size="icon-xs"
                aria-label={t("desktop.ledger.apply.drop", {
                  movement: facts(t, [movement, line]),
                })}
                onClick={() => onDrop(action.id)}
              >
                <Icon name="close" size="xs" />
              </Button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
