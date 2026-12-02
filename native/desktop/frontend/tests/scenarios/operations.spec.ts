import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { buildPath } from "../../../scripts/build-paths.mjs";
import type { NavigationRegister } from "../../src/shell/navigation/register";
import { moreViewsButton, openRailView } from "../support/railViews";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import { agentTurns, ask, settled } from "../support/agent";
import { windowToast } from "../support/toast";
import { open, startFromDocs } from "../support/scenarioShell";

// Operations is a page of the first pane that lists the runs of the signed-in
// profile's operation journal and draws what the read served and nothing
// else. It reads when it opens and when the person asks, and each standing is
// kept apart. It never runs, retries or cancels anything.

test.beforeEach(async ({ page: target }) => {
  await startFromDocs(target);
});

const railButton = moreViewsButton;
const operationsPage = (target: Page) => target.locator(".operations-page");
const runs = (target: Page) =>
  operationsPage(target).locator("[data-operation-run]");
const run = (target: Page, id: string) =>
  operationsPage(target).locator(`[data-operation-run="${id}"]`);
const reads = (target: Page) =>
  target.evaluate(
    () =>
      (window.__scenarioHostCalls ?? []).filter((call) =>
        call.startsWith("operations "),
      ).length,
  );
const wait = (target: Page, ms: number) =>
  target.evaluate(
    (delay) => new Promise((resolve) => window.setTimeout(resolve, delay)),
    ms,
  );

test("the page opens from the rail, reads once, and lists the runs newest first", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  await expect(railButton(target)).toHaveAttribute("aria-pressed", "true");
  await expect(target.locator("#tab-docs")).toHaveText(
    label("desktop.operations.title"),
  );
  const page = operationsPage(target);
  await expect(page).toBeVisible();
  await expect(page).toBeFocused();
  await expect(page.locator("[data-operations-orientation]")).toHaveText(
    label("desktop.operations.orientation"),
  );
  // One page of 25 of the 30 runs, in the order the product served them.
  await expect(runs(target)).toHaveCount(25);
  await expect(runs(target).first()).toHaveAttribute(
    "data-operation-run",
    "synthetic-run-00",
  );
  await expect(runs(target).nth(1)).toHaveAttribute(
    "data-operation-run",
    "synthetic-run-01",
  );
  await expect(page.locator("[data-operations-count]")).toHaveText(
    label("desktop.operations.count", { shown: 25, total: 30 }),
  );
  await expect(
    target.evaluate(() => window.__scenarioHostCalls ?? []),
  ).resolves.toContain("operations 25 - en");
  // Nothing polls.
  await wait(target, 600);
  expect(await reads(target)).toBe(1);
});

test("a run is named by the words the product served, with generic words for its states", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  const succeeded = run(target, "synthetic-run-02");
  await expect(succeeded.locator("[data-operation-name]")).toHaveText(
    "Synthetic run 2",
  );
  await expect(succeeded.locator("[data-operation-description]")).toHaveText(
    "An invented run, number 2.",
  );
  // A run of an operation the product no longer words says so, not its id.
  const unnamed = run(target, "synthetic-run-08");
  await expect(unnamed.locator("[data-operation-name]")).toHaveText(
    label("desktop.operations.unnamed"),
  );
  await expect(unnamed.locator("[data-operation-description]")).toHaveCount(0);
  await expect(succeeded.locator("[data-operation-lifecycle]")).toHaveText(
    label("desktop.operations.lifecycle.terminal"),
  );
  await expect(succeeded.locator("[data-operation-effect]")).toHaveText(
    `${label("desktop.operations.field_effect")}: ${label("desktop.operations.effect.updated")}`,
  );
  const receipt = succeeded.locator("[data-operation-receipt]");
  await expect(receipt).toHaveAttribute("data-operation-receipt", "succeeded");
  await expect(receipt).toContainText(
    `${label("desktop.operations.field_outcome")}: ${label("desktop.operations.outcome.succeeded")}`,
  );
  await expect(receipt).toContainText(
    label("desktop.operations.result_stored"),
  );
  // A refused and a failed run keep their own outcome, reference and code.
  const refused = run(target, "synthetic-run-04");
  await expect(refused.locator("[data-operation-refusal]")).toHaveText(
    label("desktop.operations.refusal_ref", { ref: "synthetic-refusal-ref" }),
  );
  await expect(refused.locator("[data-operation-receipt]")).toContainText(
    label("desktop.operations.outcome.refused"),
  );
  const failed = run(target, "synthetic-run-03");
  await expect(failed.locator("[data-operation-error]")).toHaveText(
    label("desktop.operations.error_code", { code: "SYNTHETIC_FAILURE" }),
  );
  await expect(failed.locator("[data-operation-receipt]")).toContainText(
    label("desktop.operations.result_not_stored"),
  );
});

test("a settling run and an unknown effect are said as such, and a run still going has no receipt", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  const settling = run(target, "synthetic-run-00");
  await expect(settling).toHaveAttribute("data-lifecycle", "settling");
  await expect(settling).toHaveAttribute("data-effect", "unknown");
  await expect(settling.locator("[data-operation-lifecycle]")).toHaveText(
    label("desktop.operations.lifecycle.settling"),
  );
  await expect(settling.locator("[data-operation-effect]")).toHaveText(
    `${label("desktop.operations.field_effect")}: ${label("desktop.operations.effect.unknown")}`,
  );
  await expect(settling.locator("[data-operation-receipt]")).toHaveCount(0);
  // An unknown effect after a time-out is not folded into a failure or a success.
  const timedOut = run(target, "synthetic-run-05");
  await expect(timedOut.locator("[data-operation-effect]")).toContainText(
    label("desktop.operations.effect.unknown"),
  );
  await expect(timedOut.locator("[data-operation-receipt]")).toContainText(
    label("desktop.operations.outcome.timed_out"),
  );
  const running = run(target, "synthetic-run-01");
  await expect(running.locator("[data-operation-lifecycle]")).toHaveText(
    label("desktop.operations.lifecycle.running"),
  );
  await expect(running.locator("[data-operation-receipt]")).toHaveCount(0);
  const cancelling = run(target, "synthetic-run-06");
  await expect(cancelling.locator("[data-operation-cancellation]")).toHaveText(
    label("desktop.operations.cancellation_requested"),
  );
});

test("a run's page is the register's label and opens the page as a link does", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  const link = run(target, "synthetic-run-02").locator(
    '[data-operation-page="ledger"]',
  );
  await expect(link).toHaveText(label("navigation.view.ledger.label"));
  await link.click();
  await expect(target.locator(".ledger-page")).toBeVisible();
  await expect(operationsPage(target)).toHaveCount(0);
});

// The register the build projected, read here rather than copied, so the
// page the window does not draw is the one the register retired.
const register = JSON.parse(
  readFileSync(
    resolve(buildPath("desktop_frontend_generated"), "navigation.json"),
    "utf8",
  ),
) as NavigationRegister;

test("a page the window no longer draws is said to be gone, never shown by its id, and cannot be opened", async ({
  page: target,
}) => {
  const retired = register.retired[0];
  expect(retired).toBeDefined();
  expect(register.elements.map((element) => element.id)).not.toContain(retired);
  await seedLayout(target);
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  const undrawn = run(target, "synthetic-run-08");
  await expect(undrawn.locator("[data-operation-page-retired]")).toHaveText(
    label("desktop.operations.page_retired"),
  );
  await expect(undrawn).not.toContainText(retired ?? "");
  await expect(undrawn.locator("[data-operation-page]")).toHaveCount(0);
  // Its only control copies its reference; nothing opens the page.
  await expect(undrawn.getByRole("button")).toHaveText([
    label("desktop.operations.copy_reference"),
  ]);
  // A run with no page says nothing of one.
  await expect(
    run(target, "synthetic-run-07").locator("[data-operation-page]"),
  ).toHaveCount(0);
});

test("more runs are read only when asked, after the continuation the page served", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  await expect(runs(target)).toHaveCount(25);
  expect(await reads(target)).toBe(1);
  await operationsPage(target)
    .getByRole("button", { name: label("desktop.operations.show_more") })
    .click();
  await expect(runs(target)).toHaveCount(30);
  await expect(
    target.evaluate(() => window.__scenarioHostCalls ?? []),
  ).resolves.toContain("operations 25 synthetic-run-24 en");
  await expect(
    operationsPage(target).locator("[data-operations-count]"),
  ).toHaveText(label("desktop.operations.count", { shown: 30, total: 30 }));
  // The last page serves no continuation, so there is nothing more to ask.
  await expect(
    operationsPage(target).getByRole("button", {
      name: label("desktop.operations.show_more"),
    }),
  ).toHaveCount(0);
  expect(await reads(target)).toBe(2);
});

test("a request for more that fails says so by its code and leaves the list standing", async ({
  page: target,
}) => {
  await seedLayout(target);
  await target.addInitScript(() => {
    window.__scenarioOperationsMoreRefused = true;
  });
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  await operationsPage(target)
    .getByRole("button", { name: label("desktop.operations.show_more") })
    .click();
  const failed = operationsPage(target).locator(
    "[data-operations-more-failed]",
  );
  await expect(failed).toHaveAttribute(
    "data-operations-more-failed",
    "timed_out",
  );
  await expect(failed).toContainText(
    label("desktop.operations.more_failed", { code: "timed_out" }),
  );
  await expect(runs(target)).toHaveCount(25);
  expect(await reads(target)).toBe(2);
  // Left alone it is not asked again; asked again once the host answers, it lists the rest.
  await wait(target, 600);
  expect(await reads(target)).toBe(2);
  await target.evaluate(() => {
    window.__scenarioOperationsMoreRefused = false;
  });
  await operationsPage(target)
    .getByRole("button", { name: label("desktop.operations.read_again") })
    .click();
  await expect(runs(target)).toHaveCount(30);
});

test("a history with no runs says so, and is not the standing of a read that failed", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "empty");
  await openRailView(target, "desktop.operations.title");
  const page = operationsPage(target);
  await expect(page.locator("[data-operations-empty]")).toHaveText(
    label("desktop.operations.empty"),
  );
  await expect(page.locator("[data-operations-failed]")).toHaveCount(0);
  await expect(runs(target)).toHaveCount(0);
  await expect(page.locator("[data-operations-unreadable]")).toHaveCount(0);
});

test("a read in flight is told apart from the others", async ({
  page: target,
}) => {
  await seedLayout(target);
  await target.addInitScript(() => {
    window.__scenarioOperationsHeld = true;
  });
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  const page = operationsPage(target);
  await expect(page.getByRole("status")).toHaveText(
    label("desktop.operations.loading"),
  );
  await expect(page.locator("[data-operations-empty]")).toHaveCount(0);
  await expect(runs(target)).toHaveCount(0);
  await target.evaluate(() => {
    window.__scenarioOperationsHeld = false;
  });
  await expect(runs(target)).toHaveCount(25);
});

test("a read that fails says so with its code, is never drawn as no runs and is read again only on request", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "views-refused");
  await openRailView(target, "desktop.operations.title");
  const failed = operationsPage(target).locator("[data-operations-failed]");
  await expect(failed).toHaveAttribute("data-operations-failed", "timed_out");
  await expect(failed).toHaveText(
    label("desktop.operations.failed", { code: "timed_out" }),
  );
  await expect(
    operationsPage(target).locator("[data-operations-empty]"),
  ).toHaveCount(0);
  expect(await reads(target)).toBe(1);
  await wait(target, 600);
  expect(await reads(target)).toBe(1);
});

test("a read that fails is read again on request and then shows the runs", async ({
  page: target,
}) => {
  await seedLayout(target);
  await target.addInitScript(() => {
    window.__scenarioOperationsRefused = true;
  });
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  await expect(
    operationsPage(target).locator("[data-operations-failed]"),
  ).toBeVisible();
  await target.evaluate(() => {
    window.__scenarioOperationsRefused = false;
  });
  await operationsPage(target)
    .getByRole("button", { name: label("desktop.operations.read_again") })
    .click();
  await expect(runs(target)).toHaveCount(25);
  expect(await reads(target)).toBe(2);
});

test("records the journal could not read or attribute are counted and never hidden", async ({
  page: target,
}) => {
  await seedLayout(target);
  await target.addInitScript(() => {
    window.__scenarioOperationsDamaged = true;
  });
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  const page = operationsPage(target);
  await expect(page.locator("[data-operations-unreadable]")).toHaveText(
    label("desktop.operations.unreadable", { count: 2 }),
  );
  await expect(page.locator("[data-operations-unverifiable]")).toHaveText(
    label("desktop.operations.unverifiable", { count: 1 }),
  );
  await expect(runs(target)).toHaveCount(25);
});

test("a run with a value the window has no word for refuses the read", async ({
  page: target,
}) => {
  await seedLayout(target);
  await target.addInitScript(() => {
    window.__scenarioOperationsUnrecognised = true;
  });
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  await expect(
    operationsPage(target).locator("[data-operations-failed]"),
  ).toHaveAttribute("data-operations-failed", "unavailable");
  await expect(runs(target)).toHaveCount(0);
});

test("refresh reads the history again, and only when asked", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  await expect(runs(target)).toHaveCount(25);
  expect(await reads(target)).toBe(1);
  await operationsPage(target)
    .getByRole("button", { name: label("desktop.operations.refresh") })
    .click();
  await expect.poll(() => reads(target)).toBe(2);
  await expect(runs(target)).toHaveCount(25);
});

test("the palette opens Operations by its label", async ({ page: target }) => {
  await seedLayout(target);
  await open(target, "signed-in");
  await target.keyboard.press("ControlOrMeta+Shift+KeyK");
  const input = target
    .locator(".palette")
    .getByRole("combobox", { name: label("desktop.palette.label") });
  await expect(input).toBeFocused();
  await input.fill(label("navigation.view.operations.label"));
  await target
    .locator(".palette")
    .getByRole("option")
    .filter({
      has: target.locator(".palette-title", {
        hasText: new RegExp(`^${label("navigation.view.operations.label")}$`),
      }),
    })
    .click();
  await expect(operationsPage(target)).toBeVisible();
  await expect(operationsPage(target)).toBeFocused();
});

test("an agent link to Operations opens it with the keyboard on it and no notice", async ({
  page: target,
}) => {
  await target.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await ask(target, "Respóndeme con enlaces");
  await settled(target);
  await agentTurns(target)
    .getByRole("link", { name: "las operaciones", exact: true })
    .click();
  const page = operationsPage(target);
  await expect(page).toBeVisible();
  await expect(page).toBeFocused();
  await expect(windowToast(target)).toHaveText("");
});

test("signing out drops the history and asks for a sign-in, reading nothing more", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  await expect(runs(target)).toHaveCount(25);
  await target.keyboard.press("ControlOrMeta+k");
  await target
    .locator(".palette")
    .getByRole("combobox", { name: label("desktop.palette.label") })
    .fill(label("desktop.account.sign_out"));
  await target.keyboard.press("Enter");
  const page = operationsPage(target);
  await expect(page).toContainText(label("desktop.operations.signed_out"));
  await expect(runs(target)).toHaveCount(0);
  await expect(page.locator("[data-operations-orientation]")).toHaveCount(0);
  expect(await reads(target)).toBe(1);
});

test("no run shows an operation id, and the runs are named again in the language the window turns to", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  const page = operationsPage(target);
  await expect(runs(target)).toHaveCount(25);
  // No run's identity is drawn: it is only put on the clipboard when asked.
  expect(await page.innerText()).not.toContain("synthetic-run-");
  const copy = run(target, "synthetic-run-03").locator("[data-operation-copy]");
  await expect(copy).toHaveText(label("desktop.operations.copy_reference"));
  await copy.click();
  await expect(copy).toHaveText(label("desktop.operations.reference_copied"));
  await expect(
    target.evaluate(() => window.__scenarioHostCalls ?? []),
  ).resolves.toContain(
    `writeClipboard ${"synthetic-run-03".length} characters`,
  );
  expect(await page.innerText()).not.toContain("synthetic-run-");
  // Every served identity is dotted, and none reaches the page.
  const dotted = /\b[a-z][a-z_-]*(\.[a-z0-9_-]+)+\b/;
  expect(await page.innerText()).not.toMatch(dotted);
  for (const id of [
    "ledger.add",
    "overview.status",
    "ledger.classify.bulk",
    "modelo.export",
    "synthetic.installation.status",
  ])
    await expect(page).not.toContainText(id);
  await target.evaluate(() =>
    window.__scenarioLanguage!.publish({
      language: "es",
      persisted: true,
      profile: "Demo profile",
      revision: 10,
    }),
  );
  await expect(
    run(target, "synthetic-run-02").locator("[data-operation-name]"),
  ).toHaveText("Ejecución sintética 2");
  await expect(
    run(target, "synthetic-run-08").locator("[data-operation-name]"),
  ).toHaveText(label("desktop.operations.unnamed", {}, "es"));
  await expect(
    target.evaluate(() => window.__scenarioHostCalls ?? []),
  ).resolves.toContain("operations 25 - es");
  expect(await page.innerText()).not.toMatch(dotted);
});

// The calendar day, in the window's own time, `days` before the synthetic
// history's newest run; the oldest run started forty days before it.
const dayBefore = (days: number) => {
  const date = new Date(1795089600000 - days * 24 * 60 * 60_000);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
};

test("a filter the product applies reaches a run past the first page, by page, outcome or start", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  await openRailView(target, "desktop.operations.title");
  const page = operationsPage(target);
  await expect(runs(target)).toHaveCount(25);
  // The oldest run is not among the first 25.
  await expect(run(target, "synthetic-run-29")).toHaveCount(0);
  const filter = page.getByRole("group", {
    name: label("desktop.operations.filter.label"),
  });
  const calls = () => target.evaluate(() => window.__scenarioHostCalls ?? []);

  // By the page it shows on: the pages offered are the ones the product served.
  const pageChoice = filter.locator("select[data-operations-filter-page]");
  await expect(pageChoice.locator("option")).toContainText([
    label("desktop.operations.filter.page_any"),
  ]);
  await pageChoice.selectOption({
    label: label("navigation.view.calendar.label"),
  });
  await expect(runs(target)).toHaveCount(1);
  await expect(run(target, "synthetic-run-29")).toBeVisible();
  await expect(page.locator("[data-operations-count]")).toHaveText(
    label("desktop.operations.count", { shown: 1, total: 1 }),
  );
  await expect(calls()).resolves.toContain(
    'operations filter {"page":"calendar"}',
  );
  await filter
    .getByRole("button", {
      name: label("desktop.operations.filter.clear"),
    })
    .click();
  await expect(runs(target)).toHaveCount(25);

  // By how it settled.
  await filter
    .locator("select[data-operations-filter-outcome]")
    .selectOption({ label: label("desktop.operations.outcome.interrupted") });
  await expect(runs(target)).toHaveCount(1);
  await expect(run(target, "synthetic-run-29")).toBeVisible();
  await filter
    .getByRole("button", {
      name: label("desktop.operations.filter.clear"),
    })
    .click();
  await expect(runs(target)).toHaveCount(25);

  // By when it started: only the oldest started before the last twenty days.
  await filter.locator("input[data-operations-filter-to]").fill(dayBefore(20));
  await expect(runs(target)).toHaveCount(1);
  await expect(run(target, "synthetic-run-29")).toBeVisible();
  await expect(calls()).resolves.toContainEqual(
    expect.stringContaining('operations filter {"started_before":'),
  );
  // Narrowed until nothing is left, it says the filter keeps nothing, not
  // that the profile has no runs.
  await filter
    .locator("select[data-operations-filter-outcome]")
    .selectOption({ label: label("desktop.operations.outcome.cancelled") });
  await expect(runs(target)).toHaveCount(0);
  await expect(page.locator("[data-operations-filter-empty]")).toHaveText(
    label("desktop.operations.filter.empty"),
  );
  await expect(page.locator("[data-operations-empty]")).toHaveCount(0);
  expect(await page.innerText()).not.toContain("synthetic-run-");
});
