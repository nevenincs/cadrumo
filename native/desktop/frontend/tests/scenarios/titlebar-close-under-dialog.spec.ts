import { expect, test } from "@playwright/test";
import { label } from "../support/strings";

test("the window close control stays in the accessibility tree under a dialog", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=signed-out&latency=0");
  await expect(page.locator(".sign-in")).toBeVisible();
  await expect(
    page.getByRole("button", {
      name: label("desktop.titlebar.close"),
      exact: true,
    }),
  ).toBeVisible();
});
