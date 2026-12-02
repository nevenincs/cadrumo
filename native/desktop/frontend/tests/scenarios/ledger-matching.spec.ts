import { expect, test, type Locator, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { label } from "../support/strings";

// The To match pair queue over the scenario's `documents` ledger: one best
// invoice per movement, ranked on its evidence; tied invoices open a
// chooser and tied movements point at each other; staging a link takes
// away every suggestion that competes with it; one-sided links get a
// staged repair where a link mends both sides. Every value is synthetic.

const queue = (target: Page) => target.locator(".ledger-match-queue");
const item = (target: Page, description: string) =>
  queue(target).locator(".ledger-match-item").filter({ hasText: description });

async function openPanel(
  target: Page,
  scheme?: "light" | "dark",
  ledger = "documents",
) {
  if (scheme)
    await target.addInitScript((appearance) => {
      localStorage.setItem(
        "cadrumo-shell-layout",
        JSON.stringify({ prefs: { appearance } }),
      );
    }, scheme);
  await target.goto(
    `/scenarios.html?scenario=ledger&latency=0&bar=off&ledger=${ledger}`,
  );
  await target.locator("[data-rail=ledger]").click();
  await expect(target.locator(".ledger-movements")).toBeVisible();
  await target.locator(".ledger-views").click();
  await target
    .getByRole("menuitemradio", { name: label("desktop.ledger.view.to_match") })
    .click();
  // The views menu stays open on a choice; it closes on Escape.
  await target.keyboard.press("Escape");
  await expect(target.getByRole("menu")).toHaveCount(0);
  // The view's side list; where the panel is closed, open it on its queue.
  const opened = await queue(target)
    .waitFor({ timeout: 2000 })
    .then(() => true)
    .catch(() => false);
  if (!opened) {
    await target.locator(".ledger-movements [role=gridcell]").nth(2).focus();
    await target.keyboard.press("Alt+KeyI");
    await target
      .locator(".ledger-panel")
      .getByRole("radio", {
        name: label("desktop.ledger.inspector.mode_match"),
      })
      .click();
  }
  await expect(queue(target)).toBeVisible();
}

async function openQueue(target: Page, scheme?: "light" | "dark") {
  await openPanel(target, scheme);
  await expect(queue(target).locator(".ledger-match-list")).toBeVisible();
}

test("an empty queue says how many movements still wait for an invoice", async ({
  page: target,
}) => {
  await openPanel(target, undefined, "fixture");
  const waiting = await target
    .locator(".ledger-movements [data-kind=data]")
    .count();
  expect(waiting).toBeGreaterThan(0);
  await expect(queue(target).locator(".ledger-match-empty")).toHaveText(
    label("desktop.ledger.matching.empty_waiting", { count: waiting }),
  );
});

test("each movement shows its one best invoice with the evidence it stands on", async ({
  page: target,
}) => {
  await openQueue(target);
  const turia = item(target, "TRANSF IMPRENTA TURIA");
  await expect(turia).toContainText("GT-2026-0917");
  await expect(turia.locator(".ledger-match-chip")).toHaveText([
    label("desktop.ledger.matching.chip.number"),
    label("desktop.ledger.matching.chip.after", { count: 18 }),
    label("desktop.ledger.matching.chip.counterparty"),
    label("desktop.ledger.matching.chip.amount"),
  ]);
  await expect(turia).not.toHaveAttribute("data-ambiguous", "true");
  await expect(turia.locator(".ledger-match-link")).toHaveAccessibleDescription(
    label("desktop.ledger.matching.link_named", {
      number: "GT-2026-0917",
      description: "TRANSF IMPRENTA TURIA FRA GT-2026-0917",
    }),
  );
  // A movement already linked is never offered again.
  await expect(item(target, "ARROYO ASESORES SEPT")).toHaveCount(0);
});

test("tied invoices open a chooser, and the link chosen is staged", async ({
  page: target,
}) => {
  await openQueue(target);
  const arroyo = item(target, "ARROYO ASESORES CUOTA OCT");
  await expect(arroyo).toHaveAttribute("data-ambiguous", "true");
  await expect(arroyo.locator(".ledger-match-link")).toHaveCount(0);
  await arroyo.locator(".ledger-match-choose").click();
  const chooser = arroyo.locator(".ledger-match-chooser");
  await expect(chooser.getByRole("radio")).toHaveCount(2);
  const chosen = arroyo.locator(".ledger-match-chosen");
  await expect(chosen).toBeDisabled();
  await chooser.getByRole("radio", { name: /AA-2026-119/ }).check();
  await chosen.click();
  await expect(queue(target).locator(".ledger-match-toast")).toHaveText(
    label("desktop.ledger.matching.staged_toast"),
  );
  await expect(arroyo).toHaveCount(0);
  await expect(queue(target).locator(".ledger-match-staged")).toBeVisible();
  await expect(target.locator(".ledger-tray")).toBeVisible();
});

test("staging a link takes away the suggestions that compete for the same invoice", async ({
  page: target,
}) => {
  await openQueue(target);
  const norte = queue(target)
    .locator(".ledger-match-item")
    .filter({ hasText: "NORTE DIGITAL PAGO" });
  await expect(norte).toHaveCount(2);
  for (const at of [0, 1]) {
    await expect(norte.nth(at)).toHaveAttribute("data-ambiguous", "true");
    await expect(norte.nth(at)).toContainText(
      label("desktop.ledger.matching.partial"),
    );
  }
  await norte.first().locator(".ledger-match-link").click();
  await expect(norte).toHaveCount(0);
});

test("one-sided links get a staged repair where a link mends both sides", async ({
  page: target,
}) => {
  await openQueue(target);
  const oneSided = queue(target).locator(".ledger-match-inconsistency");
  const listed = oneSided.filter({ hasText: "CORREOS ENVIO PAQUETE" });
  await expect(listed).toHaveAttribute("data-direction", "invoice-only");
  const citing = oneSided.filter({ hasText: "PAPELERIA TRAZO 0412" });
  await expect(citing).toHaveAttribute("data-direction", "transaction-only");
  const lost = oneSided.filter({ hasText: "COPISTERIA CENTRO" });
  await expect(lost.locator(".ledger-match-no-repair")).toHaveText(
    label("desktop.ledger.matching.no_repair.invoice_missing"),
  );
  await listed.locator(".ledger-match-repair").click();
  await expect(listed).toContainText(
    label("desktop.ledger.matching.repair_staged"),
  );
  await expect(target.locator(".ledger-tray")).toBeVisible();
});

test("choosing a pair opens that movement in the same panel", async ({
  page: target,
}) => {
  await openQueue(target);
  await item(target, "TRANSF IMPRENTA TURIA")
    .locator(".ledger-match-pick")
    .click();
  await expect(target.locator(".ledger-panel")).toHaveAttribute(
    "data-mode",
    "movement",
  );
  await expect(queue(target)).toHaveCount(0);
});

// ---- Accessibility -------------------------------------------------------------

const engine = readFileSync(
  fileURLToPath(
    new URL("../../node_modules/axe-core/axe.min.js", import.meta.url),
  ),
  "utf8",
);
async function audit(target: Page, scope: Locator) {
  await target.evaluate(engine);
  const selector = await scope.evaluate((node) => {
    node.setAttribute("data-audit", "");
    return "[data-audit]";
  });
  return target.evaluate(async (context) => {
    const axe = (
      window as unknown as {
        axe: {
          run(
            context: unknown,
            options: unknown,
          ): Promise<{
            violations: { id: string; nodes: { target: string[] }[] }[];
          }>;
        };
      }
    ).axe;
    const result = await axe.run(context, { resultTypes: ["violations"] });
    return result.violations.map((violation) => ({
      id: violation.id,
      nodes: violation.nodes.map((node) => node.target.join(" ")),
    }));
  }, selector);
}

for (const scheme of ["light", "dark"] as const)
  test(`the pair queue has no accessibility violations (${scheme})`, async ({
    page: target,
  }) => {
    await openQueue(target, scheme);
    await expect(target.locator("html")).toHaveAttribute("data-scheme", scheme);
    const arroyo = item(target, "ARROYO ASESORES CUOTA OCT");
    await arroyo.locator(".ledger-match-choose").click();
    expect(await audit(target, queue(target))).toEqual([]);
  });

test("an unlinked invoice's linked cell leads to the To match queue", async ({
  page: target,
}) => {
  await target.goto(
    "/scenarios.html?scenario=ledger&latency=0&bar=off&ledger=documents",
  );
  await target.locator("[data-rail=ledger]").click();
  await target
    .getByRole("tab", { name: label("desktop.ledger.section.invoices") })
    .click();
  await target.locator(".pane-docs .pane-head .ledger-period").click();
  await target.locator(".ledger-period-all").click();
  const unlinked = target.locator(".ledger-invoices .ledger-invoice-link");
  await expect(unlinked.first()).toBeVisible();
  await unlinked.first().click();
  // The link is made where invoices are matched to movements.
  await expect(target.locator(".ledger-movements")).toBeVisible();
  await expect(queue(target)).toBeVisible();
});

test("a movement's invoice mark leads to its invoice in the inspector", async ({
  page: target,
}) => {
  await target.goto(
    "/scenarios.html?scenario=ledger&latency=0&bar=off&ledger=documents",
  );
  await target.locator("[data-rail=ledger]").click();
  await expect(target.locator(".ledger-movements")).toBeVisible();
  const mark = target.locator(".ledger-movements button.ledger-match").first();
  await expect(mark).toBeVisible();
  const row = mark.locator("xpath=ancestor::*[@role='row'][1]");
  await mark.click();
  await expect(row).toHaveAttribute("aria-selected", "true");
  await expect(
    target.locator('.ledger-panel [data-section-body="invoice"]'),
  ).toBeVisible();
});

test("a movement's invoice mark leads to its invoice with the inspector already open, by pointer and by keyboard", async ({
  page: target,
}) => {
  await target.goto(
    "/scenarios.html?scenario=ledger&latency=0&bar=off&ledger=documents",
  );
  await target.locator("[data-rail=ledger]").click();
  await expect(target.locator(".ledger-movements")).toBeVisible();
  const marks = target.locator(".ledger-movements button.ledger-match");
  await expect(marks.first()).toBeVisible();
  // The inspector is open on another movement, at its first section.
  await target
    .locator(".ledger-movements [role=row][data-kind=data]")
    .first()
    .locator("[role=gridcell]")
    .nth(2)
    .click();
  await target.keyboard.press("Alt+I");
  await expect(target.locator(".ledger-panel")).toBeVisible();
  const invoice = target.locator('.ledger-panel [data-section-body="invoice"]');
  // The row is held by its key: selecting it scrolls the grid, which draws
  // further rows, so "the last mark" names another row afterwards.
  const key = await marks
    .last()
    .locator("xpath=ancestor::*[@role='row'][1]")
    .getAttribute("data-key");
  expect(key).not.toBeNull();
  const row = target.locator(`.ledger-movements [role=row][data-key="${key}"]`);
  await row.locator("button.ledger-match").click();
  await expect(row).toHaveAttribute("aria-selected", "true");
  await expect(invoice).toBeVisible();
  await expect(invoice.locator("h3")).toBeInViewport();
  // The cell's own activation does the same.
  await target
    .locator(".ledger-movements [role=row][data-kind=data]")
    .first()
    .locator("[role=gridcell]")
    .nth(2)
    .click();
  // The grid's own keys reach the movement's invoice cell: focusing a cell
  // from outside does not move the grid's active cell.
  await target.keyboard.press("End");
  const focusedRow = () =>
    target.evaluate(
      () =>
        document.activeElement
          ?.closest("[role=row]")
          ?.getAttribute("data-key") ?? null,
    );
  for (let guard = 0; guard < 80 && (await focusedRow()) !== key; guard += 1)
    await target.keyboard.press("ArrowDown");
  await expect(row.locator("[data-column=invoice]")).toBeFocused();
  await target.keyboard.press("Enter");
  await expect(row).toHaveAttribute("aria-selected", "true");
  await expect(invoice.locator("h3")).toBeInViewport();
});
