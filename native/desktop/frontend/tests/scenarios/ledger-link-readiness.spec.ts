import { expect, test, type Locator, type Page } from "@playwright/test";
import { captureUnrecordedQuestions } from "../support/stagedCheckCapture";
import { label } from "../support/strings";

// A payment linked to the invoice it pays is that invoice's payment: once the
// link is saved, the row stops asking for the base, the cuota and the tipo de
// IVA the invoice carries, without waiting for the ledger's next check. Every
// value is synthetic.

const grid = (target: Page) => target.locator(".ledger-page").getByRole("grid");
const rowOf = (target: Page, text: string) =>
  grid(target)
    .locator("[data-kind=data]")
    .filter({
      has: target.locator("[data-column=description]", { hasText: text }),
    });
const status = (row: Locator) => row.locator("[data-column=status]");
const queue = (target: Page) => target.locator(".ledger-match-queue");
const review = (target: Page) => target.locator(".ledger-review");

const PAYMENT = "TRANSF IMPRENTA TURIA";

async function showView(target: Page, view: "all" | "to_match") {
  await target.locator(".ledger-views").click();
  await target
    .getByRole("menuitemradio", { name: label(`desktop.ledger.view.${view}`) })
    .click();
  // The views menu stays open on a choice; it closes on Escape.
  await target.keyboard.press("Escape");
}

/** Opens the documents ledger, where the payment is asked for the figures
 * of an invoice, and returns what its unlinked status says. */
async function openPayment(target: Page) {
  await captureUnrecordedQuestions(target);
  await target.goto(
    "/scenarios.html?scenario=ledger&latency=0&bar=off&ledger=documents",
  );
  await target.locator("[data-rail=ledger]").click();
  await expect(target.locator(".ledger-movements")).toBeVisible();
  const payment = rowOf(target, PAYMENT);
  await expect(payment).toHaveCount(1);
  const fixing = label("desktop.ledger.status.needs_fixing_count", {
    count: 3,
  });
  await expect(status(payment)).toContainText(fixing);
  return fixing;
}

/** Links the payment to its invoice from the queue, saves the link and
 * reads the payment among every movement again. */
async function linkAndSave(target: Page, beforeSaving?: () => Promise<void>) {
  await showView(target, "to_match");
  await expect(queue(target)).toBeVisible();
  await queue(target)
    .locator(".ledger-match-item")
    .filter({ hasText: PAYMENT })
    .locator(".ledger-match-link")
    .click();
  await target.locator(".ledger-tray .ledger-tray-review").click();
  await expect(review(target)).toBeVisible();
  const save = review(target).locator(".ledger-apply-save");
  await expect(save).not.toHaveAttribute("aria-disabled", "true");
  await beforeSaving?.();
  await save.click();
  await expect(review(target).locator(".ledger-apply-done")).toBeVisible({
    timeout: 20_000,
  });
  await review(target).locator(".ledger-apply-done").click();
  // A linked movement leaves the queue's view; it is read among all of them.
  await showView(target, "all");
  return status(rowOf(target, PAYMENT));
}

test("a payment linked to its invoice reads done as soon as the link is saved", async ({
  page: target,
}) => {
  const fixing = await openPayment(target);
  const linked = await linkAndSave(target);
  // Linked, nothing is left to fix, and no check was asked for by hand.
  await expect(linked).toContainText(label("desktop.ledger.status.done"));
  await expect(linked).not.toContainText(fixing);
});

test("a check after the link that fails says so, and the row keeps no earlier count", async ({
  page: target,
}) => {
  const fixing = await openPayment(target);
  const linked = await linkAndSave(target, () =>
    // The page's readiness check is the status read of its own period;
    // other views read the status without one.
    target.evaluate(() => {
      const ledger = window.__scenarioLedger!;
      const period =
        ledger
          .requests("ledger.status")
          .map((request) => request.period)
          .filter((period) => period != null)
          .at(-1) ?? null;
      ledger.nextReads("ledger.status", 1, { period });
    }),
  );
  await expect(target.locator(".ledger-readiness")).toContainText(
    label("desktop.ledger.readiness.failed"),
  );
  await expect(linked.locator("[data-status]")).toHaveAttribute(
    "data-status",
    "unmeasured",
  );
  await expect(linked).not.toContainText(fixing);
});
