import { expect, type Locator, type Page } from "@playwright/test";
import { label } from "./strings";
import { PROFILE_SURNAMES } from "./profileFixture";

// The profile page as a person reaches and works it in the scenario window.

export async function open(
  page: Page,
  scenario = "user-profile",
  language = "en",
) {
  await page.goto(
    `/scenarios.html?scenario=${scenario}&latency=0&bar=off&lang=${language}`,
  );
  await page
    .locator(".rail")
    .getByRole("button", {
      name: label("desktop.profile.title", {}, language),
      exact: true,
    })
    .click();
  await expect(page.locator(".user-profile-page")).toContainText(
    PROFILE_SURNAMES,
  );
  return page.locator(".user-profile-page");
}

export const band = (page: Page) =>
  page.getByRole("region", {
    name: label("desktop.profile.censo.band"),
    exact: true,
  });

/** The one AEAT sync panel, open with the census chosen. Opening it starts
 * no pull. */
export async function expectCensusAsked(page: Page) {
  const panel = page.getByRole("dialog", {
    name: label("desktop.aeat_sync.get_from"),
    exact: true,
  });
  await expect(
    panel.getByRole("button", {
      name: label("desktop.aeat_sync.area.census.name"),
      exact: true,
    }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(0);
  return panel;
}

/** The AEAT sync panel opened for a census its readiness check refuses (a
 * NIE profile without its support number): the census is left unchosen and
 * cannot be chosen, the panel's footer says what it still needs, and no
 * census pull begins. */
export async function expectCensusRefused(page: Page) {
  const panel = page.getByRole("dialog", {
    name: label("desktop.aeat_sync.get_from"),
    exact: true,
  });
  const census = panel.getByRole("button", {
    name: label("desktop.aeat_sync.area.census.name"),
    exact: true,
  });
  await expect(census).toBeDisabled();
  await expect(census).toHaveAttribute("aria-pressed", "false");
  await expect(panel.getByRole("status")).toContainText(
    label("auth.sync.requirement.nie_support_required"),
  );
  // Asked for alone, nothing is left to get.
  await expect(panel.locator(".aeat-sync-confirm")).toBeDisabled();
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(0);
  expect(await page.evaluate(() => window.__scenarioCenso!.pulls())).toBe(0);
  return panel;
}

/** Gets the census with the AEAT sync panel that is open for it, then asks
 * for its review from the run's results, which takes over the run's pull. */
export async function reviewCensus(page: Page) {
  const panel = page.getByRole("dialog", {
    name: label("desktop.aeat_sync.get_from"),
    exact: true,
  });
  await expect(
    panel.getByRole("button", {
      name: label("desktop.aeat_sync.area.census.name"),
      exact: true,
    }),
  ).toHaveAttribute("aria-pressed", "true");
  await panel.locator(".aeat-sync-confirm").click();
  await expect(panel).toHaveCount(0);
  await page
    .getByTestId("aeat-sync-results")
    .locator('[data-area="census"]')
    .getByRole("button", {
      name: label("desktop.aeat_sync.results.census_review"),
      exact: true,
    })
    .click();
  await expect(page.locator(".user-profile-page")).toBeVisible();
}

/** Gets the census from the profile's band and asks for its review. */
export async function getCensus(page: Page) {
  await band(page)
    .getByRole("button", {
      name: label("desktop.aeat_sync.get_area", {
        area: label("desktop.aeat_sync.area.census.name"),
      }),
      exact: true,
    })
    .click();
  await reviewCensus(page);
}

/** Closes the review that opened, which leaves it waiting on the page. */
export async function putReviewAside(page: Page) {
  const review = page.getByRole("dialog", {
    name: label("desktop.profile.censo.review_title"),
  });
  await expect(review).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(review).toBeHidden();
}

/** Gets the census from the band up to a review waiting on the page. */
export async function pullToReview(page: Page) {
  await getCensus(page);
  await putReviewAside(page);
}

export const row = (profile: Locator, path: string) =>
  profile.locator(`[data-nav="${path}"]`);

export const editButton = (profile: Locator, field: string) =>
  profile.getByRole("button", {
    name: label("desktop.profile.edit_field", { field }),
    exact: true,
  });

export const save = (dialog: Locator) =>
  dialog.getByRole("button", {
    name: label("desktop.profile.save"),
    exact: true,
  });

export const aeatEditor = (page: Page) =>
  page.getByRole("dialog", {
    name: label("desktop.profile.action.aeat_access"),
    exact: true,
  });

/** Chooses an item of the profile's actions menu. */
export async function profileAction(page: Page, key: string) {
  await page
    .locator(".user-profile-page")
    .getByRole("button", {
      name: label("desktop.profile.action.menu"),
      exact: true,
    })
    .click();
  await page.getByRole("menuitem", { name: label(key), exact: true }).click();
}

export async function goToSection(page: Page, title: string) {
  await page
    .locator(".user-profile-page")
    .getByRole("button", {
      name: label("desktop.profile.sections"),
      exact: true,
    })
    .click();
  await page.getByRole("menuitem", { name: title }).click();
}
