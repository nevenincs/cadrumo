import { expect, test, type Locator, type Page } from "@playwright/test";
import { label } from "../support/strings";

// A notification AEAT shows as read opens its document inside the AEAT data
// page: the reading the product made of it, the reason it gave for not
// reading it, or that the profile does not hold it yet with the door that
// brings it. Nothing sends the person to the workspace to read it.

async function open(target: Page) {
  await target.goto("/scenarios.html?scenario=aeat-sync&latency=0&bar=off");
  await target.keyboard.press("ControlOrMeta+Shift+KeyK");
  const input = target.locator(".palette").getByRole("combobox", {
    name: label("desktop.palette.label"),
  });
  await expect(input).toBeFocused();
  await input.fill("aeat-sync");
  await target.keyboard.press("Enter");
  const page = target.locator(".aeat-sync-page");
  await expect(page).toBeVisible();
  await page
    .getByRole("button", {
      name: label("desktop.aeat_sync.bring_all"),
      exact: true,
    })
    .click();
  const dialog = target.getByRole("dialog");
  await dialog
    .getByRole("button", {
      name: label("desktop.aeat_sync.update"),
      exact: true,
    })
    .click();
  await expect(dialog).toHaveCount(0);
  const results = page.getByTestId("aeat-sync-results");
  await expect(results).toBeVisible();
  return results.locator('[data-area="notifications"]');
}

const row = (area: Locator, subject: string) =>
  area.locator("li", { hasText: subject });
const opener = (scope: Locator) =>
  scope.getByRole("button", {
    name: label("desktop.aeat_sync.results.notifications.document.open"),
    exact: true,
  });
const panel = (scope: Locator) =>
  scope.getByRole("region", {
    name: label("desktop.aeat_sync.results.notifications.document.title"),
    exact: true,
  });
const calls = (target: Page, prefix: string) =>
  target.evaluate(
    (start: string) =>
      (window.__scenarioHostCalls ?? []).filter((call: string) =>
        call.startsWith(start),
      ),
    prefix,
  );

test("an unread notification offers no document, so opening it stays a decision taken at AEAT", async ({
  page: target,
}) => {
  const area = await open(target);
  const unread = row(area, "Aviso de vencimiento de plazo");
  await expect(unread).toHaveCount(1);
  await expect(opener(unread)).toHaveCount(0);
});

test("a held document shows the reading the product made of it", async ({
  page: target,
}) => {
  const area = await open(target);
  const read = row(area, "Comunicación sobre el modelo 130");
  await opener(read).click();
  const shown = panel(read);
  await expect(shown.locator(".notification-reading")).toBeVisible();
  await expect(shown).toContainText(
    label("desktop.aeat_sync.results.notifications.document.kind_sancion"),
  );
  await expect(shown).toContainText("2024GRC71000012K");
  await expect(shown).toContainText(
    label(
      "desktop.aeat_sync.results.notifications.document.importe_a_ingresar",
    ),
  );
  // A figure the document does not carry is not shown as zero.
  await expect(shown).not.toContainText(
    label("desktop.aeat_sync.results.notifications.document.diferencia"),
  );
  expect(await calls(target, "aeatSyncResults.openDocument")).toEqual([
    "aeatSyncResults.openDocument DEMO0130",
  ]);
  expect(await calls(target, "aeatSyncResults.captureDocument")).toEqual([]);
});

test("a document not yet held is brought on the person's word, then shows the reason it could not be read", async ({
  page: target,
}) => {
  const area = await open(target);
  const read = row(area, "Acuse de recibo de la declaración anual");
  await opener(read).click();
  const shown = panel(read);
  await expect(shown).toContainText(
    label("desktop.aeat_sync.results.notifications.document.not_captured"),
  );
  expect(await calls(target, "aeatSyncResults.captureDocument")).toEqual([]);
  await shown
    .getByRole("button", {
      name: label("desktop.aeat_sync.results.notifications.document.capture"),
      exact: true,
    })
    .click();
  await expect(shown).toContainText(
    label("desktop.aeat_sync.results.notifications.document.unparsed"),
  );
  await expect(shown.locator(".notification-document-refusal")).toHaveText(
    label(
      "desktop.aeat_sync.results.notifications.document.refusal.figures_missing",
    ),
  );
  expect(await calls(target, "aeatSyncResults.captureDocument")).toEqual([
    "aeatSyncResults.captureDocument DEMO0100",
  ]);
});
