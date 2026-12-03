import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings";

// Full screen is the whole screen, as F11 makes it on every platform: the
// row at the top of the window, with the window's controls, the app's name,
// the background tasks and the account, goes with the system's own title
// bar, and the page starts at the screen's top edge. F11 and Escape leave
// it, through the host's window, and bring the row back.

const workspace = (target: Page) => target.locator(".declarations-workspace");
const titlebar = (target: Page) =>
  target.getByRole("banner", {
    name: label("desktop.titlebar.label"),
    exact: true,
  });

async function openDeclaration(target: Page) {
  await target.goto(
    "/scenarios.html?scenario=ledger&latency=0&bar=off&window=port",
  );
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
}

/** Every part of the top row that is drawn, by its name. */
const topRow = (target: Page) =>
  [
    titlebar(target),
    target.locator(".titlebar-brand"),
    target.locator(".window-controls"),
    target.locator(".titlebar-account"),
    target.locator(".titlebar-tasks"),
    target.getByRole("button", {
      name: label("desktop.titlebar.close"),
      exact: true,
    }),
    target.getByRole("button", {
      name: label("desktop.titlebar.minimize"),
      exact: true,
    }),
  ] as const;

const fullscreenActions = (target: Page) =>
  target.evaluate(() =>
    window
      .__scenarioWindow!.actions()
      .filter((action) => action.includes("fullscreen")),
  );

test("F11 hides the whole top row, the page takes the screen, and F11 and Escape leave", async ({
  page: target,
}) => {
  await target.setViewportSize({ width: 1440, height: 1050 });
  await openDeclaration(target);
  await expect(titlebar(target)).toBeVisible();
  const shell = target.locator(".shell");
  const top = async () =>
    (await shell.boundingBox())?.y ?? Number.POSITIVE_INFINITY;
  expect(await top()).toBeGreaterThan(0);

  await target.keyboard.press("F11");
  for (const part of topRow(target)) await expect(part).toBeHidden();
  await expect.poll(top).toBe(0);
  await expect(workspace(target).locator("[data-modelo-form]")).toBeVisible();
  expect(await fullscreenActions(target)).toEqual(["toggle_fullscreen"]);

  await target.keyboard.press("Escape");
  await expect(titlebar(target)).toBeVisible();
  await expect(
    target.getByRole("button", {
      name: label("desktop.titlebar.close"),
      exact: true,
    }),
  ).toBeVisible();
  expect(await top()).toBeGreaterThan(0);

  await target.keyboard.press("F11");
  await expect(titlebar(target)).toBeHidden();
  await target.keyboard.press("F11");
  await expect(titlebar(target)).toBeVisible();
  expect(await fullscreenActions(target)).toEqual([
    "toggle_fullscreen",
    "leave_fullscreen",
    "toggle_fullscreen",
    "leave_fullscreen",
  ]);
});
