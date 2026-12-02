import { expect, test } from "@playwright/test";
import { open, row, save } from "../support/userProfilePage";

// A profile date reads in the host's words, and a detail's Save never closes its dialog without saving.

test("a saved birth date reads in the host's words, not as stored text", async ({
  page,
}) => {
  const profile = await open(page);
  const birth = row(profile, "renta_taxpayer.birth_date");
  const dialog = page.getByRole("dialog", { name: "Birth date", exact: true });
  await birth.focus();
  await page.keyboard.press("Enter");
  await dialog.getByLabel("Birth date", { exact: true }).fill("1985-04-15");
  await save(dialog).click();
  await expect(dialog).toHaveCount(0);
  await expect(birth).toContainText("Apr 15, 1985");
  await expect(birth).not.toContainText("1985-04-15");
});

test("a detail's Save stays disabled while its field is empty or unchanged, and never closes silently", async ({
  page,
}) => {
  const profile = await open(page);
  const birth = row(profile, "renta_taxpayer.birth_date");
  const dialog = page.getByRole("dialog", { name: "Birth date", exact: true });
  const field = dialog.getByLabel("Birth date", { exact: true });
  const writes = () => page.evaluate(() => window.__scenarioProfile!.writes());
  await birth.focus();
  await page.keyboard.press("Enter");
  await expect(dialog).toBeVisible();

  await expect(save(dialog)).toBeDisabled();
  await field.fill("1985-04-15");
  await expect(save(dialog)).toBeEnabled();
  await field.fill("");
  await expect(save(dialog)).toBeDisabled();
  await field.press("Enter");
  await expect(dialog).toBeVisible();
  expect(await writes()).toBe(0);

  await field.fill("1985-04-15");
  await save(dialog).click();
  await expect(dialog).toHaveCount(0);
  expect(await writes()).toBe(1);

  await birth.focus();
  await page.keyboard.press("Enter");
  await expect(dialog).toBeVisible();
  await expect(save(dialog)).toBeDisabled();
  await page.keyboard.press("Escape");
});
