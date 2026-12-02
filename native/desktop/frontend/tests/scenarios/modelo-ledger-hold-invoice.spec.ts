import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import type { ModeloDeclarationsListProjectionV1 } from "../../src/shell/modeloContract/modeloDeclarations";
import type { ModeloWorkbenchFormProjectionV1 } from "../../src/shell/modeloContract/modeloWorkForm";
import { hex64 } from "../../src/dev/fixtures/ledger";
import { exampleInvoices } from "../../src/dev/fixtures/ledgerInvoices";
import { MODELO_FIXTURES } from "../support/windowFixtures";

// A ledger hold that names an invoice, such as one whose IVA category is not
// recorded, is a door to that invoice: the to-do line opens the invoice's
// editor in the Libro on the id the read model served, as a hold that names a
// movement opens that movement. The scenario's recorded Modelo 303 form is
// answered with a hold naming one of the scenario ledger's own invoices.

const FORM = "modelo-303-1T";

const recorded = (language = "en") =>
  JSON.parse(
    readFileSync(new URL(`${FORM}-${language}.json`, MODELO_FIXTURES), "utf8"),
  ) as ModeloWorkbenchFormProjectionV1;

/** The scenario ledger's invoice the hold names. */
const held = (() => {
  const invoice = exampleInvoices(hex64).find(
    (candidate) => candidate.invoice_number === "F-2026-018",
  );
  if (!invoice) throw new Error("the scenario ledger holds no F-2026-018");
  return invoice;
})();

const summaryRow = () => {
  const listed = JSON.parse(
    readFileSync(new URL("declarations-en.json", MODELO_FIXTURES), "utf8"),
  ) as ModeloDeclarationsListProjectionV1;
  const row = listed.rows.find(
    (candidate) => candidate.work_unit_id === recorded().work_unit_id,
  );
  if (!row) throw new Error(`the declarations list names no row for ${FORM}`);
  return row;
};

/** The quarter the scenario ledger shows the held invoice in, by its issue date. */
const heldPeriod = (() => {
  const [year, month] = held.issued_at.split("-").map(Number);
  return { filing_year: year!, code: `${Math.ceil(month! / 3)}T` };
})();

const HOLD_WORDS = `Before the period can be calculated, review the received invoice ${held.invoice_number}: it records no IVA category.`;

async function openHeldForm(target: Page) {
  await target.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  await target.locator("[data-rail=declarations]").click();
  const rows = target
    .locator(".declarations-page")
    .getByRole("grid")
    .locator("[data-kind=data]");
  await expect(rows.first()).toBeVisible({ timeout: 15_000 });
  await target.evaluate(
    ({ invoiceId, period, words }) => {
      const port = window.__fixtureModelo!;
      const form = port.form;
      port.form = async (...args) => {
        const read = await form(...args);
        return {
          ...read,
          ledger_hold: {
            words,
            transaction_id: null,
            invoice_id: invoiceId,
            period,
          },
        };
      };
    },
    { invoiceId: held.invoice_id, period: heldPeriod, words: HOLD_WORDS },
  );
  const row = summaryRow();
  await target
    .locator(".declarations-search")
    .fill(`${row.modelo} ${row.period_words ?? row.modelo_title}`);
  await rows
    .filter({ hasText: row.modelo_title })
    .filter({ hasText: row.period_words ?? row.modelo_title })
    .first()
    .dblclick();
  await expect(target.locator(".declarations-workspace")).toBeVisible();
}

test("a ledger hold naming an invoice opens that invoice's editor", async ({
  page: target,
}) => {
  await openHeldForm(target);
  const line = target.locator("[data-todo-ledger]");
  await expect(line).toHaveText(HOLD_WORDS);
  await expect(line).toBeEnabled();

  await line.click();

  const editor = target.locator(".ledger-invoice-editor");
  await expect(editor).toBeVisible();
  await expect(editor).toContainText(held.invoice_number);
});
