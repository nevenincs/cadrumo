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

// The Advanced pages use the served catalogue, forms and host outcomes.
const served = servedInstallation("en");
const words = served.catalogue.words;
const offers = served.catalogue.families.flatMap((family) => family.acts);
const offer = (predicate: (each: (typeof offers)[number]) => boolean) =>
  offers.find(predicate)!;

const dataPage = "desktop.settings.section_data_management";
const diagnosticsPage = "desktop.settings.section_diagnostics";
const dangerPage = "desktop.settings.section_danger_zone";

const selectSection = (page: Page, key: string) =>
  page
    .locator(".settings nav")
    .getByRole("button", { name: label(key), exact: true })
    .click();

async function openInstallation(
  page: Page,
  mode = "ready",
  section = dataPage,
) {
  await page.goto(
    `/scenarios.html?scenario=signed-in&latency=0&bar=off&installation=${mode}`,
  );
  await page
    .getByRole("button", { name: label("desktop.rail.settings"), exact: true })
    .click();
  await selectSection(page, section);
  return page.locator("[data-installation]");
}

const calls = (page: Page) =>
  page.evaluate(() =>
    (window.__scenarioHostCalls ?? []).filter((call) =>
      call.startsWith("installation."),
    ),
  );

test("every served act has a row in its Advanced section", async ({ page }) => {
  const panel = await openInstallation(page);
  for (const [section, key] of [
    ["data-management", dataPage],
    ["diagnostics", diagnosticsPage],
    ["development", "desktop.settings.section_development"],
    ["danger-zone", dangerPage],
  ] as const) {
    await selectSection(page, key);
    const listed = offers.filter((act) => act.settings_section === section);
    await expect(panel.locator("[data-installation-act]")).toHaveCount(
      listed.length,
    );
    for (const act of listed) {
      await expect(
        panel.getByRole("heading", { name: act.label, exact: true }),
      ).toBeVisible();
      await expect(actButton(panel, act.act)).toBeVisible();
    }
  }
  await expect(
    page.getByText(label("desktop.settings.danger_warning")),
  ).toBeVisible();
  expect(await calls(page)).toEqual(["installation.catalogue"]);
});

test("a read act runs once and shows the served outcome", async ({ page }) => {
  const dialog = await openInstallation(page);
  const read = offer((each) => each.reads_only && !each.asks_confirmation);
  await expect(dialog).not.toContainText(read.summary);
  await dialog
    .getByRole("button", {
      name: label("desktop.settings.action_help").replace("{name}", read.label),
    })
    .click();
  await expect(
    page.getByRole("dialog", { name: read.label, exact: true }),
  ).toContainText(read.summary);
  await page.keyboard.press("Escape");
  await expect(dialog.locator("[data-installation-list]")).toBeVisible();
  for (const field of read.fields)
    await expect(
      row(dialog, read.act).locator(
        `[data-installation-field="${field.name}"]`,
      ),
    ).toContainText(field.label);
  const action = actButton(dialog, read.act);
  await expect(action).toHaveText(label("desktop.settings.list_storage_areas"));
  await action.click();
  await expect(
    dialog.locator('[data-installation-outcome="settled"]'),
  ).toContainText(served.outcomes.listed.status);
  expect(await calls(page)).toContain(`installation.act:${read.act}`);
});

test("a read-only row expands and collapses its result with one chevron", async ({
  page,
}) => {
  const panel = await openInstallation(page, "ready", diagnosticsPage);
  const act = "storage_check";
  const chevron = actButton(panel, act);
  const result = row(panel, act).locator("[data-installation-outcome]");
  await expect(chevron).toHaveText("");
  await expect(chevron).toHaveAttribute("aria-expanded", "false");
  await chevron.click();
  await expect(chevron).toHaveAttribute("aria-expanded", "true");
  await expect(result).toBeVisible();
  await chevron.click();
  await expect(chevron).toHaveAttribute("aria-expanded", "false");
  await expect(result).toBeHidden();
  await chevron.click();
  await expect(result).toBeVisible();
  expect(
    (await calls(page)).filter((call) => call === `installation.act:${act}`),
  ).toHaveLength(1);
});

test("an act that asks confirmation shows its served preview and runs confirmed only once accepted", async ({
  page,
}) => {
  const dialog = await openInstallation(page, "ready", dangerPage);
  const asking = offer((each) => each.act === "storage_reclaim");
  await dialog.locator(`[data-installation-act="${asking.act}"]`).click();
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
  const recovery = row(dialog, handing.act);
  const run = actButton(dialog, handing.act);
  await expect(run).toBeDisabled();
  await expect(
    recovery.getByLabel(words.passphrase_label, { exact: true }),
  ).toHaveAttribute("required", "");
  await recovery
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
    recovery.getByLabel(words.passphrase_label, { exact: true }),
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

test("Settings offers no data operations where the host runs no installation act", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await page
    .getByRole("button", { name: label("desktop.rail.settings"), exact: true })
    .click();
  await expect(
    page.locator(".settings nav").getByRole("button", {
      name: label(dataPage),
      exact: true,
    }),
  ).toHaveCount(0);
});

const read = (act: string) => served.reads[act]!;
const actButton = (dialog: ReturnType<Page["locator"]>, act: string) =>
  dialog.locator(`[data-installation-act="${act}"]`);
const row = (dialog: ReturnType<Page["locator"]>, act: string) =>
  dialog.locator(`[data-installation-row="${act}"]`);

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
  const dialog = await openInstallation(page, "ready", diagnosticsPage);
  await actButton(dialog, "repair_report").click();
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
  const dialog = await openInstallation(page, "ready", diagnosticsPage);
  await actButton(dialog, "repair_logs").click();
  await expect(dialog.locator("[data-installation-field]")).toHaveCount(0);
  const outcome = dialog.locator('[data-installation-outcome="settled"]');
  await expect(outcome).not.toContainText("synthetic log line");
  await outcome.locator('[data-installation-door="reveal_logs"]').click();
  expect(await calls(page)).toContain("installation.reveal_logs");
});

test("verifying a summary chooses the file in the system dialog, asks for no key, and says one verdict", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  const verify = row(dialog, "report_verify_document");
  const field = verify.locator('[data-installation-field="path"]');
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
  await actButton(dialog, "report_verify_document").click();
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
  const inventory = field("storage_inventory");
  await expect(row(dialog, "storage_inventory").locator("option")).toHaveText([
    inventory.empty_choice!,
    ...inventory.choices.map((choice) => choice.label),
  ]);
  await selectSection(page, dangerPage);
  await expect(row(dialog, "storage_reclaim").locator("option")).toHaveText(
    field("storage_reclaim").choices.map((choice) => choice.label),
  );
});

test("reopening Data and profiles clears the previous result", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await actButton(dialog, "profile_list").click();
  await expect(
    dialog.locator('[data-installation-outcome="settled"]'),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await page.locator('[data-rail="settings"]').click();
  await page
    .locator(".settings nav")
    .getByRole("button", {
      name: label(dataPage),
      exact: true,
    })
    .click();
  await expect(dialog.locator("[data-installation-list]")).toBeVisible();
  await expect(dialog.locator("[data-installation-outcome]")).toHaveCount(0);
});

test("rows show their inputs and run directly, retaining each result alongside the other actions", async ({
  page,
}) => {
  const panel = await openInstallation(page);
  const inventory = row(panel, "storage_inventory");
  await expect(inventory.locator("select")).toBeVisible();
  await expect(actButton(panel, "storage_inventory")).toBeEnabled();
  await actButton(panel, "profile_list").click();
  await expect(
    row(panel, "profile_list").locator("[data-installation-outcome]"),
  ).toBeVisible();
  await actButton(panel, "storage_inventory").click();
  await expect(inventory.locator("[data-installation-outcome]")).toBeVisible();
  await expect(
    row(panel, "profile_list").locator("[data-installation-outcome]"),
  ).toBeVisible();
});

test("Close Settings from an Advanced page returns focus to its caller", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await page
    .locator(".settings")
    .getByRole("button", { name: label("desktop.settings.close"), exact: true })
    .click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator(".settings")).toHaveCount(0);
  await expect(page.locator('[data-rail="settings"]')).toBeFocused();
});

test("restoring a backup takes a sealed archive or a backup folder, each from its own chooser", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  const restore = row(dialog, "archive_import");
  const field = restore.locator('[data-installation-field="path"]');
  await expect(field.locator("input")).toHaveCount(0);
  await expect(field.locator("[data-installation-choose-file]")).toBeVisible();
  await field.locator("[data-installation-choose-folder]").click();
  await expect(field.locator("[data-installation-file-name]")).toHaveText(
    FIXTURE_PICKED_FOLDER_NAME,
  );
  await expect(field).not.toContainText(FIXTURE_PICKED_FOLDER_PATH);
  expect(await calls(page)).toContain("installation.pick_folder");
  await expect(
    row(dialog, "archive_inspect").locator("[data-installation-choose-folder]"),
  ).toHaveCount(0);
});
