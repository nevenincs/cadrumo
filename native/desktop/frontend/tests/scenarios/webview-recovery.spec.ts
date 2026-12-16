import { expect, test } from "@playwright/test";
import { label } from "../support/strings";

const open = "/scenarios.html?scenario=signed-in&latency=0&bar=off";

const calls = (page: import("@playwright/test").Page) =>
  page.evaluate(() => window.__scenarioHostCalls ?? []);

test("a window the host reloaded after its page process ended says it recovered until dismissed", async ({
  page,
}) => {
  await page.goto(`${open}&webview_recovery=reloaded`);
  await page.locator(".window-status-chip").click();
  const notice = page.locator('[data-slot="window-recovery"]');
  // Literal English, so a missing catalogue key (shown as the key) fails.
  await expect(notice).toContainText(
    "The window stopped working and was reloaded. Check your last change before you repeat it.",
  );
  await expect(notice).toContainText(label("desktop.toast.window_recovered"));
  // It outlasts the transient toast, which another notice would replace.
  await page.waitForTimeout(3000);
  await expect(notice).toBeVisible();
  await expect(page.locator('[data-slot="toast"]')).toHaveText("");
  // The host answers only once, so the window asks only once.
  expect(
    (await calls(page)).filter((call) => call === "webviewRecovery"),
  ).toEqual(["webviewRecovery"]);
  await notice
    .getByRole("button", { name: label("desktop.browser.notice.dismiss") })
    .click();
  await expect(notice).toHaveCount(0);
});

test("a window that failed again soon after a reload tells the person to restart Cadrumo", async ({
  page,
}) => {
  await page.goto(`${open}&webview_recovery=failed`);
  await page.locator(".window-status-chip").click();
  const notice = page.locator('[data-slot="window-recovery"]');
  await expect(notice).toContainText(
    "The window stopped again soon after it was reloaded. Restart Cadrumo.",
  );
  await expect(notice).toContainText(label("desktop.toast.window_failed"));
  await expect(
    page
      .getByRole("alert")
      .filter({ hasText: label("desktop.toast.window_failed") }),
  ).toHaveCount(1);
});

test("a window the host did not reload says nothing about recovery", async ({
  page,
}) => {
  await page.goto(open);
  await expect
    .poll(async () => (await calls(page)).includes("webviewRecovery"))
    .toBe(true);
  await expect(
    page.getByRole("button", {
      name: label("desktop.rail.settings"),
      exact: true,
    }),
  ).toBeVisible();
  await expect(page.locator('[data-slot="window-recovery"]')).toHaveCount(0);
});
