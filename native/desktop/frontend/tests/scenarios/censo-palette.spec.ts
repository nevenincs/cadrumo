import { expect, test, type Page } from "@playwright/test";
import { openCalendar } from "../support/scenarioRail";
import { label } from "../support/strings";
import { PROFILE_SURNAMES } from "../support/profileFixture";
import {
  expectCensusAsked,
  putReviewAside,
  reviewCensus,
} from "../support/userProfilePage";

async function openApp(page: Page, scenario = "censo-ready") {
  await page.goto(`/scenarios.html?scenario=${scenario}&latency=0&bar=off`);
  await expect(page.locator(".rail")).toBeVisible();
  // Any page but the profile: the census pull is asked for from there.
  await openCalendar(page);
  await expect(page.locator(".user-profile-page")).not.toBeVisible();
}

const band = (page: Page) =>
  page.getByRole("region", {
    name: label("desktop.profile.censo.band"),
    exact: true,
  });

const palette = (page: Page) =>
  page.getByRole("dialog", { name: label("desktop.palette.label") });

const pullOption = (page: Page) =>
  palette(page).getByRole("option", {
    name: label("desktop.aeat_sync.get_area", {
      area: label("desktop.aeat_sync.area.census.name"),
    }),
    exact: true,
  });

const confirmation = (page: Page) =>
  page.getByRole("dialog", {
    name: label("desktop.profile.censo.title"),
    exact: true,
  });

async function chooseFromPalette(page: Page) {
  await page.keyboard.press("Control+k");
  await expect(palette(page)).toBeVisible();
  await page.keyboard.type("census");
  await expect(pullOption(page)).toHaveCount(1);
  await pullOption(page).click();
}

test("the palette opens the one AEAT sync panel with the census chosen, from a page that is not the profile", async ({
  page,
}) => {
  await openApp(page);
  await chooseFromPalette(page);
  await expectCensusAsked(page);
});

test("choosing it again while a pull awaits review reattaches and does not pull again", async ({
  page,
}) => {
  await openApp(page);
  await chooseFromPalette(page);
  await reviewCensus(page);
  await putReviewAside(page);
  const review = band(page).getByRole("button", {
    name: label("desktop.profile.censo.review_count", { count: 10 }),
  });
  await expect(review).toBeVisible();
  // The panel is on another page: leaving a review not answered asks first.
  await chooseFromPalette(page);
  await page
    .getByRole("button", { name: label("desktop.navigation.leave.discard") })
    .click();
  await reviewCensus(page);
  await putReviewAside(page);
  await expect(review).toBeVisible();
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(1);
  expect(await page.evaluate(() => window.__scenarioCenso!.pulls())).toBe(1);
});

test("a pull the check refuses is explained by the band and not started", async ({
  page,
}) => {
  await openApp(page, "censo-nie");
  await chooseFromPalette(page);
  await expect(band(page)).toBeVisible();
  await expect(confirmation(page)).toHaveCount(0);
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(0);
});

test("a pull the AEAT data run began is the one the palette reattaches to", async ({
  page,
}) => {
  await openApp(page, "censo-running");
  await page.evaluate(() => window.__scenarioCenso!.begin());
  await chooseFromPalette(page);
  // The review asked from the results asks the host to start, which answers
  // with that pull.
  await reviewCensus(page);
  await expect(
    band(page).getByText(label("desktop.profile.censo.reading")),
  ).toBeVisible();
  expect(await page.evaluate(() => window.__scenarioCenso!.pulls())).toBe(1);
  // The pull that went on meanwhile reaches its review in the same band.
  await page.evaluate(() => window.__scenarioCenso!.reachReview());
  await expect(
    band(page).getByRole("button", {
      name: label("desktop.profile.censo.review_count", { count: 10 }),
    }),
  ).toBeVisible();
  expect(await page.evaluate(() => window.__scenarioCenso!.pulls())).toBe(1);
});

test("choosing it after leaving a review reads that pull first and starts no second", async ({
  page,
}) => {
  await openApp(page);
  await chooseFromPalette(page);
  await reviewCensus(page);
  await putReviewAside(page);
  const review = band(page).getByRole("button", {
    name: label("desktop.profile.censo.review_count", { count: 10 }),
  });
  await expect(review).toBeVisible();
  // Leaving the profile page loses sight of the pull, not the pull.
  await openCalendar(page);
  await page
    .getByRole("button", { name: label("desktop.navigation.leave.discard") })
    .click();
  await expect(page.locator(".user-profile-page")).not.toBeVisible();
  // The host's answer is on its way when the person asks again.
  await page.evaluate(() => window.__scenarioCenso!.holdStatus());
  const checks = await page.evaluate(() =>
    window.__scenarioCenso!.readinessChecks(),
  );
  await chooseFromPalette(page);
  await reviewCensus(page);
  await expect(page.locator(".user-profile-page")).toContainText(
    PROFILE_SURNAMES,
  );
  await expect
    .poll(() => page.evaluate(() => window.__scenarioCenso!.readinessChecks()))
    .toBeGreaterThan(checks);
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(1);
  await page.evaluate(() => window.__scenarioCenso!.releaseStatus());
  await putReviewAside(page);
  await expect(review).toBeVisible();
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(1);
  expect(await page.evaluate(() => window.__scenarioCenso!.pulls())).toBe(1);
});

test("cancelling the panel starts no pull", async ({ page }) => {
  await openApp(page);
  await chooseFromPalette(page);
  const panel = await expectCensusAsked(page);
  await panel
    .getByRole("button", {
      name: label("desktop.aeat_sync.before.cancel"),
      exact: true,
    })
    .click();
  await expect(panel).toHaveCount(0);
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(0);
});
