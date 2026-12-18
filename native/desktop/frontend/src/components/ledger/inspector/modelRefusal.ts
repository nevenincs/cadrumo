import type { LedgerErrorDetail, LedgerOutcome } from "../../../shell/ledger";
import { servedNextStep, servedRefusalWords } from "../../../shell/ledger";
import type { OperationNextStepV1 } from "../../../shell/ledgerDocumentContract";

/** What a refused model review serves beyond its closed code: the sentence
 * the backend worded and the step that puts the refusal right. */
export type ModelRefusal = {
  words: string | null;
  step: OperationNextStepV1 | null;
};

/** What the backend served for a refused review; null when it served
 * neither, so the page falls back to the words of the code. */
export function modelRefusalOf(
  detail: LedgerErrorDetail | null | undefined,
): ModelRefusal | null {
  const words = servedRefusalWords(detail);
  const step = servedNextStep(detail);
  return words === null && step === null ? null : { words, step };
}

/** The served refusal of an outcome the page asked a review for; null for an
 * outcome that is not a refusal or served nothing. */
export function modelRefusalOfOutcome(
  outcome: LedgerOutcome,
): ModelRefusal | null {
  return outcome.kind === "refused" ? modelRefusalOf(outcome.detail) : null;
}
