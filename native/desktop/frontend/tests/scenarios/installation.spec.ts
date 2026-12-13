import { expect, test, type Page } from "@playwright/test";
import {
  FIXTURE_PICKED_FOLDER_NAME,
  FIXTURE_PICKED_FOLDER_PATH,
  FIXTURE_PICKED_NAME,
  FIXTURE_PICKED_PATH,
  FIXTURE_EXPORTED_ARCHIVE,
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

async function findCommand(page: Page, name: string) {
  await page.keyboard.press("Control+KeyK");
  await page
    .getByRole("combobox", {
      name: label("desktop.palette.label"),
      exact: true,
    })
    .fill(name);
  return page.getByRole("option", { name, exact: true });
}

async function openDeveloper(page: Page) {
  await page.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&installation=ready",
  );
  const name = label("desktop.settings.developer_tools");
  await (await findCommand(page, name)).click();
  return page
    .getByRole("dialog", { name, exact: true })
    .locator("[data-installation]");
}

const calls = (page: Page) =>
  page.evaluate(() =>
    (window.__scenarioHostCalls ?? []).filter((call) =>
      call.startsWith("installation."),
    ),
  );

test("Advanced exposes direct data actions and keeps destructive actions in Danger zone", async ({
  page,
}) => {
  const panel = await openInstallation(page);
  for (const [key, listed] of [
    [
      dataPage,
      [
        "archive_import",
        "archive_inspect",
        "report_verify_document",
        "recovery_enroll",
      ],
    ],
    [
      dangerPage,
      [
        "recovery_disable",
        "reset_start",
        "reset_status",
        "reset_resume",
        "storage_reclaim",
      ],
    ],
  ] as const) {
    await selectSection(page, key);
    await expect(panel.locator("[data-installation-act]")).toHaveCount(
      listed.length,
    );
    for (const act of listed) await expect(actButton(panel, act)).toBeVisible();
  }
  await expect(
    page.getByText(label("desktop.settings.danger_warning")),
  ).toBeVisible();
  // The window reads the catalogue as it starts and Settings reads it again;
  // the host serves both from one read.
  expect(new Set(await calls(page))).toEqual(
    new Set(["installation.catalogue"]),
  );
});

test("archive verification explains what it checks and reports the format verdict", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  const read = row(dialog, "archive_inspect");
  const name = label("desktop.settings.verify_data_archive");
  const help = label("desktop.settings.verify_data_archive_help");
  await expect(read).not.toContainText(help);
  await dialog
    .getByRole("button", {
      name: label("desktop.settings.action_help").replace("{name}", name),
    })
    .click();
  await expect(page.getByRole("dialog", { name, exact: true })).toContainText(
    help,
  );
  await page.keyboard.press("Escape");
  await expect(dialog.locator("[data-installation-list]")).toBeVisible();
  const action = actButton(dialog, "archive_inspect");
  await expect(action).toHaveText(label("desktop.settings.verify_archive"));
  await read.locator("[data-installation-choose-file]").click();
  await action.click();
  await expect(
    dialog.locator('[data-installation-outcome="settled"]'),
  ).toContainText(label("desktop.settings.archive_format_verified"));
  await expect(read.locator("[data-installation-section]")).toHaveCount(0);
  expect(await calls(page)).toContain("installation.act:archive_inspect");
});

test("Settings and the palette run the same export, and import focuses its file chooser", async ({
  page,
}) => {
  const panel = await openInstallation(page);
  const exportLabel = label("desktop.settings.export_data");
  await panel.getByRole("button", { name: exportLabel, exact: true }).click();
  await expect(
    page.getByText(FIXTURE_EXPORTED_ARCHIVE, { exact: false }),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await (await findCommand(page, exportLabel)).click();
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          window.__scenarioHostCalls?.filter(
            (call) => call === "profile.archive.export",
          ).length,
      ),
    )
    .toBe(2);
  await (
    await findCommand(page, label("desktop.settings.import_data"))
  ).click();
  const restore = row(panel, "archive_import");
  await expect(restore).toBeVisible();
  await expect
    .poll(() =>
      restore.evaluate((node) =>
        node.contains(node.ownerDocument.activeElement),
      ),
    )
    .toBe(true);
  expect(
    (await calls(page)).filter((call) => call.startsWith("installation.act:")),
  ).toEqual([]);
});

test("the release palette has no developer tools or duplicate profile creation", async ({
  page,
}) => {
  await page.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&installation=ready&build=release",
  );
  await expect(
    await findCommand(page, label("desktop.settings.developer_tools")),
  ).toHaveCount(0);
  await page
    .getByRole("combobox", {
      name: label("desktop.palette.label"),
      exact: true,
    })
    .fill(offer(({ act }) => act === "profile_create").label);
  await expect(
    page.locator('[data-value="action:installation:profile_create"]'),
  ).toHaveCount(0);
});

test("a read-only row expands and collapses its result with one chevron", async ({
  page,
}) => {
  const panel = await openInstallation(page, "ready", dangerPage);
  const act = "reset_status";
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

test("removing a recovery code requires confirmation after the password", async ({
  page,
}) => {
  const panel = await openInstallation(page, "ready", dangerPage);
  const removal = offer(({ act }) => act === "recovery_disable");
  await row(panel, removal.act)
    .getByLabel(words.passphrase_label, { exact: true })
    .fill("synthetic passphrase");
  await actButton(panel, removal.act).click();
  const confirmation = page.getByRole("dialog", {
    name: removal.label,
    exact: true,
  });
  await expect(confirmation).toContainText(removal.summary);
  expect(await calls(page)).not.toContain(`installation.act:${removal.act}`);
  await confirmation
    .getByRole("button", { name: removal.label, exact: true })
    .click();
  await expect(
    row(panel, removal.act).locator("[data-installation-outcome]"),
  ).toBeVisible();
  expect(await calls(page)).toContain(`installation.act:${removal.act}`);
});

test("a form the act refuses names each field the served outcome names", async ({
  page,
}) => {
  const dialog = await openInstallation(page, "invalid");
  const read = offer((each) => each.act === "report_verify_document");
  await row(dialog, read.act)
    .locator("[data-installation-choose-file]")
    .click();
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
  const dialog = await openDeveloper(page);
  await actButton(dialog, "storage_inventory").click();
  const outcome = dialog.locator('[data-installation-outcome="settled"]');
  const table = read("storage_inventory").sections[0]!.table!;
  for (const column of table.columns)
    await expect(outcome.locator("th", { hasText: column })).toBeVisible();
  for (const row of table.rows)
    for (const cell of row) await expect(outcome).toContainText(cell);
  await expectPlain(dialog);
});

test("the developer diagnosis shows its verdict and rows without a duplicate profile list", async ({
  page,
}) => {
  const dialog = await openDeveloper(page);
  await expect(page.locator(".settings")).toHaveCount(0);
  await actButton(dialog, "repair_report").click();
  const report = read("repair_report");
  const outcome = dialog.locator('[data-installation-outcome="settled"]');
  await expect(outcome.getByRole("status")).toHaveText(report.status);
  for (const row of report.sections.flatMap((section) => section.rows))
    await expect(outcome).toContainText(row.label);
  await expectPlain(dialog);
  await expect(
    outcome.locator('[data-installation-door="profile_list"]'),
  ).toHaveCount(0);
});

test("the log task says where the log is kept and opens its folder, showing no lines", async ({
  page,
}) => {
  const dialog = await openDeveloper(page);
  await actButton(dialog, "repair_logs").click();
  await expect(
    row(dialog, "repair_logs").locator("[data-installation-field]"),
  ).toHaveCount(0);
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
  let dialog = await openDeveloper(page);
  const field = (act: string) =>
    offer((each) => each.act === act).fields.find(
      (each) => each.name === "area",
    )!;
  const inventory = field("storage_inventory");
  await expect(row(dialog, "storage_inventory").locator("option")).toHaveText([
    inventory.empty_choice!,
    ...inventory.choices.map((choice) => choice.label),
  ]);
  dialog = await openInstallation(page, "ready", dangerPage);
  await expect(row(dialog, "storage_reclaim").locator("option")).toHaveText(
    field("storage_reclaim").choices.map((choice) => choice.label),
  );
});

test("reopening Data and profiles clears the previous result", async ({
  page,
}) => {
  const dialog = await openInstallation(page);
  await row(dialog, "archive_inspect")
    .locator("[data-installation-choose-file]")
    .click();
  await actButton(dialog, "archive_inspect").click();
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
  const acts = ["archive_inspect", "report_verify_document"];
  for (const act of acts) {
    const chooser = row(panel, act).locator("[data-installation-choose-file]");
    await expect(chooser).toBeVisible();
    await chooser.click();
    await actButton(panel, act).click();
    await expect(
      row(panel, act).locator("[data-installation-outcome]"),
    ).toBeVisible();
  }
  for (const act of acts)
    await expect(
      row(panel, act).locator("[data-installation-outcome]"),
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
