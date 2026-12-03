import { expect, test } from "@playwright/test";
import { open, row } from "../support/userProfilePage";

// A coded profile choice is offered in words; the stored code is only the option's hidden value.

const CODED = [
  { path: "renta_taxpayer.marital_status" },
  { path: "renta_filing.declaration_type" },
];

for (const { path } of CODED) {
  test(`the ${path} options read as words, never as a bare or prefixed code`, async ({
    page,
  }) => {
    const profile = await open(page);
    await row(profile, path).scrollIntoViewIfNeeded();
    await row(profile, path).focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog").last();
    const select = dialog.getByRole("combobox");
    await expect(select).toBeVisible();
    const options = await select.locator("option").evaluateAll((all) =>
      all.map((option) => ({
        value: (option as HTMLOptionElement).value,
        text: (option.textContent ?? "").trim(),
      })),
    );
    const coded = options.filter((option) => option.value !== "");
    expect(coded.length).toBeGreaterThanOrEqual(2);
    for (const option of coded) {
      expect(option.text).not.toBe(option.value);
      expect(option.text).not.toMatch(/^\d+\s*[-–]/);
      expect(option.text).toMatch(/\p{L}{3,}/u);
    }
  });
}
