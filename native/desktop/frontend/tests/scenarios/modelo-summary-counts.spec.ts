import { expect, type Page, test } from "@playwright/test";
import { label } from "../support/strings";
import { openDeclaration } from "../support/scenarioModelo";

// The side summary reads the boxes the calculation could not produce as part
// of what needs the filer, as the read model counts them, never as a count
// beside it. The counts below are fixture data standing in for what the
// backend serves.

/** Serves every read of the form with `counts` over the form's counts. */
async function servedCounts(target: Page, counts: Record<string, number>) {
  await target.addInitScript((counts) => {
    const wrap = (port: NonNullable<Window["__fixtureModelo"]>) => {
      const form = port.form;
      port.form = async (...args) => {
        const read = await form(...args);
        const facts = read.form.form;
        return {
          ...read,
          form: {
            ...read.form,
            form: { ...facts, counts: { ...facts.counts, ...counts } },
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
  }, counts);
}

test("the summary reads the boxes that could not be calculated as part of those that need the filer", async ({
  page: target,
}) => {
  await servedCounts(target, { needs_you: 5, could_not_calculate: 3 });
  await openDeclaration(target, "130", { shape: "edit" });
  // On this window the details wait closed until they are asked for.
  await target
    .locator(".declarations-workspace [data-pane-toggle=details]")
    .click();
  const needs = target.locator(
    '[data-summary-count="workspace.modelo.summary.needs_you"]',
  );
  const failed = target.locator(
    '[data-summary-count="workspace.modelo.summary.of_which_failed"]',
  );
  await expect(needs).toHaveText(label("workspace.modelo.summary.needs_you"));
  await expect(failed).toHaveText(
    label("workspace.modelo.summary.of_which_failed"),
  );
  await expect(needs.locator("xpath=following-sibling::dd[1]")).toHaveText("5");
  await expect(failed.locator("xpath=following-sibling::dd[1]")).toHaveText(
    "3",
  );
  await expect(
    target.getByText(label("workspace.modelo.summary.blocked"), {
      exact: true,
    }),
  ).toHaveCount(0);
});
