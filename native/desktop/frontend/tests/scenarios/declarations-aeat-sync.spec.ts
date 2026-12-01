import { expect, test, type Page } from "@playwright/test";
import { listOf } from "../../src/shared/lists";
import { label } from "../support/strings";

// The declarations' sync leads to the one AEAT data page and its own update
// of what the AEAT has as filed: the page asks first, then checks what the
// update needs and runs it. It never opens the terminal workspace.

async function openDeclarations(page: Page, scenario: string) {
  await page.goto(`/scenarios.html?scenario=${scenario}&latency=0&bar=off`);
  await expect(page.locator(".rail")).toBeVisible();
  await page.locator("[data-rail=declarations]").click();
  await expect(page.locator(".declarations-aeat-sync")).toBeVisible();
}

const starts = (page: Page) =>
  page.evaluate(() =>
    (window.__scenarioHostCalls ?? []).filter((call: string) =>
      call.startsWith("aeatSync.start"),
    ),
  );

const filedAreas = () =>
  label("desktop.aeat_sync.update_area", {
    area: listOf("en", [
      label("desktop.aeat_sync.area.filed.name"),
      label("desktop.aeat_sync.area.expedientes.name"),
    ]),
  });

async function confirmFiled(page: Page) {
  const dialog = page.getByRole("dialog", { name: filedAreas(), exact: true });
  await expect(dialog).toContainText(label("desktop.aeat_sync.confirm"));
  await dialog
    .getByRole("button", {
      name: label("desktop.aeat_sync.update"),
      exact: true,
    })
    .click();
  await expect(dialog).toHaveCount(0);
}

test("the declarations' sync updates what the AEAT has as filed from the AEAT data page", async ({
  page,
}) => {
  await openDeclarations(page, "aeat-sync");
  await expect(page.locator(".declarations-aeat-sync")).toHaveText(
    label("desktop.declarations.aeat_sync"),
  );
  await page.locator(".declarations-aeat-sync").click();
  await expect(page.locator(".aeat-sync-page")).toBeVisible();
  await confirmFiled(page);
  await expect
    .poll(() => starts(page))
    .toEqual(["aeatSync.start filed,expedientes"]);
});

test("cancelling the asked update starts nothing and stays on the AEAT data page", async ({
  page,
}) => {
  await openDeclarations(page, "aeat-sync");
  await page.locator(".declarations-aeat-sync").click();
  const dialog = page.getByRole("dialog", { name: filedAreas(), exact: true });
  await dialog
    .getByRole("button", {
      name: label("desktop.aeat_sync.before.cancel"),
      exact: true,
    })
    .click();
  await expect(page.locator(".aeat-sync-page [data-area=filed]")).toBeVisible();
  expect(await starts(page)).toEqual([]);
});

test("AEAT access not set up is said first, with the way to the access editor, before any download", async ({
  page,
}) => {
  await openDeclarations(page, "aeat-sync-unset");
  await page.locator(".declarations-aeat-sync").click();
  await confirmFiled(page);
  const card = page.getByTestId("aeat-sync-access");
  await expect(card).toContainText(
    label("desktop.aeat_sync.before.access_title"),
  );
  await expect(page.getByTestId("aeat-sync-browser")).toHaveCount(0);
  expect(await starts(page)).toEqual([]);
  await card
    .getByRole("button", {
      name: label("desktop.aeat_sync.before.access_open"),
      exact: true,
    })
    .click();
  await expect(
    page.getByRole("dialog", {
      name: label("desktop.profile.action.aeat_access"),
      exact: true,
    }),
  ).toBeVisible();
});
