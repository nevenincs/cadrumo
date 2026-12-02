import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings";
import { captureUnrecordedQuestions } from "../support/stagedCheckCapture";
import { servedPeriodName } from "../support/servedPeriods";
import { fixtureYear } from "../../src/dev/fixtureDates";
import { fixtureLedger } from "../../src/dev/fixtures/ledger";

// An issued invoice whose linked transfer pays it whole still keeps the
// payment status the person stored. The dialog says what the linked
// movements pay, lists each one with a door to it, and offers the status
// the coverage supports; taking it is a correction the person reviews and
// saves. The transfer, left unclassified, is offered the business
// classification its issued invoice implies. The dialog words the document
// an issued invoice keeps, and closes by one control.

async function open(target: Page) {
  await captureUnrecordedQuestions(target);
  await target.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
}

const page = (target: Page) => target.locator(".ledger-page");
const section = (target: Page) => target.locator(".ledger-invoices");
const grid = (target: Page) => section(target).getByRole("grid");
const dataRows = (target: Page) => grid(target).locator("[data-kind=data]");
const editor = (target: Page) => target.locator(".ledger-invoice-editor");
const button = (
  target: Page,
  key: string,
  values?: Record<string, string | number>,
) =>
  editor(target).getByRole("button", { name: label(key, values), exact: true });
const statusField = (target: Page) =>
  editor(target)
    .getByLabel(label("desktop.ledger.invoices.field.payment_status"), {
      exact: true,
    })
    .and(editor(target).locator("select"));

/** An issued invoice the scenario's ledger holds, unsealed, and the client
 * transfer linked to it. */
function issuedAndItsTransfer() {
  const ledger = fixtureLedger();
  const movement = ledger.movements.find(
    (found) =>
      !found.sealed &&
      found.transaction.invoice_id !== null &&
      found.transaction.description.startsWith("TRANSFERENCIA "),
  )!;
  const invoice = ledger.invoices.find(
    (found) => found.invoice_id === movement.transaction.invoice_id,
  )!;
  return {
    id: movement.transaction.transaction_id,
    description: movement.transaction.description,
    number: invoice.invoice_number,
    quarter: `${Math.ceil(Number(movement.transaction.date.slice(5, 7)) / 3)}T`,
  };
}

/** Shows every period. The chooser hands the keyboard back to its button
 * as it closes, so the grid is used only once it has. */
async function allPeriods(target: Page) {
  await target.locator(".pane-docs .pane-head .ledger-period").click();
  await target.locator(".ledger-period-all").click();
  await expect(
    target.getByRole("dialog", { name: label("desktop.ledger.period.choose") }),
  ).toBeHidden();
}

async function openInvoices(target: Page) {
  await open(target);
  await target.locator("[data-rail=ledger]").click();
  await target
    .getByRole("tab", { name: label("desktop.ledger.section.invoices") })
    .click();
  await expect(grid(target)).toBeVisible();
  await allPeriods(target);
}

/** The catalogue draws only the rows in view, so the number is searched
 * for first. */
async function openStored(target: Page, number: string) {
  await section(target).locator(".ledger-invoices-search").fill(number);
  const row = dataRows(target).filter({ hasText: number }).first();
  await row.locator("[data-column=number]").click();
  await target.keyboard.press("Enter");
  await expect(editor(target)).toBeVisible();
}

/** Stores `status` as the person's payment status, through the correction. */
async function storeStatus(target: Page, status: string) {
  await statusField(target).selectOption(status);
  await button(target, "desktop.ledger.invoices.review_changes", {
    count: 1,
  }).click();
  await button(target, "desktop.ledger.invoices.save").click();
  await expect(editor(target)).toBeHidden();
}

test("a linked transfer that pays the invoice offers Paid, and taking it is a reviewed correction", async ({
  page: target,
}) => {
  const transfer = issuedAndItsTransfer();
  await openInvoices(target);
  await openStored(target, transfer.number);
  await storeStatus(target, "PENDING");

  // Stored as pending, the row says what the links support beside it.
  const row = dataRows(target).filter({ hasText: transfer.number }).first();
  await expect(row.locator("[data-column=payment]")).toHaveText(
    label("desktop.ledger.invoices.linked_payment.cell", {
      status: label("desktop.ledger.invoices.payment.pending"),
      offer: label("desktop.ledger.invoices.payment.paid"),
    }),
  );

  await openStored(target, transfer.number);
  const fact = editor(target).locator(".ledger-invoice-linked-payment");
  await expect(fact).toHaveAttribute("data-coverage", "whole");
  await expect(fact).toContainText(
    label("desktop.ledger.invoices.linked_payment.stored", {
      status: label("desktop.ledger.invoices.payment.pending"),
    }),
  );
  // Nothing is written until the person takes the offer and saves it.
  await expect(statusField(target)).toHaveValue("PENDING");
  await button(
    target,
    "desktop.ledger.invoices.linked_payment.take.paid",
  ).click();
  await expect(statusField(target)).toHaveValue("PAID");
  await expect(fact).toContainText(
    label("desktop.ledger.invoices.linked_payment.taken"),
  );
  await button(target, "desktop.ledger.invoices.review_changes", {
    count: 1,
  }).click();
  await expect(
    editor(target).locator(
      ".ledger-invoice-confirm [data-field=payment_status]",
    ),
  ).toContainText(label("desktop.ledger.invoices.payment.paid"));
  await button(target, "desktop.ledger.invoices.save").click();
  await expect(editor(target)).toBeHidden();

  await expect(row.locator("[data-column=payment]")).toHaveText(
    label("desktop.ledger.invoices.payment.paid"),
  );
  await openStored(target, transfer.number);
  await expect(
    button(target, "desktop.ledger.invoices.linked_payment.take.paid"),
  ).toHaveCount(0);
});

test("the dialog lists each linked movement with a door to it, words the issued document, and closes by one control", async ({
  page: target,
}) => {
  const transfer = issuedAndItsTransfer();
  await openInvoices(target);
  await openStored(target, transfer.number);

  await expect(editor(target)).toContainText(
    label("desktop.ledger.invoices.source_document_hint.issued"),
  );
  await expect(editor(target)).not.toContainText(
    label("desktop.ledger.invoices.source_document_hint.received"),
  );
  await expect(editor(target)).toContainText(
    label("desktop.ledger.invoices.hint.payment_id"),
  );
  await expect(button(target, "desktop.ledger.invoices.close")).toHaveCount(1);

  const linked = editor(target).locator(
    `.ledger-invoice-linked-movements [data-transaction-id="${transfer.id}"]`,
  );
  await expect(linked).toContainText(transfer.description);
  await linked
    .getByRole("button", {
      name: new RegExp(
        label("desktop.ledger.invoices.linked_payment.open_named", {
          date: "__DATE__",
          description: "__DESCRIPTION__",
        })
          .replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
          .replace("__DATE__", ".+")
          .replace("__DESCRIPTION__", ".+"),
      ),
    })
    .click();
  await expect(editor(target)).toBeHidden();
  await expect(page(target).locator(".ledger-movements")).toBeVisible();
  await expect(
    page(target).locator(`[role=grid] [data-kind=data][aria-selected=true]`, {
      hasText: transfer.description,
    }),
  ).toBeVisible();
});

test("an unclassified transfer linked to its issued invoice is offered the business classification", async ({
  page: target,
}) => {
  const transfer = issuedAndItsTransfer();
  await open(target);
  await target.locator("[data-rail=ledger]").click();
  await expect(page(target).getByRole("grid")).toBeVisible();
  await target.evaluate(
    (id) =>
      (
        window as unknown as {
          __scenarioLedger: {
            editElsewhere(id: string, field: string, value: string): void;
          };
        }
      ).__scenarioLedger.editElsewhere(
        id,
        "business_classification",
        "NOT_YET_PROCESSED",
      ),
    transfer.id,
  );
  await target.locator('[data-dock-pane="docs"] .ledger-period').click();
  const periods = target.getByRole("dialog", {
    name: label("desktop.ledger.period.choose"),
  });
  const shown = periods.locator("[aria-live=polite]");
  for (let guard = 0; guard < 40; guard += 1) {
    const at = Number(await shown.textContent());
    if (at === fixtureYear) break;
    await periods
      .getByRole("button", {
        name: label(
          at > fixtureYear
            ? "desktop.ledger.period.year_previous"
            : "desktop.ledger.period.year_next",
        ),
        exact: true,
      })
      .click();
  }
  await periods
    .getByRole("group", {
      name: label("desktop.ledger.period.of_year", { year: fixtureYear }),
    })
    .getByRole("button", {
      name: servedPeriodName(fixtureYear, transfer.quarter),
      exact: true,
    })
    .click();
  await expect(periods).toBeHidden();

  const row = page(target)
    .getByRole("grid")
    .locator("[data-kind=data]")
    .filter({
      has: target.locator("[data-column=description]", {
        hasText: transfer.description,
      }),
    })
    .first();
  await row.locator("[data-column=status]").click();
  const panel = target.locator("aside.ledger-panel");
  if (!(await panel.isVisible())) await target.keyboard.press("Alt+KeyI");
  const offer = panel.locator(".ledger-linked-invoice-classification");
  await expect(offer).toHaveAttribute("data-cause", "issued_invoice_collected");
  await expect(offer).toContainText(
    label(
      "desktop.ledger.inspector.linked_invoice_classification.issued_invoice_collected",
      { number: transfer.number },
    ),
  );
  await offer
    .getByRole("button", {
      name: label(
        "desktop.ledger.inspector.linked_invoice_classification.apply",
        { classification: label("desktop.ledger.classification.business") },
      ),
    })
    .click();
  // Applied through the classify command: the offer gives way to the
  // classification it set, staged for the person to save.
  await expect(offer).toHaveCount(0);
});

test("a document attached in the dialog is listed with its name, kind and day, and opens", async ({
  page: target,
}) => {
  const transfer = issuedAndItsTransfer();
  await openInvoices(target);
  await openStored(target, transfer.number);
  const listed = editor(target).locator(".ledger-invoice-documents li");
  const before = await listed.count();
  await editor(target).locator("[data-invoice-action=attach_document]").click();
  await expect(listed).toHaveCount(before + 1);

  // Closed and opened again, the dialog lists what the ledger keeps.
  await target.keyboard.press("Escape");
  await expect(editor(target)).toBeHidden();
  await openStored(target, transfer.number);
  const document = listed.filter({ hasText: "ticket-gasolinera-ruta7.jpg" });
  await expect(document).toHaveCount(1);
  await expect(document).toContainText(
    label("desktop.ledger.invoices.documents.format.image"),
  );
  const open = document.getByRole("button", {
    name: label("desktop.ledger.invoices.documents.open_named", {
      name: "ticket-gasolinera-ruta7.jpg",
    }),
  });
  await open.click();
  await expect(
    document.getByRole("button", {
      name: label("desktop.ledger.invoices.documents.close_named", {
        name: "ticket-gasolinera-ruta7.jpg",
      }),
    }),
  ).toHaveAttribute("aria-expanded", "true");
});

test("a stored invoice opens on Enter without waiting on a ledger read", async ({
  page: target,
}) => {
  const transfer = issuedAndItsTransfer();
  // Every host answer takes two seconds here; the dialog is drawn from the
  // catalogue already read, so it shows long before any answer could land.
  await target.goto("/scenarios.html?scenario=ledger&latency=2000&bar=off");
  await target.locator("[data-rail=ledger]").click();
  await target
    .getByRole("tab", { name: label("desktop.ledger.section.invoices") })
    .click();
  await allPeriods(target);
  await section(target)
    .locator(".ledger-invoices-search")
    .fill(transfer.number);
  const row = dataRows(target).filter({ hasText: transfer.number }).first();
  await expect(row).toBeVisible({ timeout: 30_000 });
  await row.locator("[data-column=number]").click();
  await target.keyboard.press("Enter");
  await expect(editor(target)).toBeVisible({ timeout: 1_000 });
});

const paymentChoice = (target: Page) =>
  editor(target).locator(".ledger-invoice-payment-choice");
const escaped = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const NO_ID = /[0-9a-f]{64}/;
/** The control that clears the payment movement, within its own field. */
const clearPayment = (target: Page) =>
  editor(target)
    .locator(".ledger-invoice-payment-reference")
    .getByRole("button", {
      name: label("desktop.ledger.invoices.payment_reference.clear"),
      exact: true,
    });

async function review(target: Page) {
  await button(target, "desktop.ledger.invoices.review_changes", {
    count: 1,
  }).click();
  return editor(target).locator(
    ".ledger-invoice-confirm [data-field=payment_id]",
  );
}

test("the payment movement is chosen among the linked movements by its words, saved, shown so, and cleared", async ({
  page: target,
}) => {
  const transfer = issuedAndItsTransfer();
  await openInvoices(target);
  await openStored(target, transfer.number);

  await expect(paymentChoice(target)).toHaveAttribute(
    "data-state-reference",
    "none",
  );
  await expect(paymentChoice(target)).toHaveText(
    label("desktop.ledger.invoices.payment_reference.none"),
  );
  await paymentChoice(target).click();
  const list = target.getByRole("listbox");
  await expect(list).toContainText(
    label("desktop.ledger.invoices.payment_reference.linked"),
  );
  // The linked movement comes first, by its day, concept and amount.
  const first = list.getByRole("option").first();
  await expect(first).toContainText(transfer.description);
  await expect(list).not.toContainText(NO_ID);
  await first.click();
  await expect(paymentChoice(target)).toContainText(transfer.description);

  const confirmed = await review(target);
  await expect(confirmed).toContainText(label("desktop.ledger.invoices.none"));
  await expect(confirmed).toContainText(transfer.description);
  await expect(confirmed).not.toContainText(NO_ID);
  await button(target, "desktop.ledger.invoices.save").click();
  await expect(editor(target)).toBeHidden();

  await openStored(target, transfer.number);
  await expect(paymentChoice(target)).toHaveAttribute(
    "data-state-reference",
    "chosen",
  );
  await expect(paymentChoice(target)).toContainText(
    new RegExp(escaped(transfer.description)),
  );
  await expect(editor(target)).not.toContainText(NO_ID);

  await clearPayment(target).click();
  await expect(paymentChoice(target)).toHaveText(
    label("desktop.ledger.invoices.payment_reference.none"),
  );
  const cleared = await review(target);
  await expect(cleared).toContainText(transfer.description);
  await button(target, "desktop.ledger.invoices.save").click();
  await expect(editor(target)).toBeHidden();
  await openStored(target, transfer.number);
  await expect(paymentChoice(target)).toHaveAttribute(
    "data-state-reference",
    "none",
  );
});

test("a stored payment movement no longer in the ledger is said to be gone, and can be cleared", async ({
  page: target,
}) => {
  await openInvoices(target);
  await openStored(target, `CR-${fixtureYear}-0003`);

  await expect(
    editor(target).locator(".ledger-invoice-payment-gone"),
  ).toHaveText(label("desktop.ledger.invoices.payment_reference.missing_note"));
  await expect(paymentChoice(target)).toHaveAttribute(
    "data-state-reference",
    "missing",
  );
  await expect(paymentChoice(target)).toHaveText(
    label("desktop.ledger.invoices.payment_reference.missing"),
  );
  await expect(editor(target)).not.toContainText(NO_ID);

  await clearPayment(target).click();
  await expect(
    editor(target).locator(".ledger-invoice-payment-gone"),
  ).toHaveCount(0);
  const cleared = await review(target);
  await expect(cleared).toContainText(
    label("desktop.ledger.invoices.payment_reference.missing"),
  );
  await expect(cleared).toContainText(label("desktop.ledger.invoices.none"));
});
