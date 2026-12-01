import { expect, type Page, test } from "@playwright/test";
import { label } from "../support/strings";
import { openDeclaration } from "../support/scenarioModelo";

// While the served form says the declaration's calculation waits for a day
// it names, the header shows the step held with that reason before anything
// is pressed, and no calculation is sent. The sentence below is fixture text
// standing in for what the backend serves.

declare global {
  interface Window {
    __calculationHold?: { calculations: number };
  }
}

const HOLD_WORDS =
  "Fixture: you can work this out from the day the period ends.";

/** Serves every read of the form with `patch` over the envelope, and counts
 * the calculations asked. */
async function served(target: Page, patch: Record<string, unknown>) {
  await target.addInitScript(
    ({ patch }) => {
      window.__calculationHold = { calculations: 0 };
      const wrap = (port: NonNullable<Window["__fixtureModelo"]>) => {
        const form = port.form;
        port.form = async (...args) => ({ ...(await form(...args)), ...patch });
        const submit = port.submit;
        port.submit = async (...args) => {
          if (args[0] === "modelo.work.calculate")
            window.__calculationHold!.calculations += 1;
          return submit(...args);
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
    },
    { patch },
  );
}

const header = (target: Page) =>
  target.locator(".declarations-workspace").locator("header").first();

const calculating = {
  next_step: {
    action: "calculate",
    count: 0,
    findings_lead: false,
    recorded_at: null,
    file_created_at: null,
    receipt_to_add: false,
  },
  recalculation: null,
  asks_m303_evidence: true,
  asks_modelo_390: true,
};

test("a held calculation is shown held with its served reason before it is pressed", async ({
  page: target,
}) => {
  await served(target, {
    ...calculating,
    modelo_390_hold: { reason: "period_open", words: HOLD_WORDS },
  });
  await openDeclaration(target, "303");
  const step = header(target).getByRole("button", {
    name: label("workspace.modelo.next_button.calculate"),
  });
  await expect(step).toBeDisabled();
  await expect(header(target).locator("[data-calculation-hold]")).toHaveText(
    HOLD_WORDS,
  );
  expect(
    await target.evaluate(() => window.__calculationHold!.calculations),
  ).toBe(0);
});

test("without a served hold the calculation step is offered", async ({
  page: target,
}) => {
  await served(target, { ...calculating, modelo_390_hold: null });
  await openDeclaration(target, "303");
  await expect(
    header(target).getByRole("button", {
      name: label("workspace.modelo.next_button.calculate"),
    }),
  ).toBeEnabled();
  await expect(header(target).locator("[data-calculation-hold]")).toHaveCount(
    0,
  );
});
