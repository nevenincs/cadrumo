import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import type { ModeloWorkAmendmentContextProjection } from "../../src/shell/modeloContract/modeloWorkAmendmentContext";
import { label } from "../support/strings";
import { MODELO_FIXTURES } from "../support/windowFixtures";

// A declaration recorded here as presented, with no AEAT justificante
// imported, cannot be corrected yet: the amendment would refuse whatever the
// correction holds. The history says so in place of opening the correction,
// in the words the backend serves, and offers the step that lifts it.

const served = JSON.parse(
  readFileSync(
    new URL("amendment-context-130-filed-en.json", MODELO_FIXTURES),
    "utf8",
  ),
) as ModeloWorkAmendmentContextProjection;

async function openHistory(target: Page) {
  await target.goto(
    "/scenarios.html?scenario=ledger&latency=0&bar=off&modelo=filed",
  );
  await target.locator("[data-rail=declarations]").click();
  await target
    .getByRole("grid", {
      name: label("workspace.declarations.destination.overview"),
    })
    .getByRole("row")
    .filter({
      has: target.getByRole("gridcell", { name: "130", exact: true }),
    })
    .first()
    .dblclick();
  await target
    .getByRole("tab", { name: label("workspace.modelo.history.title") })
    .click();
}

test("a correction that waits on the justificante says so and opens the step that adds it", async ({
  page: target,
}) => {
  const waiting = served.correction?.evidence_missing;
  expect(waiting).toBeTruthy();
  expect(waiting!.receipt_door_words).toBeTruthy();
  await openHistory(target);

  // The history's own door, not the filed banner's, which only leads here.
  const correct = target
    .getByRole("tabpanel", { name: label("workspace.modelo.history.title") })
    .getByRole("button", {
      name: label("workspace.modelo.correction.title"),
    });
  await expect(correct).toBeDisabled();
  const reason = target.locator(`[data-correction-waits=${waiting!.gap}]`);
  await expect(reason).toContainText(waiting!.words);
  await expect(target.locator(".correction-dialog, [role=dialog]")).toHaveCount(
    0,
  );

  await reason
    .getByRole("button", { name: waiting!.receipt_door_words! })
    .click();
  await expect(
    target.getByRole("button", {
      name: label("workspace.modelo.filing.add_receipt_pdf"),
    }),
  ).toBeVisible();
});
