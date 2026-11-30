import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings";
import { open, profileAction } from "../support/userProfilePage";

// Declaring the profile's setup complete: the person is asked first and told
// what it means, is told it is done, the action leaves once there is nothing
// left to finish, and a declaration the product does not take says why on the
// page.

const menu = (page: Page) =>
  page.locator(".user-profile-page").getByRole("button", {
    name: label("desktop.profile.action.menu"),
    exact: true,
  });
const completeItem = (page: Page) =>
  page.getByRole("menuitem", {
    name: label("desktop.profile.complete"),
    exact: true,
  });
const confirmation = (page: Page) =>
  page.getByRole("dialog", {
    name: label("desktop.profile.complete_confirm.title"),
    exact: true,
  });

/** Chooses the completion and answers its question with a yes. */
async function declareComplete(page: Page) {
  await profileAction(page, "desktop.profile.complete");
  await confirmation(page)
    .getByRole("button", {
      name: label("desktop.profile.complete_confirm.confirm"),
      exact: true,
    })
    .click();
}

test("choosing the completion asks first and sends nothing until answered", async ({
  page,
}) => {
  await open(page);
  await page.evaluate(() => window.__scenarioProfile!.readyToComplete());
  const before = await page.evaluate(() => window.__scenarioProfile!.writes());

  await profileAction(page, "desktop.profile.complete");
  const dialog = confirmation(page);
  await expect(dialog).toContainText(
    label("desktop.profile.complete_confirm.meaning"),
  );
  await expect(dialog).toContainText(
    label("desktop.profile.complete_confirm.after"),
  );
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(
    before,
  );

  await dialog
    .getByRole("button", { name: label("desktop.profile.cancel"), exact: true })
    .first()
    .click();
  await expect(dialog).toBeHidden();
  await expect(
    page.getByText(label("desktop.profile.setup_completed_notice")),
  ).toHaveCount(0);
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(
    before,
  );
});

test("completing the setup says so, and the action leaves with it", async ({
  page,
}) => {
  await open(page);
  await page.evaluate(() => window.__scenarioProfile!.readyToComplete());
  const before = await page.evaluate(() => window.__scenarioProfile!.writes());

  await declareComplete(page);
  await expect(
    page
      .getByRole("status")
      .getByText(label("desktop.profile.setup_completed_notice")),
  ).toBeVisible();
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(
    before + 1,
  );

  // Nothing is left to finish, so the menu no longer offers it, and no
  // second declaration is sent.
  await menu(page).click();
  await expect(
    page.getByRole("menuitem", {
      name: label("desktop.profile.action.refresh"),
      exact: true,
    }),
  ).toBeVisible();
  await expect(completeItem(page)).toHaveCount(0);
  await page.keyboard.press("Escape");
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(
    before + 1,
  );
});

test("a completion the product refuses says why and stays on offer", async ({
  page,
}) => {
  // ANTI-VACUITY: the completion notice is the settled declaration's, not
  // something every click draws.
  await open(page);
  await page.evaluate(() => window.__scenarioProfile!.readyToComplete());
  await page.evaluate(() => window.__scenarioProfile!.refuse());

  await declareComplete(page);
  await expect(
    page
      .locator(".user-profile-page")
      .getByRole("alert")
      .filter({ hasText: label("desktop.profile.refused") }),
  ).toBeVisible();
  await expect(
    page.getByText(label("desktop.profile.setup_completed_notice")),
  ).toHaveCount(0);
  await menu(page).click();
  await expect(completeItem(page)).toBeVisible();
});

test("a filled profile's banner offers the completion it waits for", async ({
  page,
}) => {
  await open(page);
  await page.evaluate(() => window.__scenarioProfile!.readyToComplete());
  const banner = page
    .locator(".user-profile-page")
    .getByRole("status")
    .filter({ hasText: label("desktop.profile.notice.incomplete") });
  await banner
    .getByRole("button", {
      name: label("desktop.profile.notice.show_details"),
      exact: true,
    })
    .click();
  // The served sentence says what is left, and its door is the act itself.
  await expect(banner).toContainText("every required detail");
  await banner
    .getByRole("button", {
      name: label("desktop.profile.complete"),
      exact: true,
    })
    .click();
  await expect(confirmation(page)).toBeVisible();
});

test("a banner says nothing of completion while a detail is missing", async ({
  page,
}) => {
  // ANTI-VACUITY: the door is the served notice's, not drawn on every
  // incomplete profile.
  await open(page);
  await expect(
    page.locator(".user-profile-page").getByRole("button", {
      name: label("desktop.profile.complete"),
      exact: true,
    }),
  ).toHaveCount(0);
});
