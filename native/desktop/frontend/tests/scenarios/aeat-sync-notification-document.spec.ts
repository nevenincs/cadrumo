import { expect, test, type Locator, type Page } from "@playwright/test";
import { label } from "../support/strings";

// The AEAT's messages inside the AEAT data page. One whose PDF is stored
// opens at once and asks AEAT for nothing. One that waits to be opened is
// opened at AEAT, which notifies the person, only through its legal notice:
// one message, one tick, one press, one request.

const WAITING = "Requerimiento de información sobre el modelo 303";
const UNEXPECTED_PAGE = "*Aviso de vencimiento de plazo";
const LOST_ANSWER = "Propuesta de liquidación provisional del IRPF";
const HELD = "Comunicación sobre el modelo 130";
const TO_BRING = "Acuse de recibo de la declaración anual";
const OPENED_BEFORE = "Notificación de la resolución del recurso de reposición";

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
      name: label("desktop.aeat_sync.get"),
      exact: true,
    })
    .click();
  const dialog = target.getByRole("dialog");
  await dialog
    .getByRole("button", {
      name: label("desktop.aeat_sync.get"),
      exact: true,
    })
    .click();
  await expect(dialog).toHaveCount(0);
  const results = page.getByTestId("aeat-sync-results");
  await expect(results).toBeVisible();
  return results.locator('[data-area="notifications"]');
}

const row = (area: Locator, subject: string) =>
  area.locator("li.aeat-message", { hasText: subject });
const button = (scope: Locator, key: string) =>
  scope.getByRole("button", { name: label(key), exact: true });
const viewer = (scope: Locator) =>
  button(scope, "desktop.aeat_sync.results.notifications.document.open");
const document = (scope: Locator) =>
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
const submissions = (target: Page) =>
  calls(target, "aeatSyncResults.openMessage");
const captures = (target: Page) =>
  calls(target, "aeatSyncResults.captureMessage");

/** The legal notice of one message, by its subject. */
async function notice(target: Page, area: Locator, subject: string) {
  await button(
    row(area, subject),
    "desktop.aeat_sync.messages.open.action",
  ).click();
  const panel = target.locator(".aeat-message-opening");
  await expect(panel).toHaveAttribute("data-step", "notice");
  return panel;
}
const tick = (panel: Locator) => panel.getByRole("checkbox");
const confirm = (panel: Locator) =>
  button(panel, "desktop.aeat_sync.messages.open.confirm");

test("the notice names its message, starts unticked, and only the tick lets it be opened", async ({
  page: target,
}) => {
  const area = await open(target);
  const panel = await notice(target, area, WAITING);
  await expect(panel).toContainText(WAITING);
  for (const sentence of ["act", "effect", "periods"])
    await expect(panel).toContainText(
      label(`desktop.aeat_sync.messages.notice.${sentence}`),
    );
  await expect(tick(panel)).not.toBeChecked();
  await expect(confirm(panel)).toBeDisabled();
  await tick(panel).check();
  await expect(confirm(panel)).toBeEnabled();
  await tick(panel).uncheck();
  await expect(confirm(panel)).toBeDisabled();
  expect(await submissions(target)).toEqual([]);
});

const NOTIFIED = "Diligencia de embargo de devolución";
const OTHER_KIND = "Campaña informativa del cuarto trimestre";
const said = (key: string, values: Record<string, string> = {}) =>
  label(`desktop.aeat_sync.messages.${key}`, values);

test("the notice of a letter already notified repeats AEAT's list and claims no effect", async ({
  page: target,
}) => {
  const area = await open(target);
  const panel = await notice(target, area, NOTIFIED);
  const paragraphs = panel.locator(".aeat-message-words");
  const words = await paragraphs.allTextContents();
  const day = /\b\d{2}-\d{2}-\d{4}\b/.exec(words[1] ?? "")?.[0] ?? "";
  expect(day).not.toBe("");
  expect(words).toEqual([
    said("notice.listed.kind", { kind: "Notificación" }),
    said("notice.listed.notified", { date: day }),
    said("state.not_read"),
    said("notice.listed.effect"),
  ]);
  await expect(panel.locator("label")).toHaveText(
    said("notice.listed.acceptance"),
  );
  await expect(panel).not.toContainText(said("notice.effect"));
  await expect(tick(panel)).not.toBeChecked();
  await tick(panel).check();
  await confirm(panel).click();
  await expect(panel).toHaveAttribute("data-step", "opened");
  expect(await submissions(target)).toEqual([
    "aeatSyncResults.openMessage DEMOLATE notice=listed version=1 language=en accepted=true",
  ]);
  await button(panel, "desktop.aeat_sync.messages.open.close").last().click();
  const opened = row(area, NOTIFIED);
  await button(opened, "desktop.aeat_sync.messages.accepted.show").click();
  expect(await opened.locator(".aeat-message-notice").textContent()).toBe(
    [...words, said("notice.listed.acceptance")].join("\n"),
  );
});

test("the notice says what AEAT's list leaves out", async ({
  page: target,
}) => {
  const area = await open(target);
  const other = await notice(target, area, OTHER_KIND);
  await expect(other.locator(".aeat-message-words")).toHaveText([
    said("notice.listed.kind", { kind: "Comunicación" }),
    said("notice.listed.notified", { date: said("not_stated") }),
    said("state.not_read"),
    said("notice.listed.effect"),
  ]);
  await target.keyboard.press("Escape");
  await expect(other).toHaveCount(0);
  const bare = await notice(target, area, said("not_stated"));
  await expect(bare.locator(".aeat-message-words")).toHaveText([
    said("notice.listed.kind", { kind: said("not_stated") }),
    said("notice.listed.notified", { date: said("not_stated") }),
    said("state.unstated"),
    said("notice.listed.effect"),
  ]);
});

test("closing the notice or going to another message forgets the tick", async ({
  page: target,
}) => {
  const area = await open(target);
  let panel = await notice(target, area, WAITING);
  await tick(panel).check();
  await button(panel, "desktop.aeat_sync.messages.open.cancel").last().click();
  await expect(panel).toHaveCount(0);
  panel = await notice(target, area, UNEXPECTED_PAGE);
  await expect(panel).toContainText(UNEXPECTED_PAGE);
  await expect(tick(panel)).not.toBeChecked();
  await target.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
  panel = await notice(target, area, WAITING);
  await expect(tick(panel)).not.toBeChecked();
  await expect(confirm(panel)).toBeDisabled();
  expect(await submissions(target)).toEqual([]);
});

test("Enter opens nothing, from the notice, the tick or the confirm button itself", async ({
  page: target,
}) => {
  const area = await open(target);
  const panel = await notice(target, area, WAITING);
  await target.keyboard.press("Enter");
  await tick(panel).check();
  await tick(panel).press("Enter");
  await confirm(panel).press("Enter");
  await expect(panel).toHaveAttribute("data-step", "notice");
  expect(await submissions(target)).toEqual([]);
});

test("an opened message shows its PDF at once and stands as opened", async ({
  page: target,
}) => {
  const area = await open(target);
  const panel = await notice(target, area, WAITING);
  await tick(panel).check();
  await confirm(panel).dblclick();
  await expect(panel).toHaveAttribute("data-step", "opened");
  await expect(panel.locator("img, canvas").first()).toBeVisible();
  expect(await submissions(target)).toEqual([
    "aeatSyncResults.openMessage DEMOOPEN notice=access version=1 language=en accepted=true",
  ]);
  await button(panel, "desktop.aeat_sync.messages.open.close").last().click();
  const opened = row(area, WAITING);
  await expect(opened.locator(".aeat-message-state")).toHaveText(
    label("desktop.aeat_sync.messages.state.opened"),
  );
  await expect(opened.locator(".aeat-message-open")).toHaveCount(0);
});

test("an unknown outcome offers no second try, only a download to check", async ({
  page: target,
}) => {
  const area = await open(target);
  const panel = await notice(target, area, LOST_ANSWER);
  await tick(panel).check();
  await confirm(panel).click();
  await expect(panel).toHaveAttribute("data-step", "unknown");
  await expect(panel).toContainText(
    label("desktop.aeat_sync.messages.open.unknown"),
  );
  await expect(confirm(panel)).toHaveCount(0);
  await expect(tick(panel)).toHaveCount(0);
  await button(panel, "desktop.aeat_sync.messages.open.sync").click();
  await expect(panel).toHaveCount(0);
  await expect(
    row(area, LOST_ANSWER).locator(".aeat-message-open"),
  ).toHaveCount(0);
  expect(await submissions(target)).toHaveLength(1);
});

test("a page that was not the expected one leaves the message unopened and shows it at AEAT", async ({
  page: target,
}) => {
  const area = await open(target);
  const panel = await notice(target, area, UNEXPECTED_PAGE);
  await tick(panel).check();
  await confirm(panel).click();
  await expect(panel).toHaveAttribute("data-step", "page_not_recognised");
  await button(panel, "desktop.aeat_sync.messages.open.show_page").click();
  await expect.poll(() => calls(target, "openExternal")).toHaveLength(1);
  expect((await calls(target, "openExternal"))[0]).toContain(
    "sede.agenciatributaria.gob.es",
  );
  expect(await submissions(target)).toHaveLength(1);
});

test("a stored PDF opens with AEAT's own fields and asks AEAT for nothing", async ({
  page: target,
}) => {
  const area = await open(target);
  const held = row(area, HELD);
  await viewer(held).click();
  const shown = document(held);
  await expect(shown.locator("dd").first()).toHaveText(HELD);
  await expect(shown.locator("img, canvas").first()).toBeVisible();
  expect(await captures(target)).toEqual([]);
  expect(await submissions(target)).toEqual([]);
});

test("a PDF still at AEAT is brought on the person's word, then shown", async ({
  page: target,
}) => {
  const area = await open(target);
  const read = row(area, TO_BRING);
  await viewer(read).click();
  const shown = document(read);
  await expect(shown).toContainText(
    label("desktop.aeat_sync.results.notifications.document.not_captured"),
  );
  expect(await captures(target)).toEqual([]);
  await shown.locator(".aeat-message-capture").click();
  await expect(shown.locator("img, canvas").first()).toBeVisible();
  expect(await captures(target)).toEqual([
    "aeatSyncResults.captureMessage DEMO0100",
  ]);
});

test("what AEAT leaves empty is said to be not stated", async ({
  page: target,
}) => {
  const area = await open(target);
  const bare = area.locator('[data-group="unstated"] li.aeat-message');
  await expect(bare).toHaveCount(1);
  await expect(bare).toContainText(
    label("desktop.aeat_sync.messages.not_stated"),
  );
  await expect(bare.locator(".aeat-message-state")).toHaveText(
    label("desktop.aeat_sync.messages.state.unstated"),
  );
});

test("a message opened from here keeps the notice the person accepted", async ({
  page: target,
}) => {
  const area = await open(target);
  const opened = row(area, OPENED_BEFORE);
  await expect(opened.locator(".aeat-message-notice")).toHaveCount(0);
  await button(opened, "desktop.aeat_sync.messages.accepted.show").click();
  await expect(opened.locator(".aeat-message-notice")).toContainText(
    label("desktop.aeat_sync.messages.notice.acceptance", {}, "es"),
  );
});
