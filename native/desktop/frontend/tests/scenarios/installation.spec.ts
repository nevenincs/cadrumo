import { expect, test, type Page } from "@playwright/test";
import {
  FIXTURE_PICKED_FOLDER_NAME,
  FIXTURE_PICKED_FOLDER_PATH,
  FIXTURE_PICKED_NAME,
  FIXTURE_PICKED_PATH,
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
    page.locator(".settings").getByRole("heading", {
      name: label("navigation.view.installation.label"),
      exact: true,
    }),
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
  await expect(
    page.locator(".settings nav").getByRole("button", {
      name: label("navigation.view.installation.label"),
      exact: true,
    }),
  ).toHaveCount(0);
});

const read = (act: string) => served.reads[act]!;
const actButton = (dialog: ReturnType<Page["locator"]>, act: string) =>
  dialog.locator(`[data-installation-act="${act}"]`);
const back = (dialog: ReturnType<Page["locator"]>) =>
  dialog.locator("[data-installation-back]");

// Words no screen shows: raw members, vocabulary tokens and identifiers.
const RAW = [
  "storage_root",
  "footprint_bytes",
  "entry_count",
  "disposition",
  "package_name",
  "log_file",
  "cli_path",
  "action_id",
  "audience",
  "valid_unpinned",
  "text_layer_mismatch",
  "aaaaaaaa-aaaa",
];

async function expectPlain(dialog: ReturnType<Page["locator"]>) {
  const text = await dialog.innerText();
  for (const raw of RAW) expect(text).not.toContain(raw);
}

test("the storage inventory renders its served table with worded areas and human sizes", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await actButton(dialog, "storage_inventory").click();
  await dialog.getByRole("button", { name: words.run, exact: true }).click();
  const outcome = dialog.locator('[data-installation-outcome="settled"]');
  const table = read("storage_inventory").sections[0]!.table!;
  for (const column of table.columns)
    await expect(outcome.locator("th", { hasText: column })).toBeVisible();
  for (const row of table.rows)
    for (const cell of row) await expect(outcome).toContainText(cell);
  await expectPlain(dialog);
});

test("the diagnosis shows its verdict and rows, and its way out opens the act it names", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await actButton(dialog, "repair_report").click();
  await dialog.getByRole("button", { name: words.run, exact: true }).click();
  const report = read("repair_report");
  const outcome = dialog.locator('[data-installation-outcome="settled"]');
  await expect(outcome.getByRole("status")).toHaveText(report.status);
  for (const row of report.sections.flatMap((section) => section.rows))
    await expect(outcome).toContainText(row.label);
  await expectPlain(dialog);
  await outcome.locator('[data-installation-door="profile_list"]').click();
  await expect(
    dialog.locator('[data-installation-chosen="profile_list"]'),
  ).toBeVisible();
  expect(await calls(page)).toContain("installation.act:profile_list");
});

test("the log task says where the log is kept and opens its folder, showing no lines", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await actButton(dialog, "repair_logs").click();
  await expect(dialog.locator("[data-installation-field]")).toHaveCount(0);
  await dialog.getByRole("button", { name: words.run, exact: true }).click();
  const outcome = dialog.locator('[data-installation-outcome="settled"]');
  await expect(outcome).not.toContainText("synthetic log line");
  await outcome.locator('[data-installation-door="reveal_logs"]').click();
  expect(await calls(page)).toContain("installation.reveal_logs");
});

test("verifying a summary chooses the file in the system dialog, asks for no key, and says one verdict", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await actButton(dialog, "report_verify_document").click();
  const field = dialog.locator('[data-installation-field="path"]');
  await expect(field.locator("input")).toHaveCount(0);
  await expect(
    dialog.locator('[data-installation-field="trusted_key"]'),
  ).toHaveCount(0);
  await field.getByRole("button").click();
  await expect(field.locator("[data-installation-file-name]")).toHaveText(
    FIXTURE_PICKED_NAME,
  );
  await expect(field).not.toContainText(FIXTURE_PICKED_PATH);
  expect(await calls(page)).toContain("installation.pick_file:pdf");
  await dialog.getByRole("button", { name: words.run, exact: true }).click();
  const outcome = dialog.locator('[data-installation-outcome="settled"]');
  await expect(outcome.getByRole("status")).toHaveText(
    read("report_verify_document").status,
  );
  await expect(outcome.locator("[data-installation-section]")).toHaveCount(0);
  await expectPlain(dialog);
});

test("an area choice offers worded areas, and an empty option only where it means every area", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  const field = (act: string) =>
    offer((each) => each.act === act).fields.find(
      (each) => each.name === "area",
    )!;
  await actButton(dialog, "storage_inventory").click();
  const inventory = field("storage_inventory");
  await expect(dialog.locator("option")).toHaveText([
    inventory.empty_choice!,
    ...inventory.choices.map((choice) => choice.label),
  ]);
  await back(dialog).click();
  await actButton(dialog, "storage_reclaim").click();
  await expect(dialog.locator("option")).toHaveText(
    field("storage_reclaim").choices.map((choice) => choice.label),
  );
});

test("reopening Instalación shows the task list, not the last task's result", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await actButton(dialog, "profile_list").click();
  await dialog.getByRole("button", { name: words.run, exact: true }).click();
  await expect(
    dialog.locator('[data-installation-outcome="settled"]'),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await page.locator('[data-rail="settings"]').click();
  await page
    .locator(".settings nav")
    .getByRole("button", {
      name: label("navigation.view.installation.label"),
      exact: true,
    })
    .click();
  await expect(dialog.locator("[data-installation-list]")).toBeVisible();
  await expect(dialog.locator("[data-installation-outcome]")).toHaveCount(0);
});

test("after a task, Volver returns to the list and another task opens on its first click", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await actButton(dialog, "profile_list").click();
  await dialog.getByRole("button", { name: words.run, exact: true }).click();
  await back(dialog).click();
  await expect(dialog.locator("[data-installation-list]")).toBeVisible();
  const next = actButton(dialog, "storage_check");
  await expect(next).not.toHaveAttribute("aria-pressed");
  await next.click();
  await expect(
    dialog.locator('[data-installation-chosen="storage_check"]'),
  ).toBeVisible();
});

test("Volver from the task list closes Settings to its caller", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await back(dialog).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator(".settings")).toHaveCount(0);
  await expect(page.locator('[data-rail="settings"]')).toBeFocused();
});

test("restoring a backup takes a sealed archive or a backup folder, each from its own chooser", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await actButton(dialog, "archive_import_prepare").click();
  const field = dialog.locator('[data-installation-field="path"]');
  await expect(field.locator("input")).toHaveCount(0);
  await expect(field.locator("[data-installation-choose-file]")).toBeVisible();
  await field.locator("[data-installation-choose-folder]").click();
  await expect(field.locator("[data-installation-file-name]")).toHaveText(
    FIXTURE_PICKED_FOLDER_NAME,
  );
  await expect(field).not.toContainText(FIXTURE_PICKED_FOLDER_PATH);
  expect(await calls(page)).toContain("installation.pick_folder");
  await back(dialog).click();
  await actButton(dialog, "archive_inspect").click();
  await expect(dialog.locator("[data-installation-choose-folder]")).toHaveCount(
    0,
  );
});
