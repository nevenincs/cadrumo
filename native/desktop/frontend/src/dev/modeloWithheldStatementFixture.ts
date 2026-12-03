import type { ModeloWorkbenchFormProjectionV1 } from "../shell/modeloContract/modeloWorkForm";

// What the withheld-statement scenario needs that no stored read holds yet:
// a Modelo 130 whose expenses the records leave without a figure while the
// quarter holds received invoices no movement names, so the statement that
// there were no expenses is not offered and the form says why, naming them.
// The words are placeholders in the shape the application serves. Design
// and test evidence only: nothing here is a taxpayer's.

/** The placeholder words the scenario serves. */
export const WITHHELD_WORDS = {
  action: "‹statement action›",
  reason: "‹why not: received invoices R-1, R-2 and R-3 hold expenses›",
} as const;

/** `envelope` serving no statement that the expenses were none, and why. */
export function withWithheldStatement(
  envelope: ModeloWorkbenchFormProjectionV1,
): void {
  const form = envelope.form.form;
  form.carry_attestations = form.carry_attestations.filter(
    (entry) => entry.family !== "renta_activity_expenses_none",
  );
  form.withheld_statements = [
    {
      family: "renta_activity_expenses_none",
      action_words: WITHHELD_WORDS.action,
      reason_words: WITHHELD_WORDS.reason,
    },
  ];
}
