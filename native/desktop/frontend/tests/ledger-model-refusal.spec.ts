import { expect, test } from "@playwright/test";
import {
  modelRefusalOf,
  modelRefusalOfOutcome,
} from "../src/components/ledger/inspector/modelRefusal";
import {
  servedNextStep,
  type LedgerErrorDetail,
  type LedgerOutcome,
} from "../src/shell/ledger";
import { modelFailureText } from "../src/components/ledger/inspector/inspectorWords";

// The refusal a model review settles with when this installation bars reads
// off this computer: the window shows the sentence the backend served and the
// step it served, never the generic words for a model that cannot be reached.

const SENTENCE = "This document was not read off this computer (synthetic).";

const step = {
  kind: "choose_reading_model",
  words: "Choose a model that runs on this computer",
} as const;

const detail = (extra: Partial<LedgerErrorDetail>): LedgerErrorDetail => ({
  detail_version: 1,
  kind: "registered_error",
  error_code: "REFUSED_LLM_OFF_HOST_BARRED",
  message_key: "errors.refused.refused_llm_off_host_barred",
  context: [],
  context_entries_omitted: 0,
  precondition_verdict_json: null,
  ...extra,
});

const refused = (served: LedgerErrorDetail | null): LedgerOutcome => ({
  kind: "refused",
  operation_id: "a".repeat(64),
  revision: 3,
  reason: "REFUSED_LLM_OFF_HOST_BARRED",
  detail: served,
});

const served = detail({
  refusal_words: SENTENCE,
  refusal_words_language: "en",
  next_step: step,
});

test("a refused review serves its sentence and its step", () => {
  const refusal = modelRefusalOfOutcome(refused(served));
  expect(refusal?.words).toBe(SENTENCE);
  expect(refusal?.step).toEqual(step);
  expect(servedNextStep(served)).toEqual(step);
});

test("the served sentence is not the words for an unavailable model", () => {
  const refusal = modelRefusalOfOutcome(refused(served));
  const generic = modelFailureText(
    (key: string) => `generic:${key}`,
    "REFUSED_LLM_OFF_HOST_BARRED",
  );
  expect(refusal?.words).not.toBe(generic);
  expect(refusal?.words).toBe(SENTENCE);
});

test("a refusal that served nothing keeps the words of its code", () => {
  expect(modelRefusalOfOutcome(refused(detail({})))).toBeNull();
  expect(modelRefusalOfOutcome(refused(null))).toBeNull();
  expect(modelRefusalOf(undefined)).toBeNull();
});

test("a retired off-host consent step is not served", () => {
  const retired = detail({
    refusal_words: SENTENCE,
    refusal_words_language: "en",
    next_step: {
      kind: "resolve_off_host_consent",
      words: "Choose how to read this document",
      remedies: [],
    } as never,
  });
  expect(servedNextStep(retired)).toBeNull();
  expect(modelRefusalOf(retired)?.step).toBeNull();
});
