import { expect, type Page, test } from "@playwright/test";
import { label } from "../support/strings";
import { openDeclaration, tab } from "../support/scenarioModelo";
import {
  applyButton,
  review,
  stage,
  TYPED_06,
} from "../support/scenarioModeloWrites";

// How long a refusal the backend served stands, what it offers, and what the
// summary counts beside it. Every sentence and door word below is fixture
// text standing in for what the backend serves; the window composes none of
// it.

declare global {
  interface Window {
    __refusalStanding?: { calculations: number };
  }
}

const REFUSED_WORDS =
  "Fixture: this quarter reads amounts from an earlier quarter not yet filed.";
const FILE_FIRST = "Fixture: file the earlier quarter first";
const STATE_IT = "Fixture: state the earlier quarter's amount yourself";

/** A verdict with its primary way out and the further ones, as served. */
function verdict(fields: Record<string, unknown>) {
  return JSON.stringify({
    failed_condition_id: "fixture.prior_filing.condition",
    evidence: [
      {
        condition_id: "fixture.prior_filing.condition",
        evidence_id: "fixture.prior_filing.observation",
        provenance: "persisted_state",
        values: { period: "1T" },
      },
    ],
    no_recovery_outcome: null,
    no_recovery_words: null,
    ...fields,
  });
}

/** A calculation refused because an earlier period is not filed, with the
 * door to that period's work and, after it, stating its figure on this
 * form. */
const refusedCalculation = {
  kind: "refused",
  operation_id: "fixture-prior-period-refused",
  revision: 2,
  reason: "REFUSED_FIXTURE_PRIOR_PERIOD",
  detail: {
    detail_version: 1,
    kind: "registered_error",
    error_code: "REFUSED_FIXTURE_PRIOR_PERIOD",
    message_key: null,
    context: [],
    context_entries_omitted: 0,
    refusal_words: REFUSED_WORDS,
    refusal_words_language: "en",
    precondition_verdict_json: verdict({
      action: { action_id: "fixture.work.file" },
      argument_bindings: [],
      missing_argument_names: [],
      conditionality: "immediate",
      target_operation_ids: ["modelo.work.file"],
      action_words: FILE_FIRST,
      action_words_language: "en",
      alternative_actions: [
        {
          action: { action_id: "fixture.work.attest_prior_value" },
          argument_bindings: [
            {
              argument_name: "binding_id",
              status: "resolved",
              value: "fixture-binding",
              source: "operator_action.verdict_context",
              source_key: "binding_id",
              source_evidence_id: null,
            },
            {
              argument_name: "value",
              status: "missing",
              value: null,
              source: null,
              source_key: null,
              source_evidence_id: null,
            },
          ],
          missing_argument_names: ["value"],
          conditionality: "requires_arguments",
          target_operation_ids: [
            "modelo.edit.apply",
            "modelo.edit.preflight",
            "modelo.work.form",
          ],
          action_words: STATE_IT,
          action_words_language: "en",
        },
      ],
    }),
  },
};

/** Adds to every read a line of the check that calculates the declaration
 * again, and refuses every calculation as `refusedCalculation`. */
async function refuseCalculations(target: Page) {
  await target.addInitScript((refused) => {
    window.__refusalStanding = { calculations: 0 };
    const wrap = (port: NonNullable<Window["__fixtureModelo"]>) => {
      const form = port.form;
      port.form = async (...args) => {
        const read = await form(...args);
        return {
          ...read,
          issue_lines: [
            {
              level: "blocks",
              message: "Fixture: calculate this declaration again.",
              action: "Fixture: calculate it again.",
              recalculates: true,
              box: null,
              where: null,
              detail: null,
              technical: "Fixture technical details",
              address: null,
              in_records: false,
              surface: null,
              compared_surface: null,
              from_calculation: false,
              finding_id: null,
              resolution_answer: null,
              answer_lead_words: null,
              answer_lead_words_language: null,
              invoice_id: null,
            } as (typeof read.issue_lines)[number],
            ...read.issue_lines,
          ],
        };
      };
      const submit = port.submit;
      port.submit = async (...args) => {
        if (args[0] !== "modelo.work.calculate") return submit(...args);
        window.__refusalStanding!.calculations += 1;
        return refused as never;
      };
    };
    let current: Window["__fixtureModelo"];
    Object.defineProperty(window, "__fixtureModelo", {
      configurable: true,
      get: () => current,
      set: (port: Window["__fixtureModelo"]) => {
        if (port && port !== current) wrap(port);
        current = port;
      },
    });
  }, refusedCalculation);
}

/** Asks for the calculation from the check's line, and waits for its
 * refusal. */
async function calculateAndRefuse(target: Page) {
  await tab(target, "workspace.modelo.step.review").click();
  await target
    .getByRole("button", {
      name: label("workspace.modelo.next_button.recalculate"),
    })
    .first()
    .click();
  await expect
    .poll(() => target.evaluate(() => window.__refusalStanding!.calculations))
    .toBe(1);
}

/** Serves every read of the form with `patch` laid over its facts, and its
 * counts over the served counts, from the first read on. */
async function servedForm(
  target: Page,
  patch: { counts?: Record<string, number> } & Record<string, unknown>,
) {
  await target.addInitScript((patch) => {
    const wrap = (port: NonNullable<Window["__fixtureModelo"]>) => {
      const form = port.form;
      port.form = async (...args) => {
        const read = await form(...args);
        const facts = read.form.form;
        return {
          ...read,
          form: {
            ...read.form,
            form: {
              ...facts,
              ...patch,
              counts: { ...facts.counts, ...patch.counts },
            },
          },
        };
      };
    };
    let current: Window["__fixtureModelo"];
    Object.defineProperty(window, "__fixtureModelo", {
      configurable: true,
      get: () => current,
      set: (port: Window["__fixtureModelo"]) => {
        if (port && port !== current) wrap(port);
        current = port;
      },
    });
  }, patch);
}

// The workspace says what the last operation came to politely, as a status.
const banner = (target: Page) =>
  target.getByRole("status").filter({ hasText: REFUSED_WORDS });

test("a calculation refusal offers stating the earlier figure on the form, as served", async ({
  page: target,
}) => {
  await refuseCalculations(target);
  await openDeclaration(target, "130", { shape: "edit" });
  await calculateAndRefuse(target);
  const notice = banner(target);
  await expect(notice).toBeVisible();
  const state = notice.getByRole("button", { name: STATE_IT, exact: true });
  await expect(state).toBeEnabled();
  await state.click();
  await expect(tab(target, "desktop.modelo.view.form")).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

test("a calculation refusal stops standing once an apply calculates the declaration again", async ({
  page: target,
}) => {
  await refuseCalculations(target);
  await openDeclaration(target, "130", { shape: "edit" });
  await calculateAndRefuse(target);
  await expect(banner(target)).toBeVisible();
  // Reading the declaration again after the refusal keeps it: nothing was
  // calculated since.
  await tab(target, "desktop.modelo.view.form").click();
  await expect(banner(target)).toBeVisible();
  await stage(target, "06", TYPED_06);
  const dialog = await review(target);
  await applyButton(dialog).click();
  await expect(
    dialog.getByText(label("workspace.modelo.operation.done")),
  ).toBeVisible();
  await expect(banner(target)).toHaveCount(0);
});

/** An apply refused with the error detail the backend served for it: its
 * sentence and the way out to the declaration's IVA balance. */
const refusedApply = {
  kind: "refused",
  operation_id: "fixture-wallet-apply",
  revision: 2,
  reason: "REFUSED_FIXTURE_WALLET",
  detail: {
    detail_version: 1,
    kind: "registered_error",
    error_code: "REFUSED_FIXTURE_WALLET",
    message_key: null,
    context: [],
    context_entries_omitted: 0,
    refusal_words: "Fixture: the IVA balance needs your decision first.",
    refusal_words_language: "en",
    precondition_verdict_json: verdict({
      action: { action_id: "fixture.iva_wallet.seed" },
      argument_bindings: [],
      missing_argument_names: [],
      conditionality: "immediate",
      target_operation_ids: ["modelo.iva-wallet.seed"],
      action_words: "Fixture: record the opening balance",
      action_words_language: "en",
      alternative_actions: [],
    }),
  },
};

test("an apply refusal shows its served sentence and opens its way out to the IVA balance", async ({
  page: target,
}) => {
  // The declaration is served as one that keeps an IVA balance, as a Modelo
  // 303 does, so the way out has a view to open.
  await servedForm(target, { offers_iva_wallet: true });
  await openDeclaration(target, "130", { shape: "edit" });
  await target.evaluate((outcome) => {
    const port = window.__fixtureModelo!;
    const edit = port.edit.bind(port);
    port.edit = (async (
      definition: Parameters<typeof port.edit>[0],
      body: Parameters<typeof port.edit>[1],
    ) =>
      definition === "modelo.edit.apply"
        ? outcome
        : edit(definition, body)) as typeof port.edit;
  }, refusedApply);
  await stage(target, "06", TYPED_06);
  const dialog = await review(target);
  await applyButton(dialog).click();
  const notice = dialog
    .getByRole("alert")
    .filter({ hasText: refusedApply.detail.refusal_words });
  await expect(notice).toBeVisible();
  await expect(notice).not.toContainText(
    label("workspace.modelo.operation.not_done"),
  );
  const way = notice.getByRole("button", {
    name: "Fixture: record the opening balance",
  });
  await expect(way).toBeEnabled();
  await expect(way).not.toHaveAttribute("aria-disabled", "true");
  await way.click();
  await expect(dialog).toHaveCount(0);
  await expect(tab(target, "desktop.modelo.view.iva_wallet")).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

test("the summary counts what needs the filer and what could not be calculated as the boxes do", async ({
  page: target,
}) => {
  // The served tallies disagree on purpose: the summary shows the ones the
  // boxes and the outline mark.
  await servedForm(target, {
    counts: {
      needs_input: 0,
      default_to_confirm: 0,
      blocked: 0,
      needs_you: 7,
      could_not_calculate: 3,
    },
  });
  await openDeclaration(target, "130", { shape: "edit" });
  // On this window the details wait closed until they are asked for.
  await target
    .locator(".declarations-workspace [data-pane-toggle=details]")
    .click();
  const summary = target
    .locator("dl")
    .filter({ hasText: label("workspace.modelo.summary.needs_you") });
  const count = (key: string) =>
    summary
      .getByText(label(key), { exact: true })
      .locator("xpath=following-sibling::dd[1]");
  await expect(count("workspace.modelo.summary.needs_you")).toHaveText("7");
  await expect(count("workspace.modelo.summary.of_which_failed")).toHaveText(
    "3",
  );
});
