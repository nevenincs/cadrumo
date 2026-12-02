import { expect, test, type Locator, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { buildPath } from "../../../scripts/build-paths.mjs";
import {
  idsFor,
  type NavigationRegister,
} from "../../src/shell/navigation/register";
import {
  WINDOW_VIEWS,
  type WindowPage,
} from "../../src/shell/navigation/windowViews";
import {
  agentColumn,
  agentTurns,
  ask,
  personTurns,
  settled,
  worded,
} from "../support/agent";
import { showLedgerColumn } from "../support/ledgerPage";
import { catalogue, label } from "../support/strings";
import { windowToast } from "../support/toast";

// `cadrumo://view/{id}` links in an agent's reply, opened by the window's
// navigator: in the window, with a notice when they open other than asked,
// refused with a toast when nothing opens them, and asked about when they
// would take down work staged on the page shown.

const calls = (page: Page) =>
  page.evaluate(() => window.__scenarioHostCalls ?? []);
const link = (page: Page, name: string) =>
  agentTurns(page).getByRole("link", { name, exact: true });

async function linksReply(page: Page, scenario: string) {
  await page.goto(`/scenarios.html?scenario=${scenario}&latency=0&bar=off`);
  await ask(page, "Respóndeme con enlaces");
  await settled(page);
}

async function noLinkLeftTheWindow(page: Page) {
  const made = await calls(page);
  expect(made.some((call) => call.startsWith("openExternal cadrumo:"))).toBe(
    false,
  );
}

test("a setup link opens the AEAT access editor in the window, starts no TUI and offers a fresh check", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=aeat-setup&latency=0&bar=off");
  await ask(page, "Respóndeme con formato");
  await settled(page);
  const terminals = async () =>
    (await calls(page)).filter((call) => call.startsWith("openTerminal tui "))
      .length;
  const before = await terminals();
  await link(page, "Set up AEAT access").click();
  // The profile page, with its editor over it: opened as asked, so no notice.
  const editor = page.getByRole("dialog", {
    name: label("desktop.profile.action.aeat_access"),
    exact: true,
  });
  await expect(editor).toBeVisible();
  await expect(page.locator(".user-profile-page")).toBeVisible();
  await expect(windowToast(page)).toHaveText("");
  await page.keyboard.press("Escape");
  await expect(editor).toHaveCount(0);
  await agentColumn(page)
    .getByRole("button", { name: label("desktop.agent.aeat_setup_check") })
    .click();
  await expect(personTurns(page).last()).toContainText(
    label("desktop.agent.aeat_setup_resume_message"),
  );
  expect(await terminals()).toBe(before);
  await noLinkLeftTheWindow(page);
});

test("a window link opens its page and gives it the keyboard", async ({
  page,
}) => {
  await linksReply(page, "signed-in");
  await link(page, "el calendario").click();
  const calendar = page.locator(".calendar-page");
  await expect(calendar).toBeVisible();
  await expect(calendar).toBeFocused();
  // A view that opened as asked says nothing.
  await expect(windowToast(page)).toHaveText("");
  await noLinkLeftTheWindow(page);
});

test("a view only the TUI had says why and opens nothing", async ({ page }) => {
  await linksReply(page, "signed-in");
  await link(page, "la instalación").click();
  await expect(windowToast(page)).toHaveText(
    label("desktop.navigation.refused.not_implemented", {
      view: label("navigation.view.installation.label"),
    }),
  );
  await noLinkLeftTheWindow(page);
});

test("a link to the AEAT data opens its page and gives it the keyboard", async ({
  page,
}) => {
  await linksReply(page, "signed-in");
  await link(page, "los datos de la AEAT").click();
  const aeat = page.locator(".aeat-sync-page");
  await expect(aeat).toBeVisible();
  await expect(aeat).toBeFocused();
  await expect(windowToast(page)).toHaveText("");
  await noLinkLeftTheWindow(page);
});

test("an unknown view, a retired view and a link in the retired profile form say why and open nothing", async ({
  page,
}) => {
  await linksReply(page, "signed-in");
  await link(page, "una vista que no existe").click();
  await expect(windowToast(page)).toHaveText(
    label("desktop.navigation.refused.unknown_view"),
  );
  await link(page, "un enlace antiguo").click();
  await expect(windowToast(page)).toHaveText(
    label("desktop.navigation.refused.link"),
  );
  // The window no longer embeds the TUI, so its retired view opens nothing.
  await link(page, "el espacio de trabajo").click();
  await expect(windowToast(page)).toHaveText(
    label("desktop.navigation.refused.unknown_view"),
  );
  await expect(page.locator(".pane-tui")).toHaveCount(0);
  await noLinkLeftTheWindow(page);
});

// The Ledger page's staged work, as its own scenarios stage it.
const ledger = (page: Page) => page.locator(".ledger-page");
const rowOf = (page: Page, text: string) =>
  ledger(page)
    .getByRole("grid")
    .locator("[data-kind=data]")
    .filter({
      has: page.locator("[data-column=description]", { hasText: text }),
    });
const cellOf = (row: Locator, column: string) =>
  row.locator(`[data-column=${column}]`);
const trayCount = async (page: Page) =>
  Number(
    await page
      .locator(".ledger-tray .ledger-tray-toggle span[aria-hidden=true]")
      .textContent(),
  );

async function stageOnLedger(page: Page) {
  await page.locator("[data-rail=ledger]").click();
  // The starting preset gives up Group where the page lacks room for it.
  await showLedgerColumn(page, "group_label");
  const cell = cellOf(rowOf(page, "PAPELERIA TRAZO"), "group_label");
  await expect(cell).toBeVisible();
  await cell.click();
  await page.keyboard.press("Enter");
  await page.locator(".ledger-cell-editor").fill("Oficina");
  await page.keyboard.press("Enter");
  expect(await trayCount(page)).toBe(1);
}

test("a link that would take down staged work asks first, keeps it on stay, and holds a second link", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  await stageOnLedger(page);
  await ask(page, "Respóndeme con enlaces");
  await settled(page);
  await link(page, "el calendario").click();
  const leave = page.locator(".ledger-leave");
  await expect(leave).toBeVisible();
  // One navigation waits for an answer at a time: another is held with a
  // toast. The dialog covers the reply, so the second link is dispatched.
  await link(page, "los movimientos").dispatchEvent("click");
  await expect(windowToast(page)).toHaveText(
    label("desktop.navigation.pending"),
  );
  await leave
    .getByRole("button", { name: label("desktop.ledger.leave.cancel") })
    .first()
    .click();
  await expect(leave).toHaveCount(0);
  await expect(ledger(page)).toBeVisible();
  await expect(page.locator(".calendar-page")).toHaveCount(0);
  expect(await trayCount(page)).toBe(1);
});

test("a link that only shows a pane asks nothing and keeps the page", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  await stageOnLedger(page);
  await ask(page, "Respóndeme con enlaces");
  await settled(page);
  await link(page, "la consola").click();
  await expect(page.locator("#panel-console")).toBeVisible();
  await expect(page.locator(".ledger-leave")).toHaveCount(0);
  await expect(ledger(page)).toBeVisible();
  expect(await trayCount(page)).toBe(1);
});

// Every element the register gives the window opens from an agent's link.
const register = JSON.parse(
  readFileSync(
    resolve(buildPath("desktop_frontend_generated"), "navigation.json"),
    "utf8",
  ),
) as NavigationRegister;

/** What shows a page of the first pane, by the page alone. */
const PAGE_ROOT: Record<WindowPage, string> = {
  profile: ".user-profile-page",
  home: ".home-page",
  calendar: ".calendar-page",
  ledger: ".ledger-page",
  withholding: ".withholding-page",
  reference: ".reference-page",
  operations: ".operations-page",
  declarations: ".declarations-page",
  docs: ".docs-frame",
  browser: "[data-browser-surface]",
  "aeat-sync": ".aeat-sync-page",
};

const REFUSAL_PREFIX = "desktop.navigation.refused.";

function shownBy(page: Page, id: string): Locator {
  const entry = WINDOW_VIEWS[id];
  if (!entry) throw new Error(`The window draws no ${id}`);
  const view = entry.view;
  switch (view.kind) {
    case "page":
      return page.locator(PAGE_ROOT[view.page]);
    case "agent":
      return page.locator(".pane-agent");
    case "installation":
      return page.locator("[data-installation]");
    case "panel":
      return view.tab === null
        ? page
            .locator("#panel-console, #panel-python, #panel-logs")
            .locator("visible=true")
        : page.locator(`#panel-${view.tab}`);
  }
}

test("the register gives the window at least one element to open", () => {
  expect(idsFor(register, "gui").size).toBeGreaterThan(0);
});

for (const id of [...idsFor(register, "gui")]) {
  test(`an agent's link to ${id} opens it with no refusal`, async ({
    page,
  }) => {
    // A host that runs the installation acts, as the desktop host does.
    await page.goto(
      "/scenarios.html?scenario=signed-in&latency=0&bar=off&installation=ready",
    );
    await ask(page, `enlaza cadrumo://view/${id}`);
    await settled(page);
    await link(page, "el enlace").click();
    await expect(shownBy(page, id).first()).toBeVisible();
    const refusals = Object.keys(catalogue.en ?? {})
      .filter((key) => key.startsWith(REFUSAL_PREFIX))
      .map((key) => worded(key));
    for (const text of await windowToast(page).allTextContents())
      for (const refusal of refusals) expect(text).not.toMatch(refusal);
    if (id === "profile/aeat-access")
      await expect(
        page.getByRole("dialog", {
          name: label("desktop.profile.action.aeat_access"),
          exact: true,
        }),
      ).toBeVisible();
    await noLinkLeftTheWindow(page);
  });
}

test("a bare cadrumo link and an autolink in a reply open the calendar", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await ask(page, "Respóndeme con enlaces sueltos");
  await settled(page);
  const bare = link(page, "cadrumo://view/calendar");
  await expect(bare).toHaveCount(2);
  await bare.first().click();
  await expect(page.locator(".calendar-page")).toBeVisible();
  await expect(windowToast(page)).toHaveText("");
  await page.locator("[data-rail=ledger]").click();
  await expect(page.locator(".calendar-page")).toHaveCount(0);
  await bare.last().click();
  await expect(page.locator(".calendar-page")).toBeVisible();
  await expect(windowToast(page)).toHaveText("");
  await noLinkLeftTheWindow(page);
});
