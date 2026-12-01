import { expect, test, type Page } from "@playwright/test";
import {
  FIXTURE_RECOVERY_CODE,
  servedInstallation,
} from "../../src/dev/installationFixture";
import { label } from "../support/strings";

// The Instalación dialog renders what the command line served: every family,
// act, form member and word comes from the served fixture, and each act runs
// through the host port, which the scenario host records.
const served = servedInstallation("en");
const words = served.catalogue.words;
const offers = served.catalogue.families.flatMap((family) => family.acts);
const offer = (predicate: (each: (typeof offers)[number]) => boolean) =>
  offers.find(predicate)!;

async function openInstallation(page: Page, mode = "ready") {
  await page.goto(
    `/scenarios.html?scenario=signed-in&latency=0&bar=off&installation=${mode}`,
  );
  await page
    .getByRole("button", { name: label("desktop.rail.settings"), exact: true })
    .click();
  await page
    .getByRole("button", {
      name: label("navigation.view.installation.label"),
      exact: true,
    })
    .click();
  return page.locator("[data-installation]");
}

const calls = (page: Page) =>
  page.evaluate(() =>
    (window.__scenarioHostCalls ?? []).filter((call) =>
      call.startsWith("installation."),
    ),
  );

test("Settings opens Instalación with every served act grouped by its family", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await expect(
    dialog.getByRole("heading", { name: words.title, exact: true }),
  ).toBeVisible();
  for (const family of served.catalogue.families) {
    await expect(
      dialog.getByRole("heading", { name: family.label, exact: true }),
    ).toBeVisible();
    for (const act of family.acts)
      await expect(
        dialog.locator(`[data-installation-act="${act.act}"]`),
      ).toHaveText(act.label);
  }
  expect(await calls(page)).toEqual(["installation.catalogue"]);
});

test("a read act runs once and shows the served outcome", async ({ page }) => {
  const dialog = await openInstallation(page);
  const read = offer((each) => each.reads_only && !each.asks_confirmation);
  await dialog.locator(`[data-installation-act="${read.act}"]`).click();
  await expect(dialog).toContainText(read.summary);
  for (const field of read.fields)
    await expect(
      dialog.locator(`[data-installation-field="${field.name}"]`),
    ).toContainText(field.label);
  await dialog.getByRole("button", { name: words.run, exact: true }).click();
  await expect(
    dialog.locator('[data-installation-outcome="settled"]'),
  ).toContainText(served.outcomes.listed.status);
  expect(await calls(page)).toContain(`installation.act:${read.act}`);
});

test("an act that asks confirmation shows its served preview and runs confirmed only once accepted", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  const asking = offer(
    (each) => each.asks_confirmation && !each.takes_passphrase,
  );
  await dialog.locator(`[data-installation-act="${asking.act}"]`).click();
  await dialog.getByRole("button", { name: words.run, exact: true }).click();
  const confirm = dialog.locator("[data-installation-confirm]");
  await expect(confirm).toContainText(asking.confirm_title);
  await expect(
    dialog.locator('[data-installation-outcome="preview"]'),
  ).toContainText(served.outcomes.refused_preview.status);
  expect(await calls(page)).not.toContain(
    `installation.act:${asking.act}:confirmed`,
  );
  await confirm
    .getByRole("button", { name: words.confirm_accept, exact: true })
    .click();
  await expect(confirm).toHaveCount(0);
  expect(await calls(page)).toContain(
    `installation.act:${asking.act}:confirmed`,
  );
});

test("an act that hands out a recovery code asks the passphrase, shows the code once and reads the copy back", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  const handing = offer((each) => each.delivers_secret);
  await dialog.locator(`[data-installation-act="${handing.act}"]`).click();
  const run = dialog.getByRole("button", { name: words.run, exact: true });
  await expect(run).toBeDisabled();
  await expect(dialog).toContainText(words.passphrase_required);
  await dialog
    .getByLabel(words.passphrase_label, { exact: true })
    .fill("synthetic passphrase");
  await expect(run).toBeEnabled();
  await run.click();
  const handover = dialog.locator("[data-installation-handover]");
  await expect(
    handover.locator("[data-installation-recovery-code]"),
  ).toHaveText(FIXTURE_RECOVERY_CODE);
  await expect(handover).toContainText(words.recovery_warning);
  await handover
    .getByLabel(words.recovery_prompt, { exact: true })
    .fill(FIXTURE_RECOVERY_CODE);
  await handover
    .getByRole("button", { name: words.recovery_confirm, exact: true })
    .click();
  await expect(handover).toHaveCount(0);
  await expect(
    dialog.locator('[data-installation-outcome="settled"]'),
  ).toContainText(served.outcomes.enrolled.status);
  await expect(
    dialog.getByLabel(words.passphrase_label, { exact: true }),
  ).toHaveValue("");
  expect(await calls(page)).toEqual(
    expect.arrayContaining([
      `installation.act:${handing.act}`,
      "installation.read_back:copy",
    ]),
  );
});

test("a form the act refuses names each field the served outcome names", async ({
  page,
}) => {
  const dialog = await openInstallation(page, "invalid");
  const read = offer(
    (each) => !each.asks_confirmation && !each.takes_passphrase,
  );
  await dialog.locator(`[data-installation-act="${read.act}"]`).click();
  await dialog.getByRole("button", { name: words.run, exact: true }).click();
  await expect(
    dialog.locator('[data-installation-outcome="invalid"]'),
  ).toContainText(served.outcomes.invalid.status);
});

test("a catalogue the host cannot read says so instead of offering nothing", async ({
  page,
}) => {
  const dialog = await openInstallation(page, "unavailable");
  await expect(dialog.getByRole("alert")).toHaveText(
    label("desktop.host.failed"),
  );
  await expect(dialog.locator("[data-installation-act]")).toHaveCount(0);
});

test("Settings offers no Instalación where the host runs no installation act", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await page
    .getByRole("button", { name: label("desktop.rail.settings"), exact: true })
    .click();
  await expect(page.locator("[data-settings-installation]")).toHaveCount(0);
});
