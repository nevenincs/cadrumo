import { expect, test, type Locator, type Page } from "@playwright/test";
import {
  pageViewId,
  WINDOW_VIEWS,
} from "../../src/shell/navigation/windowViews";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import { windowToast } from "../support/toast";

// The palette's views come from the navigation register: each is found by
// its label, its keywords and its id, opens through the navigator, and keeps
// the id and chord it had before. A pasted `cadrumo:` link is one entry that
// opens it or says why it cannot, and the current view's link can be copied.

const open = async (target: Page) => {
  await target.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await expect(
    target
      .getByRole("navigation", { name: label("desktop.rail.label") })
      .getByRole("button", { name: label("desktop.rail.agent"), exact: true }),
  ).not.toHaveAttribute("aria-disabled", "true");
};

const calls = (target: Page) =>
  target.evaluate(() => window.__scenarioHostCalls ?? []);

const palette = (target: Page) => target.locator(".palette");
const input = (target: Page) =>
  palette(target).getByRole("combobox", {
    name: label("desktop.palette.label"),
  });
const options = (target: Page) =>
  palette(target).getByRole("listbox").getByRole("option");

/** Opens the palette from anywhere and types `query`. */
async function search(target: Page, query: string) {
  await target.keyboard.press("ControlOrMeta+Shift+KeyK");
  await expect(input(target)).toBeFocused();
  await input(target).fill(query);
}

const optionTitled = (target: Page, text: string): Locator =>
  options(target).filter({
    has: target.locator(".palette-title", {
      hasText: new RegExp(`^${text}$`),
    }),
  });

const ledgerTab = (target: Page, section: string) =>
  target
    .locator(".pane-docs .pane-head")
    .getByRole("tab", { name: label(`desktop.ledger.section.${section}`) });

test("documentation results disappear immediately when the query changes, before its debounce", async ({
  page: target,
}) => {
  await open(target);
  await expect(target.frameLocator(".docs-frame").locator("h1")).toHaveText(
    "Stand-in documentation",
  );
  await search(target, "sign-in");
  const oldResult = options(target).filter({
    hasText: "config sign-in-status",
  });
  await expect(oldResult).toBeVisible();
  await target.clock.install({ time: new Date("2026-11-02T12:00:00Z") });
  await target.clock.pauseAt(new Date("2026-11-02T12:00:01Z"));
  await input(target).fill("zzzz-no-matching-document");
  await expect(oldResult).toHaveCount(0);
  await expect(palette(target).locator(".palette-note")).toHaveText(
    label("desktop.palette.searching"),
  );
  await target.clock.resume();
  await expect(palette(target).locator(".palette-note")).toHaveText(
    label("desktop.palette.no_results", { query: "zzzz-no-matching-document" }),
  );
});

test("a command-line reference entry is listed after the guide's pages", async ({
  page: target,
}) => {
  await open(target);
  await expect(target.frameLocator(".docs-frame").locator("h1")).toHaveText(
    "Stand-in documentation",
  );
  // Every fixture kind mentions "fixture": a term, a casilla, a command and
  // a page all answer it.
  await search(target, "fixture");
  const titles = palette(target).locator(
    '[cmdk-item][data-value^="doc:"] .palette-title > span:first-child',
  );
  await expect(titles.filter({ hasText: "config sign-in-status" })).toHaveCount(
    1,
  );
  const shown = await titles.allTextContents();
  expect(shown.indexOf("Stand-in documentation")).toBeGreaterThanOrEqual(0);
  expect(shown.indexOf("config sign-in-status")).toBeGreaterThan(
    shown.indexOf("Stand-in documentation"),
  );
});

test("an absent documentation provider says unavailable while shell actions remain usable", async ({
  page: target,
}) => {
  await target.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&docs=none",
  );
  await search(target, "zzzz-no-matching-document");
  await expect(palette(target).locator(".palette-note")).toHaveText(
    label("desktop.palette.unavailable"),
  );
  await input(target).fill("ledger/invoices");
  await expect(
    optionTitled(target, label("navigation.view.ledger.invoices.label")),
  ).toBeVisible();
});

test.beforeEach(async ({ page: target }) => {
  await target.addInitScript(() => {
    if (sessionStorage.getItem("layout-cleared")) return;
    localStorage.clear();
    sessionStorage.setItem("layout-cleared", "1");
  });
});

test("the view shown is the element its page or Ledger section opens", () => {
  for (const [id, entry] of Object.entries(WINDOW_VIEWS)) {
    if (entry.view.kind !== "page") continue;
    // A dialog over a page is not the page shown: the page is its element.
    if (entry.view.dialog !== undefined) {
      expect(pageViewId(entry.view.page, "movements"), id).toBe(
        entry.view.page,
      );
      continue;
    }
    const section = entry.view.section;
    // A page that keeps its saved section is shown as that section.
    if (entry.view.page === "ledger" && section === null) continue;
    expect(pageViewId(entry.view.page, section ?? "movements"), id).toBe(id);
  }
  expect(pageViewId("ledger", "rules")).toBe("ledger/rules");
  expect(pageViewId("calendar", "rules")).toBe("calendar");
});

test("a view is found by its label, its keywords and its register id", async ({
  page: target,
}) => {
  await open(target);
  const invoices = label("navigation.view.ledger.invoices.label");
  for (const query of [invoices, "facturas", "ledger/invoices", "invoices"]) {
    await search(target, query);
    const option = optionTitled(target, invoices);
    await expect(option, query).toHaveCount(1);
    // A section says which page it belongs to.
    await expect(option.locator(".palette-context")).toHaveText(
      label("navigation.view.ledger.label"),
    );
    await target.keyboard.press("Escape");
    await expect(palette(target)).toHaveCount(0);
  }
  // A section is quiet: unasked, the palette does not list it.
  await target.keyboard.press("ControlOrMeta+Shift+KeyK");
  await expect(options(target).first()).toBeVisible();
  await expect(optionTitled(target, invoices)).toHaveCount(0);
  await expect(
    optionTitled(target, label("navigation.view.ledger.label")),
  ).toHaveCount(1);
});

test("a view is found by its keywords in the person's language", async ({
  page: target,
}) => {
  await open(target);
  await target.evaluate(() =>
    window.__scenarioLanguage!.publish({
      language: "hu",
      persisted: true,
      profile: "Demo profile",
      revision: 10,
    }),
  );
  await expect(target.locator("html")).toHaveAttribute("lang", "hu");
  const movements = label("navigation.view.ledger.movements.label", {}, "hu");
  const hungarian = label(
    "navigation.view.ledger.movements.keywords",
    {},
    "hu",
  ).split(" ");
  const english = label(
    "navigation.view.ledger.movements.keywords",
    {},
    "en",
  ).split(" ");
  // A Hungarian word the English keywords lack, and the Spanish word printed
  // on a bank statement, which every language keeps.
  const own = hungarian.find(
    (word) => !english.includes(word) && !movements.includes(word),
  );
  expect(own).toBeDefined();
  for (const query of [own!, "extracto"]) {
    await target.keyboard.press("ControlOrMeta+Shift+KeyK");
    await palette(target)
      .getByRole("combobox", { name: label("desktop.palette.label", {}, "hu") })
      .fill(query);
    await expect(optionTitled(target, movements), query).toHaveCount(1);
    await target.keyboard.press("Escape");
    await expect(palette(target)).toHaveCount(0);
  }
});

test("choosing a Ledger section opens that section with the keyboard in it", async ({
  page: target,
}) => {
  await open(target);
  await search(target, "ledger/invoices");
  await expect(options(target).first()).toContainText(
    label("navigation.view.ledger.invoices.label"),
  );
  await target.keyboard.press("Enter");
  await expect(palette(target)).toHaveCount(0);
  await expect(target.locator(".ledger-page")).toBeVisible();
  await expect(ledgerTab(target, "invoices")).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await expect(
    target.locator(".ledger-page:focus, .ledger-page :focus"),
  ).toHaveCount(1);
});

test("a view the window does not draw is not offered", async ({
  page: target,
}) => {
  await open(target);
  const installation = label("navigation.view.installation.label");
  await search(target, installation);
  await expect(optionTitled(target, installation)).toHaveCount(0);
});

test("the views keep their action ids, and their chords still toggle", async ({
  page: target,
}) => {
  await seedLayout(target, {
    layout: {
      agentShown: true,
      docsShown: true,
      panelOpen: false,
      page: "docs",
    },
  });
  await open(target);
  await target.keyboard.press("ControlOrMeta+Shift+KeyK");
  // The window embeds no TUI: nothing opens one.
  await expect(
    palette(target).locator('[data-value="action:tui.toggle"]'),
  ).toHaveCount(0);
  for (const id of [
    "agent.toggle",
    "docs.toggle",
    "panel.toggle",
    "panel.console",
    "panel.python",
    "panel.logs",
    "view.calendar",
    "view.ledger",
    "view.declarations",
    "view.profile",
    "view.copyLink",
  ])
    await expect(
      palette(target).locator(`[data-value="action:${id}"]`),
      id,
    ).toHaveCount(1);
  await target.keyboard.press("Escape");
  await expect(palette(target)).toHaveCount(0);
  for (const [chord, pane] of [
    ["ControlOrMeta+Shift+KeyA", ".pane-agent"],
    ["ControlOrMeta+Shift+KeyH", ".pane-docs"],
  ] as const) {
    await expect(target.locator(pane), chord).toBeVisible();
    await target.keyboard.press(chord);
    await expect(target.locator(pane), chord).toBeHidden();
    await target.keyboard.press(chord);
    await expect(target.locator(pane), chord).toBeVisible();
  }
  const panel = target.locator(".panel");
  await target.keyboard.press("Control+Backquote");
  await expect(panel).toBeVisible();
  await target.keyboard.press("Control+Backquote");
  await expect(panel).toBeHidden();
  await target.keyboard.press("ControlOrMeta+Shift+Digit3");
  await expect(target.locator(".logview")).toBeVisible();
  await target.keyboard.press("ControlOrMeta+Shift+Digit3");
  await expect(panel).toBeHidden();
});

test("a pasted view link is one entry that opens it", async ({
  page: target,
}) => {
  await open(target);
  await search(target, "cadrumo://view/ledger/invoices");
  await expect(options(target)).toHaveCount(1);
  await expect(options(target)).toHaveText(
    label("desktop.palette.open_link", {
      view: label("navigation.view.ledger.invoices.label"),
    }),
  );
  await target.keyboard.press("Enter");
  await expect(palette(target)).toHaveCount(0);
  await expect(ledgerTab(target, "invoices")).toHaveAttribute(
    "aria-selected",
    "true",
  );
  const made = await calls(target);
  expect(made.some((call) => call.startsWith("openExternal "))).toBe(false);
});

test("a pasted link that opens nothing says why, and choosing it does nothing", async ({
  page: target,
}) => {
  await open(target);
  for (const [link, reason] of [
    ["cadrumo://view/Ledger", "desktop.navigation.refused.uppercase"],
    ["cadrumo://view/ledger#rows", "desktop.navigation.refused.fragment"],
    ["cadrumo://view/no-such-view", "desktop.navigation.refused.unknown_view"],
  ] as const) {
    await search(target, link);
    await expect(options(target), link).toHaveCount(1);
    await expect(options(target), link).toHaveText(label(reason));
    await expect(options(target), link).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await target.keyboard.press("Enter");
    await expect(palette(target)).toBeVisible();
    await target.keyboard.press("Escape");
    await expect(palette(target)).toHaveCount(0);
  }
});

test("copying the link of the view shown copies the section's link", async ({
  page: target,
}) => {
  await open(target);
  await search(target, "ledger/invoices");
  await target.keyboard.press("Enter");
  await expect(ledgerTab(target, "invoices")).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await search(target, label("desktop.palette.copy_link"));
  await expect(options(target).first()).toContainText(
    label("desktop.palette.copy_link"),
  );
  await target.keyboard.press("Enter");
  // The host is told only how much was copied: the section's link, not the
  // Ledger's nor another section's, has exactly this length.
  const link = "cadrumo://view/ledger/invoices";
  await expect
    .poll(() => calls(target))
    .toContain(`writeClipboard ${link.length} characters`);
  await expect(windowToast(target)).toHaveText(label("desktop.toast.copied"));
});

test("two views of one name are told apart by the page they are on", async ({
  page: target,
}) => {
  await open(target);
  await target.evaluate(() =>
    window.__scenarioLanguage!.publish({
      language: "es",
      persisted: true,
      profile: "Demo profile",
      revision: 10,
    }),
  );
  await expect(target.locator("html")).toHaveAttribute("lang", "es");
  const name = label("navigation.view.ledger.registers.label", {}, "es");
  expect(name).toBe(label("navigation.view.panel.logs.label", {}, "es"));
  await target.keyboard.press("ControlOrMeta+Shift+KeyK");
  await palette(target)
    .getByRole("combobox", {
      name: label("desktop.palette.label", {}, "es"),
    })
    .fill(name);
  // The Ledger section by its name; the panel tab, which can be shown or
  // hidden, by its name inside "Mostrar". Each says the page it is on.
  const section = optionTitled(target, name);
  await expect(section).toHaveCount(1);
  await expect(section.locator(".palette-context")).toHaveText(
    label("navigation.view.ledger.label", {}, "es"),
  );
  const tab = optionTitled(
    target,
    label("desktop.palette.show_view", { view: name }, "es"),
  );
  await expect(tab).toHaveCount(1);
  await expect(tab.locator(".palette-context")).toHaveText(
    label("navigation.view.panel.label", {}, "es"),
  );
});

test("a shown pane's entry hides it, and a hidden one's shows it with the keyboard", async ({
  page: target,
}) => {
  await seedLayout(target, {
    layout: { agentShown: true, docsShown: true, page: "docs" },
  });
  await open(target);
  const agent = target.locator(".pane-agent");
  const name = label("navigation.view.agent.label");
  const hide = label("desktop.palette.hide_view", { view: name });
  const show = label("desktop.palette.show_view", { view: name });
  await expect(agent).toBeVisible();
  await search(target, name);
  await expect(optionTitled(target, hide)).toHaveCount(1);
  await expect(optionTitled(target, show)).toHaveCount(0);
  await expect(options(target).first()).toContainText(hide);
  await target.keyboard.press("Enter");
  await expect(palette(target)).toHaveCount(0);
  await expect(agent).toBeHidden();
  await search(target, name);
  await expect(optionTitled(target, show)).toHaveCount(1);
  await expect(options(target).first()).toContainText(show);
  await target.keyboard.press("Enter");
  await expect(palette(target)).toHaveCount(0);
  await expect(agent).toBeVisible();
  await expect(agent.locator(":focus")).toHaveCount(1);
  // The chord still toggles, under the same action.
  await target.keyboard.press("ControlOrMeta+Shift+KeyA");
  await expect(agent).toBeHidden();
  await target.keyboard.press("ControlOrMeta+Shift+KeyA");
  await expect(agent).toBeVisible();
  await target.keyboard.press("ControlOrMeta+Shift+KeyK");
  await expect(
    palette(target).locator(
      '[data-value="action:agent.toggle"] .palette-title',
    ),
  ).toHaveText(hide);
});

test("the palette offers the browser page and the system browser as two entries", async ({
  page: target,
}) => {
  await open(target);
  const browser = label("navigation.view.browser.label");
  const external = label("desktop.browser.external");
  const pressed = target
    .getByRole("navigation", { name: label("desktop.rail.label") })
    .getByRole("button", { name: label("desktop.browser.title"), exact: true });

  // The agency is found as the browser page, which opens in the window.
  await search(target, "aeat");
  await expect(optionTitled(target, browser)).toHaveCount(1);
  await expect(optionTitled(target, external)).toHaveCount(1);
  await expect(
    optionTitled(target, external).locator(".palette-context"),
  ).toHaveText(label("desktop.rail.aeat"));
  await input(target).fill(browser);
  await optionTitled(target, browser).click();
  await expect(palette(target)).toHaveCount(0);
  await expect(pressed).toHaveAttribute("aria-pressed", "true");
  expect(
    (await calls(target)).filter((call) => call.startsWith("openExternal ")),
  ).toEqual([]);

  // The same agency, by its other entry, opens the person's own browser.
  await search(target, external);
  await optionTitled(target, external).click();
  await expect(palette(target)).toHaveCount(0);
  await expect
    .poll(async () =>
      (await calls(target)).filter((call) => call.startsWith("openExternal ")),
    )
    .toEqual(["openExternal https://sede.agenciatributaria.gob.es"]);
});

test("a pasted link to a movement opens the Ledger on that row", async ({
  page: target,
}) => {
  await target.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  await target.locator("[data-rail=ledger]").click();
  const grid = target.locator(".ledger-movements [role=grid]");
  const row = grid
    .locator("[data-kind=data]")
    .filter({
      has: target.locator("[data-column=description]", {
        hasText: "PAPELERIA TRAZO",
      }),
    })
    .first();
  await expect(row).toBeVisible();
  const id = await row.getAttribute("data-key");
  expect(id).toMatch(/^[0-9a-f]{64}$/);
  // Away from the Ledger, so the link opens it again and reveals the row.
  await target
    .locator(".rail")
    .getByRole("button", { name: label("desktop.profile.title"), exact: true })
    .click();
  await search(target, `cadrumo://view/ledger/movements?select=${id}`);
  await expect(options(target)).toHaveCount(1);
  await target.keyboard.press("Enter");
  await expect(palette(target)).toHaveCount(0);
  const shown = grid.locator(`[data-key="${id}"]`);
  await expect(shown).toHaveAttribute("aria-selected", "true");
  await expect(shown.locator(":focus")).toHaveCount(1);
});

test("a declarations search that fails says why instead of reading as no matches", async ({
  page: target,
}) => {
  await target.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  // The fixture port names itself when the declarations are first read.
  await target.locator("[data-rail=declarations]").click();
  await target.waitForFunction(() => Boolean(window.__fixtureModelo));
  await target.locator("[data-rail=ledger]").click();
  await target.evaluate(() => {
    window.__fixtureModelo!.search = () =>
      Promise.reject({ code: "host_unavailable" });
  });
  await search(target, "130");
  await expect(
    palette(target)
      .getByRole("alert")
      .filter({
        hasText: label("desktop.palette.declarations_failed", {
          code: "host_unavailable",
        }),
      }),
  ).toBeVisible();
});

test("a counterparty's movements and invoices are listed before the documentation and open their record", async ({
  page: target,
}) => {
  await target.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  await target.locator("[data-rail=ledger]").click();
  await expect(
    target.locator(".ledger-movements [role=grid] [data-kind=data]").first(),
  ).toBeVisible();
  await target
    .locator(".rail")
    .getByRole("button", { name: label("desktop.profile.title"), exact: true })
    .click();
  await search(target, "Coworking Ribera");
  const invoices = palette(target).locator(
    '[cmdk-item][data-value^="ledger:invoice:"]',
  );
  await expect(invoices.first()).toBeVisible();
  await expect(invoices.first()).toContainText(
    label("desktop.palette.kind_invoice"),
  );
  // The person's records come before any documentation page.
  const values = await palette(target)
    .locator("[cmdk-item]")
    .evaluateAll((items) =>
      items.map((item) => item.getAttribute("data-value")),
    );
  const firstRecord = values.findIndex((value) => value?.startsWith("ledger:"));
  const firstPage = values.findIndex((value) => value?.startsWith("doc:"));
  expect(firstRecord).toBeGreaterThanOrEqual(0);
  if (firstPage >= 0) expect(firstRecord).toBeLessThan(firstPage);
  const chosen = await invoices.first().getAttribute("data-value");
  const id = chosen!.split(":")[2]!;
  await invoices.first().click();
  await expect(palette(target)).toHaveCount(0);
  // The invoice grid selects no rows: the link reveals the invoice and puts
  // the focus on it.
  await expect(
    target
      .locator(`.ledger-invoices [role=grid] [data-key="${id}"]`)
      .locator(":focus"),
  ).toHaveCount(1);
});
