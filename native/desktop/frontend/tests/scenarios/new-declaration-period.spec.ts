import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import type { ModeloDeclarationsListProjectionV1 } from "../../src/shell/modeloContract/modeloDeclarations";
import { MODELO_FIXTURES } from "../support/windowFixtures";

// The new-declaration dialog offers the addresses the backend serves and
// starts on the one it suggests. A modelo the backend suggests no address for
// starts with nothing chosen: the window never picks a year or a period of its
// own, so a quarterly filer is never started on the first month the list
// happens to hold, nor in the first year it happens to list.

const served = JSON.parse(
  readFileSync(new URL("declarations-en.json", MODELO_FIXTURES), "utf8"),
) as ModeloDeclarationsListProjectionV1;

const dialog = (target: Page) => target.locator(".new-declaration");

async function choose(target: Page, modelo: string, shape = "default") {
  await target.goto(
    `/scenarios.html?scenario=ledger&latency=0&bar=off&modelo=${shape}`,
  );
  await target.locator("[data-rail=declarations]").click();
  await target.locator(".declarations-page .declarations-new").click();
  await dialog(target)
    .locator(".new-declaration-modelo")
    .filter({ hasText: modelo })
    .first()
    .click();
}

test("a modelo without a served suggestion starts with no period chosen", async ({
  page: target,
}) => {
  // The backend suggests a period for every modelo it offers, so this list
  // is the served one with no suggestion for its first modelo.
  const unsuggested = served.creation_targets[0]?.modelo;
  expect(unsuggested).toBeDefined();
  await choose(target, unsuggested!, "unsuggested");
  const years = dialog(target).locator("[data-slot=segmented-control-item]");
  await expect(years).not.toHaveCount(0);
  await expect(years.and(target.locator("[aria-checked=true]"))).toHaveCount(0);
  await expect(
    dialog(target).locator(".new-declaration-period[aria-checked=true]"),
  ).toHaveCount(0);
  await expect(
    dialog(target).locator(".new-declaration-submit"),
  ).toBeDisabled();
  // The person names the year; its periods are offered, still none chosen.
  await years.last().click();
  await expect(
    dialog(target).locator(".new-declaration-period"),
  ).not.toHaveCount(0);
  await expect(
    dialog(target).locator(".new-declaration-period[aria-checked=true]"),
  ).toHaveCount(0);
  await expect(
    dialog(target).locator(".new-declaration-submit"),
  ).toBeDisabled();
});

test("the served suggestion is the period the dialog starts on", async ({
  page: target,
}) => {
  const suggested = served.creation_targets.find((x) => x.suggested);
  expect(suggested).toBeDefined();
  await choose(target, suggested!.modelo);
  await expect(
    dialog(target).locator(".new-declaration-period[aria-checked=true]"),
  ).toContainText(suggested!.period_words);
});

test("every period offered shows its deadline or why it has none", async ({
  page: target,
}) => {
  // The backend serves a deadline for each period its calendar lists and,
  // for one it does not, the reason; the window shows whichever it serves.
  const suggested = served.creation_targets.find((x) => x.suggested);
  expect(suggested).toBeDefined();
  await choose(target, suggested!.modelo);
  const offered = served.creation_targets.filter(
    (x) =>
      x.modelo === suggested!.modelo &&
      x.filing_year === suggested!.filing_year,
  );
  for (const period of offered) {
    const words = period.deadline_text ?? period.deadline_missing_words;
    expect(words).not.toBeNull();
    await expect(
      dialog(target)
        .locator(".new-declaration-period")
        .filter({ hasText: period.period_words }),
    ).toContainText(words!);
  }
});
