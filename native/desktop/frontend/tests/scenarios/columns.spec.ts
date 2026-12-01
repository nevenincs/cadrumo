import { expect, test, type Page } from "@playwright/test";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import { showTui } from "../support/tui";

// The window's columns: the agent beside the rail, then the TUI and the
// documentation. Each is shown and put away on its own, and with none of
// them shown the main area says so.

const open = (target: Page, scenario = "signed-in", query = "") =>
  target.goto(`/scenarios.html?scenario=${scenario}&latency=0&bar=off${query}`);

const rail = (target: Page) =>
  target.getByRole("navigation", { name: label("desktop.rail.label") });

const railButton = (target: Page, key: string) =>
  rail(target).getByRole("button", { name: label(key), exact: true });

const left = async (target: Page, selector: string) =>
  (await target.locator(selector).boundingBox())?.x ?? Number.NaN;

// The docking tab strip owns each pane's layout controls.
const close = (target: Page, pane: string) =>
  target
    .locator(`[data-dock-header="${pane}"]`)
    .getByRole("button", { name: label("desktop.dock.close"), exact: true })
    .click();

test.beforeEach(async ({ page: target }) => {
  await target.addInitScript(() => {
    if (sessionStorage.getItem("layout-cleared")) return;
    localStorage.clear();
    // Column tests arrange an explicit workspace beside the agent; the TUI
    // in it is opened by each test, since no launch starts a terminal.
    localStorage.setItem(
      "cadrumo-shell-layout",
      JSON.stringify({ layout: { page: "docs" } }),
    );
    sessionStorage.setItem("layout-cleared", "1");
  });
});

test("an explicitly saved workspace opens beside the agent with documentation put away", async ({
  page: target,
}) => {
  await open(target);
  await expect(target.locator(".pane-agent")).toBeVisible();
  await expect(target.locator(".pane-tui")).toBeHidden();
  await showTui(target);
  await expect(target.locator(".pane-docs")).toBeHidden();
  expect(await left(target, ".pane-agent")).toBeLessThan(
    await left(target, ".pane-tui"),
  );
  await expect(railButton(target, "desktop.rail.agent")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(railButton(target, "desktop.rail.tui")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(railButton(target, "desktop.rail.docs")).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  // Asked for, the documentation takes its place after the TUI.
  await railButton(target, "desktop.rail.docs").click();
  await expect(target.locator(".docs-frame")).toBeVisible();
  expect(await left(target, ".pane-tui")).toBeLessThan(
    await left(target, ".pane-docs"),
  );
});

test("each column closes on its own, and with none left the main area offers them back", async ({
  page: target,
}) => {
  await open(target);
  await showTui(target);
  const canvas = target.locator(".canvas");
  await railButton(target, "desktop.rail.docs").click();
  await expect(target.locator(".docs-frame")).toBeVisible();
  await expect(canvas).toHaveCount(0);
  await close(target, "agent");
  await expect(target.locator(".pane-agent")).toBeHidden();
  await close(target, "tui");
  await expect(target.locator(".pane-tui")).toBeHidden();
  await expect(canvas).toHaveCount(0);
  await close(target, "docs");
  await expect(target.locator(".pane-docs")).toBeHidden();
  await expect(canvas).toBeVisible();
  await expect(canvas).toContainText(label("desktop.canvas.title"));
  // The keyboard is not lost with the last column: the rail holds it.
  await expect(rail(target).locator(":focus")).toHaveCount(1);
  for (const key of [
    "desktop.agent.show",
    "desktop.tui.show",
    "desktop.docs.show",
  ])
    await expect(
      canvas.getByRole("button", { name: label(key) }),
    ).toBeVisible();
  await canvas
    .getByRole("button", { name: label("desktop.docs.show") })
    .click();
  await expect(target.locator(".docs-frame")).toBeVisible();
  await expect(canvas).toHaveCount(0);
  await railButton(target, "desktop.rail.docs").click();
  await expect(canvas).toBeVisible();
  // A single docked pane takes the workspace instead of leaving an empty column.
  await canvas
    .getByRole("button", { name: label("desktop.agent.show") })
    .click();
  await expect(target.locator(".pane-agent")).toBeVisible();
  await expect(canvas).toHaveCount(0);
  const agent = await target.locator('[data-dock-pane="agent"]').boundingBox();
  const workspace = await target.locator("[data-dock-workspace]").boundingBox();
  expect(agent).toEqual(workspace);
});

test("a maximized column fills the window and its close restores the rest", async ({
  page: target,
}) => {
  await open(target);
  await showTui(target);
  await target
    .locator('[data-dock-header="agent"]')
    .getByRole("button", { name: label("desktop.dock.expand"), exact: true })
    .click();
  await expect(target.locator(".pane-tui")).toBeHidden();
  await close(target, "agent");
  await expect(target.locator(".pane-agent")).toBeHidden();
  await expect(target.locator(".pane-tui")).toBeVisible();
});

test("a layout stored before the documentation could be put away opens in today's order", async ({
  page: target,
}) => {
  // An older shell stored the TUI's visibility and nothing of the
  // documentation's. A launch opens no workspace, whatever was stored; the
  // person opens it from the rail.
  await seedLayout(target, {
    prefs: { order: "docs" },
    layout: { tuiShown: true },
  });
  await open(target);
  await expect(target.locator(".pane-docs")).toBeHidden();
  await expect(target.locator(".pane-tui")).toBeHidden();
  await showTui(target);
  await railButton(target, "desktop.rail.docs").click();
  await expect(target.locator(".docs-frame")).toBeVisible();
  expect(await left(target, ".pane-tui")).toBeLessThan(
    await left(target, ".pane-docs"),
  );
});

test("F6 goes through the columns in the order they are laid out", async ({
  page: target,
}) => {
  await open(target);
  await showTui(target);
  await railButton(target, "desktop.rail.docs").click();
  await expect(target.locator(".docs-frame")).toBeVisible();
  // The panel takes the keyboard as it opens; the walk starts after that.
  await target.keyboard.press("Control+Backquote");
  await expect(
    target.locator('[data-terminal="console"] textarea'),
  ).toBeFocused();
  await rail(target).getByRole("button").first().focus();
  await target.keyboard.press("F6");
  await expect(
    target.getByRole("region", { name: label("desktop.pane.agent") }),
  ).toBeFocused();
  await target.keyboard.press("F6");
  await expect(target.locator('[data-terminal="tui"] textarea')).toBeFocused();
  await target.keyboard.press("F6");
  await expect(target.locator(".docs-frame")).toBeFocused();
  await target.keyboard.press("F6");
  await expect(
    target.locator('[data-terminal="console"] textarea'),
  ).toBeFocused();
  await target.keyboard.press("F6");
  await expect(rail(target).locator(":focus")).toHaveCount(1);
});

test("the agent's splitter moves by the arrow keys within its bounds", async ({
  page: target,
}) => {
  await open(target);
  await showTui(target);
  const handle = target.locator('[data-dock-divider=""]');
  const width = async () =>
    (await target.locator(".agent-column").boundingBox())?.width ?? 0;
  await handle.focus();
  const before = await width();
  await target.keyboard.press("ArrowRight");
  await expect.poll(width).toBeGreaterThan(before);
  await target.keyboard.press("Home");
  const smallest = await width();
  await target.keyboard.press("ArrowLeft");
  // Its floor holds: a step past it changes nothing.
  await expect.poll(width).toBe(smallest);
  await target.keyboard.press("End");
  await expect.poll(width).toBeGreaterThan(smallest);
  await expect(target.locator(".pane-tui")).toBeVisible();
});

test("a window too narrow for the agent beside the rest shows it on its own", async ({
  page: target,
}) => {
  await target.setViewportSize({ width: 520, height: 600 });
  await open(target);
  await showTui(target);
  await expect(target.locator(".pane-agent")).toBeHidden();
  await expect(target.locator(".pane-tui")).toBeVisible();
  await railButton(target, "desktop.rail.agent").click();
  await expect(target.locator(".pane-agent")).toBeVisible();
  await expect(target.locator(".pane-tui")).toBeHidden();
  await expect(
    target.getByRole("region", { name: label("desktop.pane.agent") }),
  ).toBeFocused();
  await railButton(target, "desktop.rail.agent").click();
  await expect(target.locator(".pane-agent")).toBeHidden();
  await expect(target.locator(".pane-tui")).toBeVisible();
});

test("double-clicking the agent's bar maximizes and restores it, its buttons do not", async ({
  page: target,
}) => {
  await open(target);
  await showTui(target);
  const title = target.locator("#tab-agent");
  await title.dblclick();
  await expect(target.locator(".pane-tui")).toBeHidden();
  await title.dblclick();
  await expect(target.locator(".pane-tui")).toBeVisible();
  // A double click on one of its buttons is that button's, not the bar's,
  // even one that is not available yet and takes no click of its own.
  await target
    .locator(".pane-agent")
    .getByRole("button", { name: label("desktop.agent.new_conversation") })
    .dispatchEvent("dblclick");
  await expect(target.locator(".pane-tui")).toBeVisible();
});

test("the agent's message field holds a line even when the column opens after the window", async ({
  page: target,
}) => {
  await seedLayout(target, { layout: { agentShown: false } });
  await open(target);
  await railButton(target, "desktop.rail.agent").click();
  const field = target.getByRole("textbox", {
    name: label("desktop.agent.message_label"),
  });
  await expect(field).toBeVisible();
  // A line of text and the field's padding, at least: the placeholder shows.
  const { height, line } = await field.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      height: element.clientHeight,
      line:
        parseFloat(style.lineHeight) +
        parseFloat(style.paddingTop) +
        parseFloat(style.paddingBottom),
    };
  });
  expect(height).toBeGreaterThanOrEqual(Math.floor(line));
});

const agentButton = (target: Page, key: string) =>
  target
    .locator(".pane-agent")
    .getByRole("button", { name: label(key), exact: false })
    .first();

test("the agent's history lists the host's conversations and opens one", async ({
  page: target,
}) => {
  await open(target, "signed-in", "&documents=unavailable");
  await agentButton(target, "desktop.agent.history").click();
  const body = target.locator(".agent-body");
  await expect(body.getByText("IVA del tercer trimestre")).toBeVisible();
  // Archived ones wait behind their own toggle.
  await expect(body.getByText("Alta como autónomo")).toHaveCount(0);
  await body.getByText("IVA del tercer trimestre").click();
  await expect(
    target.locator(".pane-agent").getByRole("heading", {
      name: "IVA del tercer trimestre",
    }),
  ).toBeVisible();
  // Its turns, as the host's history has them: the person's message, the
  // tools the agent called, its reply.
  const log = body.getByRole("log");
  await expect(log).toContainText("¿Me preparas el 303?");
  await expect(log).toContainText("ledger_register_invoice");
  await expect(log).toContainText("He leído 42 apuntes del trimestre.");
  // The document service is unavailable in this scenario.
  await expect(agentButton(target, "desktop.agent.documents")).toHaveAttribute(
    "aria-disabled",
    "true",
  );
  // A new conversation leaves it, with nothing open.
  await agentButton(target, "desktop.agent.new_conversation").click();
  await expect(
    target.locator(".pane-agent").getByRole("heading", {
      name: label("desktop.agent.new_conversation"),
    }),
  ).toBeVisible();
  await expect(
    target.getByRole("textbox", {
      name: label("desktop.agent.message_label"),
    }),
  ).toBeVisible();
});

test("without agent views the column's doors say they are not available yet", async ({
  page: target,
}) => {
  await open(target, "no-views");
  for (const key of [
    "desktop.agent.history",
    "desktop.agent.documents",
    "desktop.agent.new_conversation",
  ])
    await expect(agentButton(target, key)).toHaveAttribute(
      "aria-disabled",
      "true",
    );
});

test("a refused read of the history says so, never that there are none", async ({
  page: target,
}) => {
  await open(target, "views-refused");
  await expect
    .poll(() => target.evaluate(() => window.__fixtureAgentSession?.status()))
    .toMatchObject({ state: "ready" });
  await agentButton(target, "desktop.agent.history").click();
  const body = target.locator(".agent-body");
  await expect(body.getByRole("alert")).toHaveText(
    label("desktop.agent.read_failed"),
  );
  await expect(body).not.toContainText(label("desktop.agent.history_empty"));
});
