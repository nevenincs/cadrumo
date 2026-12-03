import { expect, test } from "@playwright/test";
import { WITHHELD_WORDS } from "../../src/dev/modeloWithheldStatementFixture";
import { openDeclaration, openFormNotes } from "../support/scenarioModelo";

// A statement that the records hold nothing, which records of the period
// contradict, is not offered: the form serves why, naming the records, and
// the window draws those words with nothing to tick.

test("a statement the records contradict is not offered, and the served reason names them", async ({
  page: target,
}) => {
  await openDeclaration(target, "130", { shape: "withheld-statement" });
  await openFormNotes(target);
  const section = target.locator("section[data-statements]");
  const withheld = section.locator(
    '[data-statement-withheld="renta_activity_expenses_none"]',
  );
  await expect(withheld).toHaveText(WITHHELD_WORDS.reason);
  await expect(
    section.locator('li[data-statement="renta_activity_expenses_none"]'),
  ).toHaveCount(0);
});
