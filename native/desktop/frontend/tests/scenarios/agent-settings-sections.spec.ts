import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings";

// The agent's provider settings say when the agent is still starting, and
// appear once it is ready.

const open = (target: Page) =>
  target.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");

const providers = (target: Page) =>
  target
    .locator(".settings")
    .getByRole("region", { name: label("desktop.providers.title") });

test("provider settings answered busy while the agent starts say so, and appear once it is ready", async ({
  page,
}) => {
  await open(page);
  await page.evaluate(() =>
    window.__scenarioProviderSignIn!.failNextSettingsRead({ code: "busy" }),
  );
  await page
    .locator(".pane-agent")
    .getByRole("button", { name: label("desktop.agent.settings") })
    .click();
  // Not a failure to retry: the agent is starting, and the settings come.
  await expect(
    page
      .locator(".settings")
      .getByRole("status")
      .filter({ hasText: label("desktop.providers.agent_starting") }),
  ).toBeVisible();
  await expect(
    page.locator(".settings").getByText(label("desktop.providers.load_failed")),
  ).toHaveCount(0);
  await page.evaluate(() =>
    window.__scenarioAgentPublishStatus?.({ state: "starting" }),
  );
  await page.evaluate(() => window.__scenarioAgentPublishStatus?.());
  await expect(
    providers(page).locator("[data-slot=lane-expander]").first(),
  ).toBeVisible();
});
