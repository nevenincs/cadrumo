// The issue lines a scenario shape adds to a served form read, each standing
// for what the backend serves in a state no stored envelope reaches.
import type {
  ModeloFormIssueLine,
  ModeloWorkbenchFormProjectionV1,
} from "../shell/modeloContract/modeloWorkForm";
import type { Translate } from "../shell/strings";
import { ASSET_NOTES } from "./modeloAssetNotes";

/** A form read after its calculation kept asset notes: each is a line to
 * check, as the backend words it, and a note of the form. */
export function withAssetNotes(
  form: ModeloWorkbenchFormProjectionV1,
  t: Translate,
): ModeloWorkbenchFormProjectionV1 {
  return {
    ...form,
    issue_lines: [
      ...form.issue_lines,
      ...ASSET_NOTES.map((note): ModeloFormIssueLine => ({
        level: "check",
        box: null,
        invoice_id: null,
        where: null,
        message: note.message,
        action: t("workspace.modelo.notes.lead"),
        detail: note.detail,
        technical: note.reason,
        address: null,
        in_records: false,
        surface: null,
        compared_surface: null,
        from_calculation: true,
        recalculates: false,
        finding_id: null,
        resolution_answer: null,
        answer_lead_words: null,
        answer_lead_words_language: null,
        door: null,
        movement: null,
        profile_step: null,
        work: null,
      })),
    ],
  };
}

/** A form read with one blocking line whose figures come from the payers'
 * withholding certificates, which the Check tab can open. */
export function withWithholdingLine(
  form: ModeloWorkbenchFormProjectionV1,
): ModeloWorkbenchFormProjectionV1 {
  return {
    ...form,
    issue_lines: [
      {
        level: "blocks",
        box: null,
        invoice_id: null,
        where: null,
        message:
          "The withholding payers took from your income is not recorded yet.",
        action:
          "Record the payers' certificates or state that none was withheld.",
        detail: null,
        technical: "withholding_not_recorded",
        address: null,
        in_records: false,
        surface: "withholding",
        compared_surface: null,
        from_calculation: false,
        recalculates: false,
        finding_id: null,
        resolution_answer: null,
        answer_lead_words: null,
        answer_lead_words_language: null,
        door: null,
        movement: null,
        profile_step: null,
        work: null,
      },
      ...form.issue_lines,
    ],
  };
}

/** The profile detail a box of the income quarter waits on, as the
 * calculation names the imputation criterion. */
export const PROFILE_FACT_PATH = "irpf.activity_income_imputation_criterion";

/** The household group a box waits on when the profile states none of its
 * people and not that there are none: the descendants. */
export const HOUSEHOLD_GROUP_PATH = "renta_family.descendiente";

/** A form read whose first noted box waits on a profile detail, or on the
 * household group at `path`: its line leads to the profile and serves the
 * step that opens it. */
export function withProfileFactLine(
  form: ModeloWorkbenchFormProjectionV1,
  path: string = PROFILE_FACT_PATH,
): ModeloWorkbenchFormProjectionV1 {
  const at = form.issue_lines.findIndex(
    (line) =>
      line.from_calculation &&
      line.address?.kind === "casilla" &&
      !line.in_records,
  );
  if (at < 0) return form;
  return {
    ...form,
    issue_lines: form.issue_lines.map((line, index) =>
      index === at
        ? {
            ...line,
            surface: "profile",
            profile_step: {
              kind: "open_profile_field",
              path,
              words:
                path === PROFILE_FACT_PATH
                  ? "Fill in the income and expense allocation criterion"
                  : "Fill in Descendant",
            },
          }
        : line,
    ),
  };
}
