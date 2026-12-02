import { expect, test } from "@playwright/test";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import { startFromDocs, open } from "../support/scenarioShell";

// The shell's terminal pane: session failure and restart, maximizing, keyboard focus and the rail's order.

test.beforeEach(async ({ page: target }) => {
  await startFromDocs(target);
});

test("session failure: the failure is written into the terminal and the tab says exited", async ({
  page: target,
}) => {
  await open(target, "session-failure");
  const rows = target.locator('[data-terminal="console"] .xterm-rows');
  await expect(rows).toContainText(
    label("desktop.session.failed", {
      reason: label("desktop.session.reason.output"),
    }),
  );
  await expect(rows).not.toContainText("read_failed");
  // A docked tab carries its session's state in its description.
  const tab = target.getByRole("tab", { name: label("desktop.rail.console") });
  await expect
    .poll(() => tab.getAttribute("aria-description"))
    .toContain(label("desktop.session.exited", { code: 1 }));
});

test("a console fixture session takes input and restarts after exit", async ({
  page: target,
}) => {
  await open(target, "signed-in");
  const rows = target.locator('[data-terminal="console"] .xterm-rows');
  await expect(rows).toContainText("PS C:\\Users\\demo>");
  await target.locator('[data-terminal="console"] .xterm-screen').click();
  await target.keyboard.type("exit");
  await target.keyboard.press("Enter");
  const consoleTab = target.getByRole("tab", {
    name: label("desktop.rail.console"),
    exact: true,
  });
  const exited = label("desktop.session.exited", { code: 0 });
  await expect
    .poll(async () => (await consoleTab.getAttribute("aria-description")) ?? "")
    .toContain(exited);
  await target.keyboard.press("Enter");
  await expect
    .poll(async () => (await consoleTab.getAttribute("aria-description")) ?? "")
    .not.toContain(exited);
  await target.keyboard.type("echo restarted");
  await target.keyboard.press("Enter");
  await expect(rows).toContainText("restarted");
});

test("maximizing the bottom panel over the pane that holds the keyboard takes it into the panel", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  const docs = target.locator(".docs-frame");
  await expect(docs).toBeVisible();
  await docs.focus();
  await expect(docs).toBeFocused();
  await target.keyboard.press("Control+Shift+KeyK");
  const palette = target.locator(".palette");
  await palette
    .getByRole("combobox", { name: label("desktop.palette.label") })
    .fill(label("desktop.pane.maximize_panel"));
  await target.keyboard.press("Enter");
  await expect(docs).toBeHidden();
  // The view the panel's tab shows takes it: not the document, where no
  // key works, and not a pane that is no longer there.
  await expect(
    target.locator('[data-terminal="console"] textarea'),
  ).toBeFocused();
  await target.keyboard.press("Control+Shift+KeyK");
  await palette
    .getByRole("combobox", { name: label("desktop.palette.label") })
    .fill(label("desktop.pane.restore"));
  await target.keyboard.press("Enter");
  await expect(docs).toBeVisible();
});

test("the rail keeps its order: search, window toggles, shortcuts, then the panel toggle", async ({
  page: target,
}) => {
  await open(target, "signed-in");
  const names = await target
    .locator(".rail-group")
    .first()
    .getByRole("button")
    .evaluateAll((buttons) =>
      buttons.map((button) => button.getAttribute("aria-label") ?? ""),
    );
  // The packaged run reaches search by its position. The agent and the
  // documentation follow in their default layout order; the bottom panel
  // sits under the last separator.
  expect(names.map((name) => name.split(",")[0])).toEqual(
    [
      "desktop.rail.search",
      "desktop.rail.agent",
      "desktop.rail.docs",
      "desktop.home.title",
      "desktop.profile.title",
      "desktop.aeat_sync.title",
      "desktop.ledger.title",
      "workspace.declarations.destination.overview",
      "desktop.rail.more_views",
      "desktop.calendar.title",
      "desktop.rail.messages",
      "desktop.browser.title",
      "desktop.rail.aeat",
      "desktop.panel.label",
    ].map((key) => label(key)),
  );
});
