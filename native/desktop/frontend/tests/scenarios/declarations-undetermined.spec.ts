import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import type { ModeloDeclarationsListProjectionV1 } from "../../src/shell/modeloContract/modeloDeclarations";
import { label } from "../support/strings";
import { MODELO_FIXTURES } from "../support/windowFixtures";

// The Declarations page counts what the read model says is owed, and apart
// from it the obligations the profile cannot yet decide, in the words the
// read model serves. Choosing an undetermined row names the profile fields
// whose answer decides it, each a door to its own field.

const page = (target: Page) => target.locator(".declarations-page");
const dataRows = (target: Page) =>
  page(target).getByRole("grid").locator("[data-kind=data]");

/** The list the scenario answers, as the application read it. */
const listed = () =>
  JSON.parse(
    readFileSync(new URL("declarations-en.json", MODELO_FIXTURES), "utf8"),
  ) as ModeloDeclarationsListProjectionV1;

async function openDeclarations(target: Page) {
  await target.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  await target.locator("[data-rail=declarations]").click();
  await expect(dataRows(target).first()).toBeVisible();
}

test("the to-do count is the read model's owed count, the undetermined ones counted apart", async ({
  page: target,
}) => {
  const read = listed();
  await openDeclarations(target);
  const todo = page(target).locator(".declarations-view [value=todo]");
  await expect(todo).toContainText(String(read.pending_count));
  const undetermined = page(target).locator(".declarations-undetermined");
  if (read.undetermined_count_words === null) {
    await expect(undetermined).toHaveCount(0);
  } else {
    await expect(undetermined).toContainText(read.undetermined_count_words);
  }
});

test("an undetermined row names each field it waits on, with a door to that field", async ({
  page: target,
}) => {
  const waiting = listed().rows.find((row) => row.profile_questions.length > 0);
  if (waiting === undefined) {
    throw new Error(
      "the scenario's list serves no undetermined row naming a profile field",
    );
  }
  await openDeclarations(target);
  await page(target).locator(".declarations-view [value=all]").click();
  // The list is drawn in windows: find the modelo first, as the filer would.
  await page(target)
    .getByRole("searchbox", {
      name: label("desktop.declarations.search.label"),
    })
    .fill(waiting.modelo);
  await dataRows(target)
    .filter({ hasText: waiting.modelo_title })
    .first()
    .dblclick();
  const help = page(target).locator(".declarations-help");
  await expect(help).toContainText(waiting.advice_words!);
  for (const question of waiting.profile_questions) {
    await expect(
      help.locator(`[data-profile-field="${question.next_step.path}"]`),
    ).toContainText(question.next_step.words);
  }
});
