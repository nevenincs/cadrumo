import { expect, test } from "@playwright/test";
import type { LedgerErrorDetail, LedgerOutcome } from "../src/shell/ledger";
import type { ModeloPort } from "../src/shell/modelo";
import { runOperation } from "../src/components/modelo/dialogs/operationRun";
import { runNotice } from "../src/components/modelo/workspace/runNotice";
import type { Translate } from "../src/shell/strings";

// A refused write whose reason the window could not read says so; it never
// shows only that nothing was done.

const t = Object.assign((key: string) => key, { locale: "en" }) as Translate;

const refused = (detail: LedgerErrorDetail | null): LedgerOutcome => ({
  kind: "refused",
  operation_id: "op-1",
  revision: 2,
  reason: "REFUSED_MODELO_LEDGER_PREFLIGHT_BLOCKED",
  detail,
});

const rejection = (code: string, operation_id: string | null = null) =>
  Object.assign(new Error(code), { code, operation_id });

function port(observe: () => Promise<LedgerOutcome>): ModeloPort {
  return { observe } as unknown as ModeloPort;
}

test("a settled refusal with no detail says its reason could not be read", async () => {
  const run = await runOperation(
    port(() => Promise.reject(rejection("unknown"))),
    () => Promise.resolve(refused(null)),
    () => true,
  );
  expect(runNotice(t, run)).toMatchObject({
    tone: "warning",
    words: "workspace.modelo.outcome.refused_unread",
  });
});

test("a refused submission whose detail read is refused says its reason could not be read", async () => {
  let observed = 0;
  const run = await runOperation(
    port(() => {
      observed += 1;
      return Promise.reject(rejection("unavailable"));
    }),
    () => Promise.reject(rejection("refused", "op-1")),
    () => true,
  );
  expect(observed).toBe(1);
  expect(runNotice(t, run)).toMatchObject({
    words: "workspace.modelo.outcome.refused_unread",
  });
});

test("a refusal whose served words were read shows them as served", async () => {
  const words = "Classify this movement before calculating.";
  const run = await runOperation(
    port(() => Promise.reject(rejection("unknown"))),
    () =>
      Promise.resolve(
        refused({
          detail_version: 1,
          kind: "registered_error",
          error_code: "REFUSED_MODELO_LEDGER_PREFLIGHT_BLOCKED",
          message_key: null,
          context: [],
          context_entries_omitted: 0,
          precondition_verdict_json: null,
          refusal_words: words,
          refusal_words_language: "en",
        }),
      ),
    () => true,
  );
  expect(runNotice(t, run)).toMatchObject({ words });
});
