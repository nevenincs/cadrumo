import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { label } from "../support/strings";
import { windowFixture } from "../support/windowFixtures";

// A new invoice's review says what holds it back and takes the person to
// that field, and an invoice dated inside a quarter whose declaration is
// registered as presented is warned about before it is added: adding stays
// allowed, and the declaration will need a correction. Which declarations a
// date touches is the ledger's answer, never the page's.

const RECORDED_DRAFT = (
  JSON.parse(
    readFileSync(
      windowFixture("ledger-recordings", "ledgerInvoicePreview"),
      "utf8",
    ),
  ) as {
    recordings: Record<
      string,
      { request: { counterparty_tax_id: string; issued_at: string } }
    >;
  }
).recordings.two_lines!.request;
/** The year and quarter of the recorded drafts' issue date. */
const DRAFT_YEAR = Number(RECORDED_DRAFT.issued_at.slice(0, 4));
const DRAFT_QUARTER = Math.ceil(
  Number(RECORDED_DRAFT.issued_at.slice(5, 7)) / 3,
);

const section = (target: Page) => target.locator(".ledger-invoices");
const editor = (target: Page) => target.locator(".ledger-invoice-editor");
const field = (target: Page, key: string) =>
  editor(target)
    .getByLabel(label(`desktop.ledger.invoices.field.${key}`), { exact: true })
    .and(editor(target).locator("input, select, textarea"));
const lineCell = (target: Page, line: number, cell: number) =>
  editor(target)
    .locator(".ledger-invoice-lines tbody tr")
    .nth(line)
    .locator("td")
    .nth(cell)
    .locator("input, select");
const button = (target: Page, key: string) =>
  editor(target).getByRole("button", { name: label(key), exact: true });

const scenarioLedger = (target: Page) =>
  target.evaluate(() => {
    const ledger = (
      window as unknown as {
        __scenarioLedger: {
          fileElsewhere(modelo: string, year: number, period: string): void;
          nextReads(definition: string, count: number): void;
        };
      }
    ).__scenarioLedger;
    return ledger !== undefined;
  });

const fileElsewhere = (target: Page, modelo: string, period: string) =>
  target.evaluate(
    ([modelo, year, period]) =>
      (
        window as unknown as {
          __scenarioLedger: {
            fileElsewhere(modelo: string, year: number, period: string): void;
          };
        }
      ).__scenarioLedger.fileElsewhere(
        modelo as string,
        year as number,
        period as string,
      ),
    [modelo, DRAFT_YEAR, period] as const,
  );

const failNext = (target: Page, definition: string) =>
  target.evaluate(
    (definition) =>
      (
        window as unknown as {
          __scenarioLedger: {
            nextReads(definition: string, count: number): void;
          };
        }
      ).__scenarioLedger.nextReads(definition, 1),
    definition,
  );

async function newInvoice(target: Page) {
  await target.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  await target.locator("[data-rail=ledger]").click();
  await target
    .getByRole("tab", { name: label("desktop.ledger.section.invoices") })
    .click();
  await expect(section(target).getByRole("grid")).toBeVisible();
  expect(await scenarioLedger(target)).toBe(true);
  await target.locator(".pane-docs .pane-head .ledger-add").click();
  await expect(editor(target)).toBeVisible();
}

/** The recorded issued draft, with or without its IVA category. */
async function fillIssued(target: Page, category: string | null) {
  await editor(target)
    .getByRole("radio", {
      name: label("desktop.ledger.invoices.kind_choice.issued"),
    })
    .click();
  await field(target, "counterparty_name").fill("Norte Digital S. Coop.");
  await field(target, "counterparty_tax_id").fill(
    RECORDED_DRAFT.counterparty_tax_id,
  );
  await field(target, "counterparty_country").fill("es");
  await field(target, "series").fill("F");
  await field(target, "invoice_number").fill("F-2026-021");
  await field(target, "issued_at").focus();
  await field(target, "issued_at").fill(RECORDED_DRAFT.issued_at);
  await field(target, "currency").fill("eur");
  if (category) await field(target, "iva_category").selectOption(category);
  await lineCell(target, 0, 0).fill("Diseño de marca");
  await lineCell(target, 0, 2).fill("550");
  await lineCell(target, 0, 4).selectOption("RATE_21");
  await editor(target)
    .getByRole("button", { name: label("desktop.ledger.invoices.line.add") })
    .click();
  await lineCell(target, 1, 0).fill("Piezas gráficas");
  await lineCell(target, 1, 1).fill("2");
  await lineCell(target, 1, 2).fill("275");
  await lineCell(target, 1, 4).selectOption("RATE_21");
}

test("a review held by an unchosen IVA category says so and goes to that field", async ({
  page: target,
}) => {
  await newInvoice(target);
  await fillIssued(target, null);
  // The person was last on a line's figure when they asked for the review.
  await lineCell(target, 1, 2).focus();
  await button(target, "desktop.ledger.invoices.review").click();

  await expect(
    editor(target).locator(".ledger-invoice-review-held"),
  ).toHaveText(
    label("desktop.ledger.invoices.review_held.missing", {
      missing: label("desktop.ledger.invoices.requirement.iva_category"),
    }),
  );
  await expect(field(target, "iva_category")).toBeFocused();
  await expect(editor(target).locator(".ledger-invoice-confirm")).toHaveCount(
    0,
  );

  // Choosing it clears the statement and lets the review open.
  await field(target, "iva_category").selectOption("domestic_general");
  await expect(
    editor(target).locator(".ledger-invoice-review-held"),
  ).toHaveCount(0);
  await button(target, "desktop.ledger.invoices.review").click();
  await expect(editor(target).locator(".ledger-invoice-confirm")).toBeVisible();
});

test("an invoice dated in a quarter registered as presented is warned about and can still be added", async ({
  page: target,
}) => {
  await newInvoice(target);
  await fileElsewhere(target, "303", `${DRAFT_QUARTER}T`);
  await fillIssued(target, "domestic_general");
  await button(target, "desktop.ledger.invoices.review").click();

  const warning = editor(target).locator(".ledger-invoice-presented");
  await expect(warning).toContainText(
    label("desktop.ledger.invoices.presented.item", {
      period: label(`workspace.modelo.period.quarter_${DRAFT_QUARTER}`, {
        year: DRAFT_YEAR,
      }),
      modelo: "303",
    }),
  );
  await expect(button(target, "desktop.ledger.invoices.add")).toHaveCount(0);
  await button(target, "desktop.ledger.invoices.add_anyway").click();
  await expect(editor(target)).toBeHidden();
  await expect(section(target).locator(".ledger-toast")).toHaveText(
    label("desktop.ledger.invoices.added", { number: "F-2026-021" }),
  );
});

test("an invoice outside every presented quarter is added with no warning", async ({
  page: target,
}) => {
  await newInvoice(target);
  await fileElsewhere(target, "303", `${(DRAFT_QUARTER % 4) + 1}T`);
  await fillIssued(target, "domestic_general");
  await button(target, "desktop.ledger.invoices.review").click();

  await expect(button(target, "desktop.ledger.invoices.add")).toBeVisible();
  await expect(editor(target).locator(".ledger-invoice-presented")).toHaveCount(
    0,
  );
});

test("a check against presented declarations that failed says so and asks again", async ({
  page: target,
}) => {
  await newInvoice(target);
  await fileElsewhere(target, "303", `${DRAFT_QUARTER}T`);
  await failNext(target, "ledger.invoice.presented-declarations");
  await fillIssued(target, "domestic_general");
  await button(target, "desktop.ledger.invoices.review").click();

  const unchecked = editor(target).locator(
    ".ledger-invoice-presented-unchecked",
  );
  await expect(unchecked).toContainText(
    label("desktop.ledger.invoices.presented.unchecked"),
  );
  await unchecked
    .getByRole("button", {
      name: label("desktop.ledger.invoices.presented.retry"),
    })
    .click();
  await expect(
    editor(target).locator(".ledger-invoice-presented"),
  ).toBeVisible();
  await expect(
    button(target, "desktop.ledger.invoices.add_anyway"),
  ).toBeVisible();
});
