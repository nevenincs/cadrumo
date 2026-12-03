import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings";

// The provider status is the service's own store read and waits on nothing:
// its busy answer only means the host has not yet admitted the service, which
// takes a moment. The settings say the agent is starting, drawing each
// connection as waiting on it, and ask nothing again by time; they read again
// on the status the host publishes once the service is admitted, so the
// settings are drawn soon after.

const DRAWN_AFTER_RELEASE_MS = 600;

const pane = (target: Page) => target.locator(".settings");

const providers = (target: Page) =>
  pane(target).getByRole("region", { name: label("desktop.providers.title") });

const busyReads = async (target: Page) =>
  (await target.evaluate(() => window.__scenarioHostCalls ?? [])).filter(
    (call) => call === "providerStatusBusy",
  ).length;

test("provider settings answered busy wait without a timer and are drawn within 600 ms of the host's admission", async ({
  page: target,
}) => {
  await target.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  const door = target.locator(".pane-agent").getByRole("button", {
    name: label("desktop.agent.settings"),
  });
  await expect(door).toBeVisible();
  await target.evaluate(() =>
    window.__scenarioProviderSignIn!.holdSettingsBusy(),
  );
  await door.click();
  // The busy answer is said as the wait it is, and not asked again by time.
  await expect(
    pane(target).getByText(label("desktop.providers.agent_starting")),
  ).toBeVisible();
  expect(await busyReads(target)).toBe(1);
  await target.waitForTimeout(1_500);
  expect(await busyReads(target)).toBe(1);
  // The connections are drawn waiting on the agent; none can be opened yet.
  await expect(
    providers(target).locator(
      "[data-slot=provider-status]:not([data-status=starting])",
    ),
  ).toHaveCount(0);
  await expect(
    providers(target).locator("[data-slot=lane-expander]"),
  ).toHaveCount(0);

  const released = await target.evaluate(() => {
    window.__scenarioProviderSignIn!.releaseSettingsBusy();
    return performance.now();
  });
  await expect(
    providers(target).locator("[data-slot=lane-expander]").first(),
  ).toBeVisible({ timeout: 6_000 });
  const drawn = await target.evaluate(() => performance.now());
  expect(drawn - released).toBeLessThanOrEqual(DRAWN_AFTER_RELEASE_MS);
});
