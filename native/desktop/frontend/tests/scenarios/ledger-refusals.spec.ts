import { expect, test, type Locator, type Page } from "@playwright/test";
import { captureUnrecordedQuestions } from "../support/stagedCheckCapture";
import { servedBlockerSentences } from "../support/stagedCheck";
import { label } from "../support/strings";

// What the Ledger says when a staged change cannot be saved. Each refusal
// names the fact the person is missing, in the backend's own words, and leads
// to the column that fact is typed in -- including a column the preset the
// person is working in gives up for want of room. The live regions say what
// the grid holds now, never what it held before a save.

async function openLedger(target: Page, extra = "") {
  await captureUnrecordedQuestions(target);
  await target.goto(
    `/scenarios.html?scenario=ledger&latency=0&bar=off${extra}`,
  );
  await target.locator("[data-rail=ledger]").click();
  await expect(grid(target)).toBeVisible();
  await expect(dataRows(target).first()).toBeVisible();
}

const page = (target: Page) => target.locator(".ledger-page");
const grid = (target: Page) => page(target).getByRole("grid");
const dataRows = (target: Page) => grid(target).locator("[data-kind=data]");
const tray = (target: Page) => target.locator(".ledger-tray");
const review = (target: Page) => target.locator(".ledger-review");
const editor = (target: Page) => target.locator(".ledger-cell-editor");
const search = (target: Page) =>
  page(target).getByRole("searchbox", {
    name: label("desktop.ledger.search.label"),
  });

const rowOf = (target: Page, text: string) =>
  dataRows(target).filter({
    has: target.locator("[data-column=description]", { hasText: text }),
  });
const cellOf = (row: Locator, column: string) =>
  row.locator(`[data-column=${column}]`);

async function find(target: Page, words: string) {
  await search(target).fill(words);
  await expect(dataRows(target).first()).toBeVisible();
}

/** Searches every period: the received fee is dated outside the quarter the
 * page opens on, so the search offers it under "more in other periods". */
async function findInAnyPeriod(target: Page, words: string) {
  await search(target).fill(words);
  await page(target).locator(".ledger-elsewhere").getByRole("button").click();
  await expect(dataRows(target).first()).toBeVisible();
}

async function typeInto(target: Page, cell: Locator, value: string) {
  await cell.click();
  await target.keyboard.press("Enter");
  await expect(editor(target)).toBeVisible();
  await editor(target).fill(value);
  await target.keyboard.press("Enter");
}

/** Picks a served option in a choice cell, which opens a searchable list
 * rather than the text editor. */
async function chooseIn(target: Page, cell: Locator, option: string) {
  await cell.click();
  await target.keyboard.press("Enter");
  const list = target.locator(".ledger-cell-choice");
  await expect(list).toBeVisible();
  await target.keyboard.type(option);
  await list.getByRole("option", { name: option, exact: true }).click();
  await expect(list).toHaveCount(0);
}

async function openReview(target: Page) {
  await tray(target).locator(".ledger-tray-review").click();
  await expect(review(target)).toBeVisible();
  await expect(review(target).locator(".ledger-review-summary")).not.toHaveText(
    label("desktop.ledger.apply.reading"),
  );
}

/** Switches the grid to a named column preset. */
async function usePreset(target: Page, preset: string) {
  await page(target)
    .getByRole("button", {
      name: new RegExp(`^${label("desktop.ledger.columns.title")}`),
    })
    .click();
  await target
    .locator(".ledger-columns")
    .getByRole("radio", {
      name: label(`desktop.ledger.columns.preset.${preset}`),
      exact: true,
    })
    .click();
  await target.keyboard.press("Escape");
}

test("an amount typed with a sign is refused for its sign, not reported as a missing amount", async ({
  page: target,
}) => {
  await openLedger(target);
  await find(target, "bazar el faro");
  // The fixture draws several Bazar El Faro purchases; the first will do.
  const row = rowOf(target, "BAZAR EL FARO").first();
  // The movement already goes out; the sign repeats what the direction says.
  await cellOf(row, "amount").click();
  await target.keyboard.press("Enter");
  await editor(target).fill("-50,00");
  await target.keyboard.press("Enter");
  // The editor keeps what was typed, marked as refused, and the value is
  // staged so the review can say why.
  await expect(editor(target)).toHaveAttribute("aria-invalid", "true");
  await expect(editor(target)).toHaveValue("-50,00");
  // Enter keeps the editor open on a refusal. Leaving it with the pointer
  // keeps what was typed as a refused value, marked in the cell and staged.
  await cellOf(row, "description").click();
  await expect(editor(target)).toHaveCount(0);

  await openReview(target);
  const blocker = review(target).locator("[data-blocker=amount_signed]");
  await expect(blocker).toBeVisible();
  // The sentence is the backend's: it names the magnitude and the direction.
  const sentences = servedBlockerSentences("amount_signed");
  await expect(blocker).toContainText(sentences.words);
  await expect(blocker).toContainText(sentences.fixWords);
  // Nothing says the amount is a fact nobody filled in.
  await expect(
    review(target).locator("[data-blocker=draft_incomplete]"),
  ).toHaveCount(0);
  // The door leads to the two facts that disagree.
  await expect(blocker.locator(".ledger-fix-show-fields")).toBeVisible();
});

test("a new movement whose amount carries a sign is held back as a sign, with a door to it", async ({
  page: target,
}) => {
  await openLedger(target);
  await target.locator(".ledger-add").click();
  const draft = dataRows(target).first();
  await typeInto(target, cellOf(draft, "description"), "TAXI AEROPUERTO");
  await typeInto(target, cellOf(draft, "amount"), "-50,00");

  await openReview(target);
  const blocker = review(target).locator("[data-blocker=amount_signed]");
  await expect(blocker).toBeVisible();
  await blocker.locator(".ledger-fix-go-to-draft").click();
  await expect(review(target)).toHaveCount(0);
  // The cell keeps the amount as the editor read it: plain decimal text.
  await expect(cellOf(dataRows(target).first(), "amount")).toContainText(
    "-50.00",
  );
});

test("a row whose base and IVA stand above its cash is held back by nothing", async ({
  page: target,
}) => {
  await openLedger(target);
  await usePreset(target, "iva");
  await findInAnyPeriod(target, "estudio garcia");
  const row = rowOf(target, "ESTUDIO GARCIA").first();
  // A received invoice settled net of the IRPF withheld on it. The ledger
  // takes the figures as typed; the movement is marked once it is stored.
  await typeInto(target, cellOf(row, "taxable_base"), "2000,00");
  await typeInto(target, cellOf(row, "iva_rate"), "21");
  await typeInto(target, cellOf(row, "iva_amount"), "420,00");

  await openReview(target);
  await expect(review(target).locator("[data-blocker]")).toHaveCount(0);
});

test("naming the IRPF category of the same row holds back nothing either", async ({
  page: target,
}) => {
  await openLedger(target);
  await usePreset(target, "everything");
  await findInAnyPeriod(target, "estudio garcia");
  const row = rowOf(target, "ESTUDIO GARCIA").first();
  await typeInto(target, cellOf(row, "taxable_base"), "2000,00");
  await typeInto(target, cellOf(row, "iva_rate"), "21");
  await typeInto(target, cellOf(row, "iva_amount"), "420,00");
  await chooseIn(
    target,
    cellOf(row, "irpf_category"),
    label("desktop.ledger.irpf_category.actividad_economica"),
  );

  await openReview(target);
  await expect(review(target).locator("[data-blocker]")).toHaveCount(0);
});
