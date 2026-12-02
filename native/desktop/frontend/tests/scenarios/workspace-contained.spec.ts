import { expect, test, type Page } from "@playwright/test";
import { seedLayout } from "../support/layout";
import { openRailView } from "../support/railViews";
import { messagesButton } from "../support/scenarioRail";
import {
  open,
  password,
  startFromDocs,
  submit,
} from "../support/scenarioShell";
import { label } from "../support/strings";

// The window embeds no TUI, which is run from the command line: no launch,
// saved arrangement, sign-in, view, page button or the messages brings one
// into it or starts one. Nothing is said to have been moved when nobody
// dragged anything.

const dockStatus = (target: Page) =>
  target.locator("[data-dock-workspace] > [role=status]");

async function staysClosed(target: Page) {
  await expect(target.locator(".pane-tui")).toHaveCount(0);
  await expect(target.locator('[data-terminal="tui"]')).toHaveCount(0);
  await expect(target.locator('.rail [data-rail="tui"]')).toHaveCount(0);
  await expect(dockStatus(target)).toHaveText("");
  const calls = await target.evaluate(() => window.__scenarioHostCalls ?? []);
  expect(calls.filter((call) => call.startsWith("openTerminal tui"))).toEqual(
    [],
  );
}

test.beforeEach(async ({ page: target }) => {
  await startFromDocs(target);
});

test("a launch shows no TUI and says nothing was moved", async ({
  page: target,
}) => {
  await open(target, "signed-in");
  await expect(target.locator(".rail")).toBeVisible();
  await staysClosed(target);
});

test("a TUI saved open and maximized is not brought back at the launch", async ({
  page: target,
}) => {
  // Saved by a window that still embedded the TUI.
  await seedLayout(target, {
    layout: { page: "docs", docsShown: true, tuiShown: true, maximized: "tui" },
  });
  await open(target, "signed-in");
  await expect(target.locator(".docs-frame")).toBeVisible();
  await staysClosed(target);
});

test("signing in starts no TUI", async ({ page: target }) => {
  await open(target, "signed-out");
  await expect(target.locator(".sign-in")).toBeVisible();
  await password(target).fill("demo");
  await submit(target).click();
  await expect(target.locator(".sign-in")).toHaveCount(0);
  await staysClosed(target);
});

test("every view of the rail opens without a TUI", async ({ page: target }) => {
  await open(target, "signed-in");
  const opened: string[] = [];
  for (const id of [
    "agent",
    "docs",
    "home",
    "profile",
    "aeat-sync",
    "ledger",
    "declarations",
    "calendar",
    "panel",
  ]) {
    const button = target.locator(`.rail [data-rail="${id}"]`);
    if ((await button.count()) === 0) continue;
    await button.click();
    opened.push(id);
    await staysClosed(target);
  }
  // The scenario offers the profile's views; a run that found none of them
  // proved nothing.
  expect(opened).toEqual(expect.arrayContaining(["ledger", "declarations"]));
  for (const key of [
    "desktop.withholding.title",
    "desktop.reference.title",
    "desktop.operations.title",
  ]) {
    await openRailView(target, key);
    await staysClosed(target);
  }
});

test("the messages, from the rail and the palette, start no TUI", async ({
  page: target,
}) => {
  await open(target, "signed-in");
  await messagesButton(target).click();
  await expect(target.locator(".aeat-sync-page")).toBeVisible();
  await staysClosed(target);
  await target
    .getByRole("button", { name: label("desktop.rail.search") })
    .click();
  const palette = target.locator(".palette");
  await palette
    .getByRole("combobox", { name: label("desktop.palette.label") })
    .fill(label("desktop.rail.messages"));
  await target.keyboard.press("Enter");
  await expect(palette).toHaveCount(0);
  await staysClosed(target);
});

test("the declarations' AEAT sync starts no TUI", async ({ page: target }) => {
  await open(target, "aeat-sync", "&bar=off");
  await target.locator("[data-rail=declarations]").click();
  await expect(target.locator(".declarations-aeat-sync")).toBeVisible();
  await target.locator(".declarations-aeat-sync").click();
  await expect(target.locator(".aeat-sync-page")).toBeVisible();
  await staysClosed(target);
});
