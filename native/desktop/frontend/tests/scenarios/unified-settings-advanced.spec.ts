import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings.ts";
import {
  FIXTURE_RECOVERY_CODE,
  servedInstallation,
} from "../../src/dev/installationFixture.ts";

const served = servedInstallation("en");
const words = served.catalogue.words;
const offers = served.catalogue.families.flatMap((family) => family.acts);
const handing = offers.find((offer) => offer.delivers_secret)!;
const recoveryRow = (page: Page) =>
  page.locator(`[data-installation-row="${handing.act}"]`);
const recoveryAction = (page: Page) =>
  recoveryRow(page).locator("[data-installation-run]");
const settings = (page: Page) => page.locator(".settings");
const content = (page: Page) => page.locator("[data-installation]");
const search = (page: Page) =>
  settings(page).getByRole("combobox", {
    name: label("desktop.settings.search"),
    exact: true,
  });
const calls = (page: Page) =>
  page.evaluate(() => window.__scenarioHostCalls ?? []);
const actCalls = async (page: Page) =>
  (await calls(page)).filter((call) => call.startsWith("installation.act:"));
const nav = (page: Page, name: string) =>
  settings(page).locator("nav").getByRole("button", { name, exact: true });
const frames = (page: Page) =>
  page.evaluate(
    () =>
      new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
      ),
  );
async function open(page: Page) {
  await page.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&installation=ready&setup=fresh",
  );
  await page.locator('[data-rail="settings"]').click();
  await nav(page, label("desktop.settings.section_data_management")).click();
  await expect(content(page).locator("[data-installation-list]")).toBeVisible();
}
async function handover(page: Page) {
  await open(page);
  await recoveryRow(page)
    .getByLabel(words.passphrase_label, { exact: true })
    .fill("synthetic passphrase");
  await recoveryAction(page).click();
  await expect(
    content(page).locator("[data-installation-handover]"),
  ).toBeVisible();
}
let errors: string[];
test.beforeEach(({ page }) => {
  errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
});
test.afterEach(() => expect(errors).toEqual([]));

test("act search focuses the action row without opening or running it", async ({
  page,
}) => {
  await page.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&installation=ready&setup=fresh",
  );
  await page.locator('[data-rail="settings"]').click();
  const offer = offers.find((offer) => offer.act === "reset_status")!;
  await frames(page);
  const before = await actCalls(page);
  await search(page).fill(offer.label);
  await settings(page)
    .getByRole("option")
    .filter({ hasText: offer.label })
    .first()
    .click();
  const action = content(page).locator(
    `[data-installation-act="${offer.act}"]`,
  );
  await expect(action).toBeFocused();
  await expect(action).toHaveAttribute("aria-expanded", "false");
  expect(await actCalls(page)).toEqual(before);
  await expect(
    content(page).locator("[data-installation-outcome]"),
  ).toHaveCount(0);
});

test("run updates the shared guard synchronously before section, close and another action", async ({
  page,
}) => {
  await open(page);
  await recoveryRow(page)
    .getByLabel(words.passphrase_label, { exact: true })
    .fill("synthetic passphrase");
  await page.evaluate(
    ([appearance, close, act]) => {
      const root = document.querySelector<HTMLElement>(".settings")!;
      root
        .querySelector<HTMLButtonElement>(`[data-installation-act="${act}"]`)!
        .click();
      [...root.querySelectorAll<HTMLButtonElement>("nav button")]
        .find((button) => button.textContent?.trim() === appearance)!
        .click();
      root
        .querySelector<HTMLButtonElement>(
          '[data-installation-act="report_verify_document"]',
        )!
        .click();
      [...root.querySelectorAll<HTMLButtonElement>("button")]
        .find((button) => button.getAttribute("aria-label") === close)!
        .click();
    },
    [
      label("desktop.settings.section_appearance"),
      label("desktop.settings.close"),
      handing.act,
    ],
  );
  await expect(
    content(page).locator("[data-installation-handover]"),
  ).toBeVisible();
  await expect(
    page.locator('[data-settings-section="data-management"]'),
  ).toBeVisible();
  expect(await actCalls(page)).toEqual([`installation.act:${handing.act}`]);
});

test("handover refuses all Settings exit routes while keeping explicit decline operable", async ({
  page,
}) => {
  await handover(page);
  const code = content(page).locator("[data-installation-recovery-code]");
  await expect(
    content(page).locator('[data-installation-act="report_verify_document"]'),
  ).toBeDisabled();
  await nav(page, label("desktop.settings.section_appearance")).click();
  await settings(page)
    .getByRole("button", { name: label("desktop.settings.close"), exact: true })
    .click();
  await page.keyboard.press("Escape");
  await page.mouse.click(1, 1);
  await page.keyboard.press("Control+Comma");
  await page
    .locator('[data-rail="settings"]')
    .evaluate((node) => (node as HTMLButtonElement).click());
  await expect(code).toHaveText(FIXTURE_RECOVERY_CODE);
  await search(page).fill(label("desktop.settings.app_font"));
  await settings(page)
    .getByRole("option")
    .filter({ hasText: label("desktop.settings.app_font") })
    .first()
    .click();
  await expect(code).toHaveText(FIXTURE_RECOVERY_CODE);
  await settings(page)
    .getByRole("button", {
      name: label("desktop.settings.clear_search"),
      exact: true,
    })
    .click();
  await page.keyboard.press("Control+KeyK");
  await page
    .getByRole("combobox", {
      name: label("desktop.palette.label"),
      exact: true,
    })
    .fill(label("desktop.about.open"));
  await page
    .getByRole("option", { name: label("desktop.about.open"), exact: true })
    .click();
  await expect(page.locator(".about")).toHaveCount(0);
  await expect(code).toHaveText(FIXTURE_RECOVERY_CODE);
  await content(page)
    .getByRole("button", { name: words.recovery_cancel, exact: true })
    .click();
  await expect(
    content(page).locator("[data-installation-handover]"),
  ).toHaveCount(0);
  expect(await calls(page)).toContain("installation.read_back:declined");
  await settings(page)
    .getByRole("button", { name: label("desktop.settings.close"), exact: true })
    .click();
  await expect(settings(page)).toHaveCount(0);
  await expect(page.locator('[data-rail="settings"]')).toBeFocused();
});

test("reader and locale replacement preserve machine handover and refresh wording only after settlement", async ({
  page,
}) => {
  await handover(page);
  const before = (await calls(page)).filter(
    (call) => call === "installation.catalogue",
  ).length;
  await page.evaluate(() =>
    window.__scenarioLanguage!.switchAccount("Other profile", "es"),
  );
  await expect(page.locator("html")).toHaveAttribute("lang", "es");
  await frames(page);
  await expect(
    content(page).locator("[data-installation-recovery-code]"),
  ).toHaveText(FIXTURE_RECOVERY_CODE);
  expect(
    (await calls(page)).filter((call) => call === "installation.catalogue")
      .length,
  ).toBe(before);
  await content(page)
    .getByLabel(words.recovery_prompt, { exact: true })
    .fill(FIXTURE_RECOVERY_CODE);
  await content(page)
    .getByRole("button", { name: words.recovery_confirm, exact: true })
    .click();
  await expect(
    content(page).locator("[data-installation-outcome]"),
  ).toBeVisible();
  await expect
    .poll(
      async () =>
        (await calls(page)).filter((call) => call === "installation.catalogue")
          .length,
    )
    .toBeGreaterThan(before);
  await expect(recoveryAction(page)).toHaveText(
    servedInstallation("es")
      .catalogue.families.flatMap((family) => family.acts)
      .find((offer) => offer.delivers_secret)!.label,
  );
  const stored = await page.evaluate(() => JSON.stringify(localStorage));
  expect(stored).not.toContain(FIXTURE_RECOVERY_CODE);
  expect(stored).not.toContain("synthetic passphrase");
});

test("setup search focuses the visible Local AI row without setup or model-read calls from query", async ({
  page,
}) => {
  await open(page);
  await nav(page, label("desktop.settings.section_appearance")).click();
  await frames(page);
  const before = await calls(page);
  await search(page).fill(label("desktop.setup.item.local_ai"));
  await frames(page);
  expect(await calls(page)).toEqual(before);
  await settings(page)
    .getByRole("option")
    .filter({ hasText: label("desktop.setup.item.local_ai") })
    .first()
    .click();
  const row = page.locator('[data-setup-element="local_ai"]');
  await expect(row.locator('[data-setup-row="local_ai"]')).toBeVisible();
  await expect
    .poll(() =>
      row.evaluate((node) => node.contains(node.ownerDocument.activeElement)),
    )
    .toBe(true);
  expect(
    (await calls(page)).filter((call) =>
      /^setup\.(start|answer|remove|cancel)/.test(call),
    ),
  ).toEqual([]);
});

test("setup navigation and re-entry keep the actual digest-bound review unapproved", async ({
  page,
}) => {
  await open(page);
  await nav(page, label("desktop.settings.section_component_setup")).click();
  const row = page.locator('[data-setup-row="browser"]');
  await row
    .getByRole("button", {
      name: label("desktop.setup.action.set_up"),
      exact: true,
    })
    .click();
  await expect(row.locator("[data-setup-review]")).toBeVisible();
  await nav(page, label("desktop.settings.section_appearance")).click();
  await search(page).fill(label("desktop.setup.reject"));
  await settings(page)
    .getByRole("option")
    .filter({ hasText: label("desktop.setup.item.browser") })
    .click();
  await expect(row.locator("[data-setup-review]")).toBeVisible();
  await expect(
    row.getByRole("button", {
      name: label("desktop.setup.reject"),
      exact: true,
    }),
  ).toBeFocused();
  expect(
    (await calls(page)).filter((call) => call.startsWith("setup.answer")),
  ).toEqual([]);
});
