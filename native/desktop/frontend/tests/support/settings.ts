import { expect, type Page } from "@playwright/test";
import { label } from "./strings";

export const settingsSurface = (page: Page) => page.locator(".settings");
export const settingsSearch = (page: Page, locale = "en") =>
  settingsSurface(page).getByRole("combobox", {
    name: label("desktop.settings.search", {}, locale),
  });

export async function openSettings(page: Page) {
  await page.locator('[data-rail="settings"]').click();
  await expect(settingsSurface(page)).toBeVisible();
}

export async function selectSettingsSection(
  page: Page,
  id: string,
  key: string,
  locale = "en",
) {
  const narrow = settingsSurface(page).getByRole("combobox", {
    name: label("desktop.settings.section", {}, locale),
  });
  if (await narrow.isVisible()) await narrow.selectOption(id);
  else
    await settingsSurface(page)
      .getByRole("navigation")
      .getByRole("button", { name: label(key, {}, locale), exact: true })
      .click();
  await expect(
    settingsSurface(page).locator(`[data-settings-section="${id}"]`),
  ).toBeVisible();
}
