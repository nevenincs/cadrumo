import { expect, test } from "@playwright/test";
import { seedLayout } from "./support/layout";
import { openLogFilters, openPanelTab, panelToggle } from "./support/panel";
import { label } from "./support/strings";
import { signInHost, signInState } from "./support/desktopShell";

test.beforeEach(async ({ page: target }) => {
  // Start each test from the default layout, once: a reload inside a test must
  // still see what that test stored.
  await target.addInitScript(() => {
    if (sessionStorage.getItem("layout-cleared")) return;
    localStorage.clear();
    sessionStorage.setItem("layout-cleared", "1");
  });
});

test("a saved open and maximized TUI is not brought back; the rest of the arrangement stands", async ({
  page,
}) => {
  // Saved by a window that still embedded the TUI.
  await seedLayout(page, {
    prefs: { fontSize: "large", orientation: "column", order: "tui" },
    layout: {
      page: "docs",
      docsShown: true,
      tuiShown: true,
      maximized: "tui",
      splitRatio: 0.7,
      agentRatio: 0.3,
    },
  });
  await signInHost(page);
  await expect(
    page.getByLabel(label("desktop.signin.password"), { exact: true }),
  ).toBeVisible();
  await page.evaluate(() =>
    Object.assign(
      (window as unknown as { __signInTest: object }).__signInTest,
      { submitCode: "" },
    ),
  );
  await page
    .getByLabel(label("desktop.signin.password"), { exact: true })
    .fill("secret");
  await page
    .getByRole("button", { name: label("desktop.signin.submit"), exact: true })
    .click();
  await expect(page.getByLabel(label("desktop.signin.password"))).toHaveCount(
    0,
  );
  // Signed in, nothing is maximized and no TUI is drawn or started; the
  // documentation, sizes and font size saved stand, and what was the TUI's
  // is not written back.
  await expect(page.locator(".pane-docs")).toBeVisible();
  await expect(page.locator(".pane-tui")).toHaveCount(0);
  await expect
    .poll(() =>
      page.evaluate(() => {
        const state = JSON.parse(localStorage.getItem("cadrumo-shell-layout")!);
        return [
          Object.hasOwn(state.layout, "tuiShown"),
          state.layout.maximized,
          Object.hasOwn(state.layout, "splitRatio"),
          state.layout.agentRatio,
          Object.hasOwn(state.prefs, "orientation"),
          Object.hasOwn(state.prefs, "order"),
          state.prefs.fontSize,
        ];
      }),
    )
    .toEqual([false, null, false, 0.3, false, false, "large"]);
  expect((await signInState(page)).terminalStarts).not.toContain("tui");
});

test("terminal cursor replies survive output arriving before session opening completes", async ({
  page,
}) => {
  await signInHost(page);
  await page.evaluate(() => {
    Object.assign(
      (window as unknown as { __signInTest: object }).__signInTest,
      {
        submitCode: "",
        deferKind: "console",
      },
    );
  });
  await page
    .getByLabel(label("desktop.signin.password"), { exact: true })
    .fill("secret á漢");
  await page
    .getByRole("button", { name: label("desktop.signin.submit"), exact: true })
    .click();
  await expect(page.getByLabel(label("desktop.signin.password"))).toHaveCount(
    0,
  );
  await openPanelTab(page, "console");
  await expect
    .poll(async () => (await signInState(page)).terminalStarts)
    .toContain("console");
  // Let xterm consume the cursor query while the host still holds the open reply.
  await page.evaluate(async () => {
    await new Promise<void>((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
    );
    (
      window as unknown as { __signInTest: { releaseTerminal: () => void } }
    ).__signInTest.releaseTerminal();
  });
  await expect
    .poll(async () => (await signInState(page)).terminalWrites)
    .toEqual(["\u001b[1;1R"]);
});

for (const [severity, value] of [
  ["DEBUG", "0"],
  ["INFO", "1"],
  ["ERROR", "3"],
] as const) {
  test(`the log view starts and resets at the host's ${severity} level`, async ({
    page,
  }) => {
    await signInHost(page, false, false, false, true, severity);
    await page.keyboard.press("ControlOrMeta+Shift+KeyL");
    await openLogFilters(page);
    const selector = page.getByLabel(label("desktop.logs.minimum_level"));
    await expect(selector).toHaveValue(value);
    await selector.selectOption("2");
    await page.keyboard.press("Escape");
    await page.keyboard.press("ControlOrMeta+Shift+KeyK");
    await page.locator("[cmdk-input]").fill(label("desktop.action.logs_reset"));
    await page
      .locator("[cmdk-item]")
      .filter({ hasText: label("desktop.action.logs_reset") })
      .click();
    await openLogFilters(page);
    await expect(selector).toHaveValue(value);
  });
}

test("a package without documentation says so and keeps every terminal working", async ({
  page: target,
}) => {
  await signInHost(target, true, false, false, false);
  await expect(target.locator(".pane-docs")).toContainText(
    label("desktop.docs.not_bundled"),
  );
  await expect(target.locator(".pane-docs")).not.toContainText(
    /built|compiled|Everything else works/,
  );
  await target.keyboard.press("Escape");
  await expect(target.locator(".docs-frame")).toHaveCount(0);
  await target.keyboard.press("Escape");
  for (const kind of ["console", "python"] as const) {
    await openPanelTab(target, kind);
    await expect(
      target.locator(`[data-terminal="${kind}"]`).locator("textarea"),
    ).toBeFocused();
  }
  expect((await signInState(target)).terminalStarts).toEqual([
    "console",
    "python",
  ]);
});

test("optional terminals start on first opening and survive hiding and switching", async ({
  page: target,
}) => {
  await signInHost(target);
  await expect(target.locator(".sign-in")).toBeVisible();
  expect((await signInState(target)).terminalStarts).toEqual([]);
  await expect(target.locator("section.panel")).toBeHidden();
  await expect(target.locator(".xterm")).toHaveCount(0);
  await target.keyboard.press("Escape");
  for (const kind of ["console", "python"] as const) {
    await openPanelTab(target, kind);
    const pane = target.locator(`[data-terminal="${kind}"]`);
    await expect(pane.locator("textarea")).toBeFocused();
    await expect(pane.locator(".xterm")).toHaveCount(1);
    await pane.locator(".xterm").evaluate((element) => {
      element.setAttribute("data-session-marker", "retained");
    });
    await panelToggle(target).click();
    await expect(pane).toBeHidden();
    await expect(pane.locator("textarea")).not.toBeFocused();
  }
  for (const kind of ["console", "python"] as const) {
    await openPanelTab(target, kind);
    const pane = target.locator(`[data-terminal="${kind}"]`);
    await expect(pane.locator("textarea")).toBeFocused();
    await expect(pane.locator(".xterm")).toHaveAttribute(
      "data-session-marker",
      "retained",
    );
  }
  expect((await signInState(target)).terminalStarts).toEqual([
    "console",
    "python",
  ]);
  expect((await signInState(target)).terminalCloses).toBe(0);
});

test("a previously open panel restores its visibility and chosen tab", async ({
  page: target,
}) => {
  await target.addInitScript(() => {
    localStorage.setItem(
      "cadrumo-shell-layout",
      JSON.stringify({ layout: { panelOpen: true, tab: "python" } }),
    );
  });
  await signInHost(target);
  await expect(target.locator(".sign-in")).toBeVisible();
  await target.keyboard.press("Escape");
  await expect(target.locator("section.panel")).toBeVisible();
  await expect
    .poll(async () => (await signInState(target)).terminalStarts)
    .toEqual(["python"]);
  await expect(target.locator('[data-terminal="console"] .xterm')).toHaveCount(
    0,
  );
  await expect(
    target.getByRole("tab", { name: label("desktop.rail.python") }),
  ).toHaveAttribute("aria-selected", "true");
});
