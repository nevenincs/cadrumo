import { expect, test } from "@playwright/test";
import { label } from "../support/strings";

const open = "/scenarios.html?scenario=signed-in&latency=0&bar=off";

const calls = (page: import("@playwright/test").Page) =>
  page.evaluate(() => window.__scenarioHostCalls ?? []);

test("a window the host reloaded after its page process ended says once that it recovered", async ({
  page,
}) => {
  await page.goto(`${open}&webview_recovery=reloaded`);
  const toast = page.locator('[data-slot="toast"]');
  // Literal English, so a missing catalogue key (shown as the key) fails.
  await expect(toast).toHaveText(
    "The window stopped working and was reloaded. Check your last change before you repeat it.",
  );
  await expect(toast).toHaveText(label("desktop.toast.window_recovered"));
  // The host answers only once, so the window asks only once.
  expect(
    (await calls(page)).filter((call) => call === "webviewRecovery"),
  ).toEqual(["webviewRecovery"]);
});

test("a window that failed again soon after a reload tells the person to restart Cadrumo", async ({
  page,
}) => {
  await page.goto(`${open}&webview_recovery=failed`);
  const toast = page.locator('[data-slot="toast"]');
  await expect(toast).toHaveText(
    "The window stopped again soon after it was reloaded. Restart Cadrumo.",
  );
  await expect(toast).toHaveText(label("desktop.toast.window_failed"));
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
  await expect(page.locator('[data-slot="toast"]')).toHaveText("");
});
