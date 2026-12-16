import { expect, test, type Locator, type Page } from "@playwright/test";
import { openCalendar } from "../support/scenarioRail";
import { label } from "../support/strings";
import { profileStated } from "../support/profileFixture";
import {
  open,
  band,
  row,
  save,
  aeatEditor,
  expectCensusAsked,
  getCensus,
  pullToReview,
} from "../support/userProfilePage";

// The profile page's Censo review: prerequisites, approval before save, uncertain starts and late readiness.

test("Censo checks saved prerequisites and sets up the missing identity in the one configurator", async ({
  page,
}) => {
  await open(page);
  const region = band(page);
  await expect(region).toContainText(
    label("auth.sync.requirement.profile_tax_id_required"),
  );
  await expect(
    region.getByRole("button", {
      name: label("desktop.aeat_sync.get_area", {
        area: label("desktop.aeat_sync.area.census.name"),
      }),
      exact: true,
    }),
  ).toHaveCount(0);
  await region
    .getByRole("button", {
      name: label("desktop.profile.censo.setup"),
      exact: true,
    })
    .click();
  const editor = aeatEditor(page);
  await editor
    .getByLabel("Tax ID (NIF/NIE/CIF)", { exact: true })
    .fill("X0001500M");
  await editor
    .getByLabel("Authentication method", { exact: true })
    .selectOption("clave_movil");
  await editor
    .getByLabel("Cl@ve Móvil route", { exact: true })
    .selectOption("qr");
  await save(editor).click();
  await expect(editor).toHaveCount(0);
  await expect(region).not.toContainText(
    label("auth.sync.requirement.profile_tax_id_required"),
  );
  await expect(region).not.toContainText(
    label("auth.sync.requirement.auth_method_required"),
  );
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(0);
});

test("the band's button opens the one AEAT sync panel with the census chosen", async ({
  page,
}) => {
  await open(page, "censo-ready");
  await band(page)
    .getByRole("button", {
      name: label("desktop.aeat_sync.get_area", {
        area: label("desktop.aeat_sync.area.census.name"),
      }),
      exact: true,
    })
    .click();
  await expectCensusAsked(page);
});

test("a Censo review is shown on the details it changes and saves only after approval", async ({
  page,
}) => {
  const profile = await open(page, "censo-ready");
  const started = Date.now();
  const region = band(page);
  await pullToReview(page);
  await expect(
    region.getByRole("button", {
      name: label("desktop.profile.censo.review_count", { count: 10 }),
    }),
  ).toBeVisible();
  const address = row(profile, "contact.fiscal_address");
  await expect(address).toContainText("Calle Nueva 1");
  await expect(address).toContainText(label("desktop.profile.censo.preserve"));
  await expect(
    profile.getByText(label("desktop.profile.censo.preserve"), { exact: true }),
  ).toHaveCount(2);
  const cadastral = row(profile, "contact.fiscal_address_cadastral_reference");
  await expect(cadastral).toContainText(label("desktop.profile.censo.adopt"));
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(0);
  console.log(
    JSON.stringify({
      benchmark: "censo_browser_review",
      elapsed_ms: Date.now() - started,
    }),
  );
  await region
    .getByRole("button", {
      name: label("desktop.profile.censo.apply"),
      exact: true,
    })
    .click();
  await expect(region).toContainText(label("desktop.profile.censo.done"));
  await expect(cadastral).toContainText("1234567UF7613S0001AB");
  await expect(
    cadastral.getByTitle(label("desktop.profile.censo.source")),
  ).toBeVisible();
  // The address the review preserved is the one the profile already held.
  await expect(address).toContainText(profileStated("contact.fiscal_address"));
  await expect(address).not.toContainText("Calle Nueva 1");
  // The eight values the review adopts, and nothing it preserved.
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(8);
  await region
    .getByRole("button", {
      name: label("desktop.profile.dismiss"),
      exact: true,
    })
    .click();
  await expect(
    region.getByRole("button", {
      name: label("desktop.aeat_sync.get_area", {
        area: label("desktop.aeat_sync.area.census.name"),
      }),
      exact: true,
    }),
  ).toBeEnabled();
});

test("an uncertain Censo start is not silently retried", async ({ page }) => {
  await open(page, "censo-uncertain");
  const region = band(page);
  const pull = region.getByRole("button", {
    name: label("desktop.aeat_sync.get_area", {
      area: label("desktop.aeat_sync.area.census.name"),
    }),
    exact: true,
  });
  await getCensus(page);
  await expect(region).toContainText(
    label("desktop.profile.censo.unknown_start"),
  );
  await region
    .getByRole("button", {
      name: label("desktop.profile.refresh"),
      exact: true,
    })
    .click();
  await expect(region).toContainText(
    label("desktop.profile.censo.unknown_start"),
  );
  await expect(pull).toHaveCount(0);
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(1);
});

test("an initially unknown status recovers the admitted operation", async ({
  page,
}) => {
  await open(page, "censo-initial-unknown");
  const region = band(page);
  // The run has not reached its census item, so the pull is the one the
  // page's own start begins.
  await page.evaluate(() => {
    window.__scenarioCenso!.begin = () => undefined;
  });
  await getCensus(page);
  await expect(region).toContainText(label("desktop.profile.censo.unknown"));
  await page.evaluate(() => window.__scenarioCenso!.releaseStatus());
  await expect(region).toContainText(
    label("desktop.profile.censo.review_count", { count: 10 }),
  );
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(1);
});

test("a late readiness check does not erase a profile refusal", async ({
  page,
}) => {
  await open(page, "censo-refused");
  const region = band(page);
  // The run has not reached its census item, so the pull is the one the
  // page's own start begins.
  await page.evaluate(() => {
    window.__scenarioCenso!.begin = () => undefined;
  });
  await getCensus(page);
  await expect(region).toContainText(
    label("desktop.profile.censo.profile_mismatch"),
  );
  await page.evaluate(() => window.__scenarioCenso!.holdReadiness());
  await region
    .getByRole("button", {
      name: label("desktop.profile.refresh"),
      exact: true,
    })
    .click();
  // Asked again from the run's results, which still offer the review: the
  // AEAT sync panel would wait on the held check before getting the census.
  await page.locator('[data-rail="messages"]').click();
  await page
    .getByTestId("aeat-sync-results")
    .locator('[data-area="census"]')
    .getByRole("button", {
      name: label("desktop.aeat_sync.results.census_review"),
      exact: true,
    })
    .click();
  await expect(page.locator(".user-profile-page")).toBeVisible();
  await expect(region).toContainText(
    label("desktop.profile.censo.profile_mismatch"),
  );
  const checks = await page.evaluate(() =>
    window.__scenarioCenso!.readinessChecks(),
  );
  await page.evaluate(() => window.__scenarioCenso!.releaseReadiness());
  await expect
    .poll(() => page.evaluate(() => window.__scenarioCenso!.readinessChecks()))
    .toBeGreaterThan(checks);
  await expect(region).toContainText(
    label("desktop.profile.censo.profile_mismatch"),
  );
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(2);
});

test("the profile page reads a pull it was left from before it offers another", async ({
  page,
}) => {
  await open(page, "censo-ready");
  const region = band(page);
  const pull = region.getByRole("button", {
    name: label("desktop.aeat_sync.get_area", {
      area: label("desktop.aeat_sync.area.census.name"),
    }),
    exact: true,
  });
  const review = region.getByRole("button", {
    name: label("desktop.profile.censo.review_count", { count: 10 }),
  });
  await pullToReview(page);
  await expect(review).toBeVisible();
  const rail = page.locator(".rail");
  await openCalendar(page);
  await page
    .getByRole("button", { name: label("desktop.navigation.leave.discard") })
    .click();
  await expect(page.locator(".user-profile-page")).not.toBeVisible();
  // Back on the page while the host's answer is on its way: nothing can be
  // started until it comes.
  await page.evaluate(() => window.__scenarioCenso!.holdStatus());
  await rail
    .getByRole("button", { name: label("desktop.profile.title"), exact: true })
    .click();
  await expect(pull).toBeDisabled();
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(1);
  await page.evaluate(() => window.__scenarioCenso!.releaseStatus());
  await expect(review).toBeVisible();
  await expect(pull).toHaveCount(0);
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(1);
  expect(await page.evaluate(() => window.__scenarioCenso!.pulls())).toBe(1);
});

test("discarding Censo changes does not write profile data", async ({
  page,
}) => {
  await open(page, "censo-ready");
  const region = band(page);
  await pullToReview(page);
  await region
    .getByRole("button", {
      name: label("desktop.profile.censo.reject"),
      exact: true,
    })
    .click();
  await expect(region).toContainText(label("desktop.profile.censo.stopped"));
  await expect(page.locator(".user-profile-page")).not.toContainText(
    "Calle Nueva 1",
  );
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(0);
});

test("Censo progress notifications coalesce without starting another pull", async ({
  page,
}) => {
  await open(page, "censo-ready");
  const region = band(page);
  await pullToReview(page);
  await expect(page.locator(".user-profile-page")).toContainText(
    "Calle Nueva 1",
  );
  await expect
    .poll(() => page.evaluate(() => window.__scenarioCenso!.statuses()))
    .toBeGreaterThan(0);
  const before = await page.evaluate(() => window.__scenarioCenso!.statuses());
  await page.evaluate(() => window.__scenarioCenso!.burst());
  await expect
    .poll(() => page.evaluate(() => window.__scenarioCenso!.statuses()))
    .toBe(before + 2);
  expect(await page.evaluate(() => window.__scenarioCenso!.starts())).toBe(1);
  await expect(
    region.getByRole("button", {
      name: label("desktop.profile.censo.apply"),
      exact: true,
    }),
  ).toBeEnabled();
});

test("the Censo review lists every proposed value beside the profile's and saves from the list", async ({
  page,
}) => {
  await open(page, "censo-ready");
  const region = band(page);
  await pullToReview(page);
  await region
    .getByRole("button", {
      name: label("desktop.profile.censo.review_count", { count: 10 }),
    })
    .click();
  const review = page.getByRole("dialog", {
    name: label("desktop.profile.censo.review_title"),
  });
  await expect(review).toBeVisible();
  // No field editor opens in its place.
  await expect(page.getByRole("dialog")).toHaveCount(1);
  const fields = review.locator("[data-censo-field]");
  await expect(fields).toHaveCount(11);

  const address = review.locator('[data-censo-field="contact.fiscal_address"]');
  await expect(address.locator('[data-part="current"]')).toHaveText(
    profileStated("contact.fiscal_address"),
  );
  await expect(address.locator('[data-part="incoming"]')).toHaveText(
    "Calle Nueva 1, Málaga",
  );
  await expect(address.locator('[data-part="outcome"]')).toHaveText(
    label("desktop.profile.censo.preserve"),
  );

  const office = review.locator(
    '[data-censo-field="censo.aeat_administracion_name"]',
  );
  await expect(office.locator('[data-part="current"]')).toHaveText(
    label("desktop.profile.not_set"),
  );
  await expect(office.locator('[data-part="incoming"]')).toHaveText(
    "OFICINA EJEMPLO",
  );
  await expect(office.locator('[data-part="outcome"]')).toHaveText(
    label("desktop.profile.censo.adopt"),
  );

  // What AEAT did not state is shown as such, not as an empty value to save.
  const ended = review.locator('[data-censo-field="censo.activity_end_date"]');
  await expect(ended.locator('[data-part="outcome"]')).toHaveText(
    label("desktop.profile.censo.absent"),
  );

  // Every value the read states has its own choice, from the host's proposal.
  await expect(
    review.locator('[data-part="choice"] [role="group"]'),
  ).toHaveCount(10);
  await expect(
    office.getByRole("button", {
      name: label("desktop.profile.censo.choice_accept"),
      exact: true,
    }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(ended.locator('[data-part="choice"] button')).toHaveCount(0);
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(0);
  await review
    .getByRole("button", {
      name: label("desktop.profile.censo.apply"),
      exact: true,
    })
    .click();
  await expect(review).toBeHidden();
  await expect(region).toContainText(label("desktop.profile.censo.done"));
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(8);
});

async function openReview(page: Page) {
  const profile = await open(page, "censo-ready");
  const region = band(page);
  await pullToReview(page);
  await region
    .getByRole("button", {
      name: label("desktop.profile.censo.review_count", { count: 10 }),
    })
    .click();
  const review = page.getByRole("dialog", {
    name: label("desktop.profile.censo.review_title"),
  });
  await expect(review).toBeVisible();
  return { profile, region, review };
}
const choice = (review: Locator, path: string, which: "accept" | "reject") =>
  review
    .locator(`[data-censo-field="${path}"] [data-part="choice"]`)
    .getByRole("button", {
      name: label(
        which === "accept"
          ? "desktop.profile.censo.choice_accept"
          : "desktop.profile.censo.choice_reject",
      ),
      exact: true,
    });

test("rejecting one proposed value saves only the accepted ones", async ({
  page,
}) => {
  const { profile, region, review } = await openReview(page);
  const path = "censo.aeat_administracion_name";
  await choice(review, path, "reject").click();
  await expect(choice(review, path, "reject")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(choice(review, path, "accept")).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  await expect(
    review.locator(`[data-censo-field="${path}"] [data-part="outcome"]`),
  ).toHaveText(label("desktop.profile.censo.preserve"));
  // The other values keep the host's proposal.
  await expect(
    choice(review, "censo.activity_start_date", "accept"),
  ).toHaveAttribute("aria-pressed", "true");
  await review
    .getByRole("button", {
      name: label("desktop.profile.censo.apply"),
      exact: true,
    })
    .click();
  await expect(review).toBeHidden();
  await expect(region).toContainText(label("desktop.profile.censo.done"));
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(7);
  await expect(row(profile, path)).not.toContainText("OFICINA EJEMPLO");
  await expect(
    row(profile, "contact.fiscal_address_cadastral_reference"),
  ).toContainText("1234567UF7613S0001AB");
});

test("Aceptar todo accepts every proposed value, including those the host kept", async ({
  page,
}) => {
  const { profile, region, review } = await openReview(page);
  await review
    .getByRole("button", {
      name: label("desktop.profile.censo.accept_all"),
      exact: true,
    })
    .click();
  await expect(
    choice(review, "contact.fiscal_address", "accept"),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(
    review.locator(
      '[data-censo-field="contact.fiscal_address"] [data-part="outcome"]',
    ),
  ).toHaveText(label("desktop.profile.censo.adopt"));
  await review
    .getByRole("button", {
      name: label("desktop.profile.censo.apply"),
      exact: true,
    })
    .click();
  await expect(region).toContainText(label("desktop.profile.censo.done"));
  // All ten values the read states, the two the host kept among them.
  expect(await page.evaluate(() => window.__scenarioProfile!.writes())).toBe(
    10,
  );
  await expect(row(profile, "contact.fiscal_address")).toContainText(
    "Calle Nueva 1",
  );
});
