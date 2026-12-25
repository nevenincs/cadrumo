import { expect, test } from "@playwright/test";
import { openSettings, settingsSurface } from "../support/settings";
import { password, submit } from "../support/scenarioShell";
import { label } from "../support/strings";

test("the agent's settings stay listed while signed out and come back after the sign-in", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=signed-out&latency=0&bar=off");
  await expect(password(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await openSettings(page);
  await settingsSurface(page)
    .getByRole("navigation")
    .getByRole("button", { name: label("desktop.pane.agent"), exact: true })
    .click();
  const section = settingsSurface(page).locator(
    '[data-settings-section="agent"]',
  );
  await expect(section).toContainText(
    label("desktop.settings.agent_signed_out"),
  );
  await section
    .getByRole("button", { name: label("desktop.signin.submit"), exact: true })
    .click();
  await password(page).fill("anything");
  await submit(page).click();
  await expect(password(page)).toHaveCount(0);
  await expect(section).toBeVisible();
  await expect(section).not.toContainText(
    label("desktop.settings.agent_signed_out"),
  );
  await expect(section.locator("[data-settings-item]").first()).toBeVisible();
});
