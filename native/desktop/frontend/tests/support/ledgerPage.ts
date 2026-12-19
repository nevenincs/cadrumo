import { expect, type Locator, type Page } from "@playwright/test";
import { label } from "./strings";

// The Ledger page as a person works it in the scenario window.

/** Shows a column through the columns menu, as a person does where the
 * page's starting preset gives it up for want of room. */
export async function showLedgerColumn(target: Page, column: string) {
  const ledger = target.locator(".ledger-page");
  await ledger
    .getByRole("button", {
      name: new RegExp(`^${label("desktop.ledger.columns.title")}`),
    })
    .click();
  const box = target
    .locator(`.ledger-columns li[data-column=${column}]`)
    .getByRole("checkbox");
  if (!(await box.isChecked())) await box.check();
  await target.keyboard.press("Escape");
  await expect(
    ledger
      .getByRole("grid")
      .locator(`[role=columnheader][data-header-column=${column}]`),
  ).toHaveCount(1);
}

/** A control of the Movements toolbar, on its row or, where the row is too
 * narrow for it, in the row's "more" menu, which is opened first. */
export async function ledgerToolbarControl(
  target: Page,
  control: "selection" | "group" | "density",
  openMore: (more: Locator) => Promise<void> = (more) => more.click(),
): Promise<Locator> {
  const toolbar = target.locator(".ledger-page .ledger-toolbar");
  const more = toolbar.locator(".ledger-toolbar-more");
  const [onRow, inMenu] = {
    selection: [
      toolbar.locator("button.ledger-selection-actions"),
      target.locator("[role=menuitem].ledger-selection-actions"),
    ],
    group: [
      toolbar.getByRole("button", {
        name: label("desktop.ledger.group.title"),
      }),
      target.getByRole("menuitem", {
        name: label("desktop.ledger.group.title"),
      }),
    ],
    density: [
      toolbar.getByRole("button", {
        name: label("desktop.ledger.density.comfortable"),
      }),
      target.getByRole("menuitemcheckbox", {
        name: label("desktop.ledger.density.comfortable"),
      }),
    ],
  }[control] as [Locator, Locator];
  await expect(onRow.or(more).first()).toBeVisible();
  if (await onRow.isVisible()) return onRow;
  await openMore(more);
  await expect(inMenu).toBeVisible();
  return inMenu;
}

/** Opens the Ledger's Assets tab in the scenario window, on its Stock area
 * where `stock` is given. */
export async function openLedgerAssets(
  target: Page,
  { stock = false, language = "en" } = {},
) {
  await target.goto(
    `/scenarios.html?scenario=ledger&latency=0&bar=off&lang=${language}`,
  );
  await target.locator("[data-rail=ledger]").click();
  await expect(target.locator(".ledger-page").getByRole("grid")).toBeVisible();
  await target
    .locator(".pane-docs .pane-head")
    .getByRole("tab", {
      name: label("desktop.ledger.section.assets", {}, language),
    })
    .click();
  await expect(target.locator(".ledger-assets")).toBeVisible();
  if (stock)
    await target
      .getByRole("tab", {
        name: label("desktop.ledger.assets.area.stock", {}, language),
        exact: true,
      })
      .click();
}
