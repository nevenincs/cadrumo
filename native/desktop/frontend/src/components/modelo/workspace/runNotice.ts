import {
  isProfileStep,
  servedFurtherSteps,
  type LedgerErrorDetail,
} from "../../../shell/ledger";
import { refusalWays, servedVerdictFromJson } from "../../../shell/refusal";
import type { Translate } from "../../../shell/strings";
import type { OperationRun } from "../dialogs/operationRun";
import type { HistoryNotice } from "./HistoryView";

/** The operation a further way out names when it is stated on the
 * declaration's own form. */
const ON_THE_FORM = "modelo.work.form";

/** The first further way out the refusal served that is stated on this
 * declaration's form, with its words and the input it names; undefined when
 * it served none. */
function onTheForm(
  detail: LedgerErrorDetail | null,
): { words: string; bindingId: string | null } | undefined {
  const way = refusalWays(
    servedVerdictFromJson(detail?.precondition_verdict_json),
  ).find(
    (way) =>
      way.role === "alternative" &&
      way.action_words !== null &&
      way.target_operation_ids.includes(ON_THE_FORM),
  );
  if (!way?.action_words) return undefined;
  const binding = way.argument_bindings.find(
    (argument) => argument.argument_name === "binding_id",
  )?.value;
  return {
    words: way.action_words,
    bindingId: typeof binding === "string" ? binding : null,
  };
}

/** What an operation came to, said for the person; null when it settled. */
export function runNotice(
  t: Translate,
  run: OperationRun<unknown>,
): HistoryNotice {
  switch (run.kind) {
    case "settled":
    case "saved_unread":
      return null;
    case "refused": {
      // The backend words why; the window shows it as served, with the
      // movement or profile detail it names one step away, and a further way
      // out it serves on this declaration's form. A refusal whose words could
      // not be read says so; the host recorded why it could not read them.
      const statement = onTheForm(run.detail);
      // A refusal naming several profile details serves a door for each.
      const profileSteps = [
        ...(run.step ? [run.step] : []),
        ...servedFurtherSteps(run.detail),
      ].filter(isProfileStep);
      return {
        tone: "warning",
        words: run.words ?? t("workspace.modelo.outcome.refused_unread"),
        ...(run.step?.kind === "open_movement"
          ? {
              movement: {
                transactionId: run.step.transaction_id,
                period: run.step.period ?? null,
                words: run.step.words,
              },
            }
          : {}),
        ...(run.step?.kind === "open_iva_wallet_opening_balance"
          ? {
              openingBalance: {
                modelo: run.step.modelo,
                filingYear: run.step.filing_year,
                periodCode: run.step.period_code,
                words: run.step.words,
              },
            }
          : {}),
        ...(run.step?.kind === "open_iva_wallet"
          ? {
              ivaWallet: {
                workUnitId: run.step.work_unit_id,
                words: run.step.words,
              },
            }
          : {}),
        ...(profileSteps.length > 0 ? { profileSteps } : {}),
        ...(statement ? { statement } : {}),
      };
    }
    case "not_sent":
      return {
        tone: "warning",
        words: t("workspace.modelo.outcome.failed"),
      };
    case "unknown":
      return null;
  }
}
