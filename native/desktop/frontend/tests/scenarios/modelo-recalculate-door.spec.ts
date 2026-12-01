import { expect, type Page, test } from "@playwright/test";
import { label } from "../support/strings";
import { openDeclaration } from "../support/scenarioModelo";

// Working a declaration out again is a door the header offers whenever the
// read model serves it beside the next step, so a ledger correction or an
// update has a way back into the figures; the window offers it only as
// served. Every sentence below is fixture text standing in for what the
// backend serves.

declare global {
  interface Window {
    __recalculateDoor?: { calculations: number; checks: number };
  }
}

const OFFER_WORDS = "Fixture: work it out again with your current records.";

/** Serves every read of the form with `patch` over the envelope and
 * `counts` over the form's counts, and counts the calculations and checks asked. */
async function served(
  target: Page,
  patch: Record<string, unknown>,
  counts: Record<string, number> = {},
) {
  await target.addInitScript(
    ({ patch, counts }) => {
      window.__recalculateDoor = { calculations: 0, checks: 0 };
      const wrap = (port: NonNullable<Window["__fixtureModelo"]>) => {
        const form = port.form;
        port.form = async (...args) => {
          const read = await form(...args);
          const facts = read.form.form;
          return {
            ...read,
            ...patch,
            form: {
              ...read.form,
              form: { ...facts, counts: { ...facts.counts, ...counts } },
            },
          };
        };
        const submit = port.submit;
        port.submit = async (...args) => {
          if (args[0] === "modelo.work.calculate")
            window.__recalculateDoor!.calculations += 1;
          if (args[0] === "modelo.work.verify")
            window.__recalculateDoor!.checks += 1;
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
    { patch, counts },
  );
}

const CHECK_WORDS = "Fixture: check the current calculation again.";

const door = (target: Page) =>
  target
    .locator(".declarations-workspace")
    .locator("header")
    .first()
    .locator("[data-header-recalculate]");

test("the header offers working the declaration out again as served, and runs the calculation", async ({
  page: target,
}) => {
  await served(target, {
    recalculation: { action: "recalculate", words: OFFER_WORDS },
  });
  await openDeclaration(target, "130", { shape: "edit" });
  const offered = door(target);
  await expect(offered).toBeVisible();
  await expect(offered).toHaveAttribute("title", OFFER_WORDS);
  await expect(offered).toHaveText(
    label("workspace.modelo.next_button.recalculate"),
  );
  await offered.click();
  await expect
    .poll(() => target.evaluate(() => window.__recalculateDoor!.calculations))
    .toBe(1);
});

test("the header offers no extra calculation when none is served", async ({
  page: target,
}) => {
  await served(target, { recalculation: null });
  await openDeclaration(target, "130", { shape: "edit" });
  await expect(
    target.locator(".declarations-workspace").locator("header").first(),
  ).toBeVisible();
  await expect(door(target)).toHaveCount(0);
});

const checkDoor = (target: Page) =>
  target
    .locator(".declarations-workspace")
    .locator("header")
    .first()
    .locator("[data-header-reverify]");

test("the header offers checking the declaration again as served, and runs the check", async ({
  page: target,
}) => {
  await served(target, {
    recalculation: { action: "recalculate", words: OFFER_WORDS },
    reverification: { words: CHECK_WORDS },
  });
  await openDeclaration(target, "130", { shape: "edit" });
  // Both doors stand side by side.
  await expect(door(target)).toBeVisible();
  const offered = checkDoor(target);
  await expect(offered).toBeVisible();
  await expect(offered).toHaveAttribute("title", CHECK_WORDS);
  await expect(offered).toHaveText(
    label("workspace.modelo.next_button.verify_again"),
  );
  await offered.click();
  await expect
    .poll(() => target.evaluate(() => window.__recalculateDoor!.checks))
    .toBe(1);
});

test("the header offers no check again when none is served", async ({
  page: target,
}) => {
  await served(target, { recalculation: null, reverification: null });
  await openDeclaration(target, "130", { shape: "edit" });
  await expect(
    target.locator(".declarations-workspace").locator("header").first(),
  ).toBeVisible();
  await expect(checkDoor(target)).toHaveCount(0);
});
