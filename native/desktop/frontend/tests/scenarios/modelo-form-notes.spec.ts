import { expect, test, type Page } from "@playwright/test";
import { formNotes, openFormNotes } from "../support/scenarioModelo";
import { label } from "../support/strings";

// What is said about a declaration's whole form, the statements it serves
// and the figures for earlier returns it does not hold, is not drawn on the
// pages: the pages' boxes take the view's whole height, down to the window's
// bottom, and the notes open over them from one control in the form's
// toolbar, which counts what they hold. Every note stays reachable there.

const workspace = (target: Page) => target.locator(".declarations-workspace");
const form = (target: Page) => workspace(target).locator("[data-modelo-form]");

async function openDeclaration(target: Page) {
  await target.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  await target.locator("[data-rail=declarations]").click();
  await target
    .locator(".declarations-page")
    .getByRole("grid")
    .locator("[data-kind=data]")
    .filter({ hasText: "Modelo 130" })
    .first()
    .dblclick();
  await expect(
    workspace(target).getByRole("heading", { level: 1 }),
  ).toBeVisible();
  await expect(form(target)).toBeVisible();
}

test.beforeEach(async ({ page: target }) => {
  await target.addInitScript(() => {
    localStorage.removeItem("cadrumo-shell-layout");
    localStorage.removeItem("cadrumo-pane-preferences");
  });
});

for (const size of [
  { width: 1440, height: 1050 },
  { width: 1280, height: 800 },
  { width: 900, height: 700 },
]) {
  test(`at ${size.width} by ${size.height} the boxes reach the window's bottom with no notes drawn above them`, async ({
    page: target,
  }) => {
    await target.setViewportSize(size);
    await openDeclaration(target);
    // By default the details go beside the form or wait closed: nothing is
    // drawn under it.
    const area = workspace(target).locator("[data-details]");
    await expect(area).not.toHaveAttribute("data-details", "bottom");
    // No band, no line and none of the notes are drawn in the form view.
    await expect(workspace(target).locator("[data-form-band]")).toHaveCount(0);
    await expect(
      workspace(target).locator("section[data-statements]"),
    ).toHaveCount(0);
    await expect(
      workspace(target).locator("section[data-prior-values]"),
    ).toHaveCount(0);
    await expect(
      workspace(target).locator(
        "[role=separator][aria-orientation=horizontal]",
      ),
    ).toHaveCount(0);
    // The boxes' scroller runs from under the page's tabs to the window's
    // bottom.
    const box = await form(target).evaluate((element) => {
      const drawn = element.getBoundingClientRect();
      const above = element.previousElementSibling?.getBoundingClientRect();
      return { top: drawn.top, bottom: drawn.bottom, above: above?.bottom };
    });
    expect(box.bottom).toBeGreaterThanOrEqual(size.height - 1);
    expect(box.bottom).toBeLessThanOrEqual(size.height + 1);
    expect(box.above).toBeDefined();
    expect(Math.abs(box.top - (box.above ?? 0))).toBeLessThanOrEqual(1);
    // Nothing in a box's row runs past the list's edges: its words wrap.
    const overflowing = () =>
      form(target).evaluate((element) => {
        const edge = element.getBoundingClientRect();
        return [...element.querySelectorAll("[role=row][data-key] *")]
          .filter((part) => {
            const drawn = part.getBoundingClientRect();
            return (
              drawn.width > 0 &&
              (drawn.right > edge.right + 1 || drawn.left < edge.left - 1)
            );
          })
          .map((part) => part.textContent?.trim().slice(0, 40) ?? "");
      });
    expect(await overflowing()).toEqual([]);
    // Choosing a box shows its details beside the boxes, never under them.
    await form(target).locator("[role=row][data-key]").first().click();
    await expect(area).toHaveAttribute("data-details", "side");
    const after = await form(target).evaluate(
      (element) => element.getBoundingClientRect().bottom,
    );
    expect(after).toBeGreaterThanOrEqual(size.height - 1);
    expect(after).toBeLessThanOrEqual(size.height + 1);
    expect(await overflowing()).toEqual([]);
  });
}

test("the notes open over the pages from the form's toolbar, counted, titled and whole", async ({
  page: target,
}) => {
  await target.setViewportSize({ width: 1440, height: 1050 });
  await openDeclaration(target);
  const door = workspace(target).locator("[data-form-notes-door]");
  await expect(door).toBeVisible();
  await expect(door).toContainText(label("desktop.modelo.band.label"));
  // Its name is its drawn words and count, so a spoken name matches the
  // label seen.
  await expect(door).toHaveAccessibleName(
    new RegExp(`^${label("desktop.modelo.band.label")} [0-9]+$`),
  );
  await expect(door).toHaveAttribute("aria-expanded", "false");
  const before = await form(target).evaluate(
    (element) => element.getBoundingClientRect().height,
  );
  const notes = await openFormNotes(target);
  // Titled, saying what it holds, and named by its title.
  await expect(notes).toHaveAccessibleName(label("desktop.modelo.band.label"));
  await expect(
    notes.getByText(label("desktop.modelo.band.lead")),
  ).toBeVisible();
  // Each earlier-return figure the form serves is listed, as many as the
  // control counts with the statements.
  const prior = notes.locator("section[data-prior-values]");
  await expect(prior).toBeVisible();
  const statements = await notes.locator("li[data-statement]").count();
  const figures = await prior.locator("[data-prior-entry]").count();
  expect(figures).toBeGreaterThan(0);
  await expect(door.locator("[data-slot=badge]")).toHaveText(
    String(statements + figures),
  );
  // Opening the notes takes no height from the boxes.
  expect(
    await form(target).evaluate(
      (element) => element.getBoundingClientRect().height,
    ),
  ).toBe(before);
  // Escape closes the notes back onto their control.
  await target.keyboard.press("Escape");
  await expect(formNotes(target)).toHaveCount(0);
  await expect(door).toBeFocused();
});
