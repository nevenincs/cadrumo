import { expect, test } from "@playwright/test";
import { label } from "../support/strings";

// The import dialog names what it imports beside its title on every step,
// and the chosen kind on the chooser carries a mark besides its surface, so
// a missed click on the chooser shows before anything is read. Every value
// is synthetic.

test("the import dialog shows the chosen kind in its header and on the chooser", async ({
  page: target,
}) => {
  await target.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  await target.locator("[data-rail=ledger]").click();
  await expect(target.locator(".ledger-movements")).toBeVisible();
  await target
    .getByRole("button", {
      name: label("desktop.ledger.action.import"),
      exact: true,
    })
    .click();
  const dialog = target.getByRole("dialog", {
    name: label("desktop.ledger.import.title"),
  });
  const shown = dialog.locator(".ledger-import-kind");
  const chooser = dialog.getByRole("radiogroup", {
    name: label("desktop.ledger.import.what"),
  });
  for (const kind of ["bank", "book", "documents"]) {
    const words = label(`desktop.ledger.import.kind.${kind}`);
    await chooser.getByRole("radio", { name: words, exact: true }).click();
    await expect(shown).toHaveText(words);
    await expect(shown).toHaveAttribute("data-kind", kind);
    const chosen = chooser.getByRole("radio", { checked: true });
    await expect(chosen).toHaveAccessibleName(words);
    // The mark is drawn only on the chosen segment.
    await expect(chosen.locator("svg")).toHaveCount(1);
    await expect(
      chooser.getByRole("radio", { checked: false }).locator("svg"),
    ).toHaveCount(0);
  }
});
