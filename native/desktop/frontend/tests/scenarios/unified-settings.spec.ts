import { expect, test, type Page } from "@playwright/test";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import { FIXTURE_CATALOG } from "../../src/dev/fixtures/agentCatalog";
import {
  openSettings,
  selectSettingsSection,
  settingsSearch,
  settingsSurface,
} from "../support/settings";

test("the actual task-model popup receives Escape before the Settings query", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await page
    .locator(".pane-agent")
    .getByRole("button", { name: label("desktop.agent.settings"), exact: true })
    .click();
  const tasks = settingsSurface(page)
    .locator("details")
    .filter({ hasText: label("desktop.providers.task_models_title") });
  if ((await tasks.getAttribute("open")) === null)
    await tasks.locator("summary").click();
  const kind = FIXTURE_CATALOG.task_kinds[0];
  if (!kind) throw new Error("The served fixture has no task kind");
  const task = label(`desktop.providers.task_kind_${kind.id}`);
  const change = tasks.getByRole("button", {
    name: label("desktop.providers.task_model_change_label", { task }),
    exact: true,
  });
  await settingsSearch(page).fill("font");
  await change.click();
  const popup = page.getByRole("dialog", {
    name: label("desktop.providers.task_model_model", { task }),
    exact: true,
  });
  await expect(popup).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(popup).toHaveCount(0);
  await expect(settingsSearch(page)).toHaveValue("font");
  await expect(change).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(settingsSearch(page)).toHaveValue("");
  await expect(settingsSearch(page)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(settingsSurface(page)).toHaveCount(0);
});

test("query Escape keeps its ordering through section changes and repeated close/reopen", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  for (let visit = 0; visit < 3; visit++) {
    await openSettings(page);
    await selectSettingsSection(
      page,
      "workspace",
      "desktop.settings.section_workspace",
    );
    await selectSettingsSection(
      page,
      "language",
      "desktop.settings.section_language",
    );
    await settingsSearch(page).fill("font");
    await page.keyboard.press("Escape");
    await expect(settingsSearch(page)).toHaveValue("");
    await expect(settingsSearch(page)).toBeFocused();
    await expect(
      settingsSurface(page).locator('[data-settings-section="language"]'),
    ).toBeVisible();
    if (visit === 2) {
      await settingsSearch(page).fill("font");
      await settingsSurface(page)
        .getByRole("button", {
          name: label("desktop.settings.close"),
          exact: true,
        })
        .click();
    } else await page.keyboard.press("Escape");
    await expect(settingsSurface(page)).toHaveCount(0);
    await expect(page.locator('[data-rail="settings"]')).toBeFocused();
  }
});

test("Escape closes the actual child confirmation before clearing the query and closing Settings", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await openSettings(page);
  await selectSettingsSection(
    page,
    "workspace",
    "desktop.settings.section_workspace",
  );
  await settingsSearch(page).fill("font");
  await settingsSurface(page)
    .getByRole("button", { name: label("desktop.settings.reset_layout") })
    .click();
  const confirmation = page.getByRole("dialog", {
    name: label("desktop.dock.reset_layout"),
    exact: true,
  });
  await expect(confirmation).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(confirmation).toHaveCount(0);
  await expect(settingsSearch(page)).toHaveValue("font");
  await expect(settingsSurface(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(settingsSearch(page)).toHaveValue("");
  await expect(settingsSurface(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(settingsSurface(page)).toHaveCount(0);
});

const open = (page: Page, extra = "") =>
  page.goto(`/scenarios.html?scenario=signed-in&latency=0&bar=off${extra}`);

test("narrow native section selector keeps focus through consecutive real arrow choices", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await open(page);
  await openSettings(page);
  const section = settingsSurface(page).getByRole("combobox", {
    name: label("desktop.settings.section"),
  });
  await section.focus();
  await section.press("ArrowDown");
  await expect(section).toHaveValue("language");
  await expect(section).toBeFocused();
  await expect(
    settingsSurface(page).getByRole("heading", {
      name: label("desktop.settings.section_language"),
      exact: true,
    }),
  ).toBeVisible();
  await section.press("ArrowDown");
  await expect(section).toHaveValue("workspace");
  await expect(section).toBeFocused();
  await expect(
    settingsSurface(page).getByRole("heading", {
      name: label("desktop.settings.section_workspace"),
      exact: true,
    }),
  ).toBeVisible();
});

test("rail, Show Settings and comma shortcut use one Appearance destination and restore the invoker", async ({
  page,
}) => {
  await open(page);
  const gear = page.locator('[data-rail="settings"]');
  await gear.focus();
  await page.keyboard.press("Enter");
  await expect(settingsSearch(page)).toBeFocused();
  await page.keyboard.press("Control+Comma");
  await expect(settingsSurface(page)).toHaveCount(1);
  await selectSettingsSection(
    page,
    "workspace",
    "desktop.settings.section_workspace",
  );
  await page.keyboard.press("Escape");
  await expect(gear).toBeFocused();
  await page.keyboard.press("Control+Comma");
  await expect(
    settingsSurface(page).locator('[data-settings-section="appearance"]'),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(gear).toBeFocused();
  await page.keyboard.press("Control+k");
  await page
    .locator(".palette")
    .getByRole("combobox", {
      name: label("desktop.palette.label"),
      exact: true,
    })
    .fill(label("desktop.settings.show"));
  await page
    .locator(".palette")
    .getByRole("option", { name: new RegExp(label("desktop.settings.show")) })
    .click();
  await expect(settingsSearch(page)).toBeFocused();
  await expect(page.locator(".palette")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(gear).toBeFocused();
});

test("Spanish accent and all-token search reveals the exact terminal row without changing values", async ({
  page,
}) => {
  await open(page, "&lang=es");
  await openSettings(page);
  const search = settingsSearch(page, "es");
  await search.fill("tamano terminal");
  await expect(
    settingsSurface(page).locator('[data-settings-section="appearance"]'),
  ).toBeVisible();
  await expect(
    settingsSurface(page).getByRole("listbox").getByRole("option"),
  ).toHaveCount(5);
  await expect(
    settingsSurface(page).getByRole("listbox").getByRole("option").first(),
  ).toContainText(label("desktop.settings.terminal_text", {}, "es"));
  await search.press("Enter");
  await expect(
    settingsSurface(page).locator('[data-settings-section="appearance"]'),
  ).toBeVisible();
  await expect(
    settingsSurface(page).locator(
      '[data-settings-item="terminal-text-size:medium"]',
    ),
  ).toBeFocused();
  await expect(
    settingsSurface(page).locator(
      '[data-settings-item="terminal-text-size:medium"]',
    ),
  ).toHaveAttribute("aria-checked", "true");
  await expect(search).toHaveValue("");
});

test("query clearing, no results and IME composition retain the pane and keyboard", async ({
  page,
}) => {
  await open(page);
  await openSettings(page);
  await selectSettingsSection(
    page,
    "workspace",
    "desktop.settings.section_workspace",
  );
  const search = settingsSearch(page);
  await search.fill("no-setting-918273");
  await expect(
    settingsSurface(page).getByText(label("desktop.settings.no_results"), {
      exact: true,
    }),
  ).toBeVisible();
  await settingsSurface(page)
    .getByRole("button", { name: label("desktop.settings.clear_search") })
    .click();
  await expect(search).toBeFocused();
  await expect(
    settingsSurface(page).locator('[data-settings-section="workspace"]'),
  ).toBeVisible();
  await search.dispatchEvent("compositionstart");
  await search.fill("font");
  await expect(settingsSurface(page).getByRole("listbox")).toHaveCount(0);
  await search.dispatchEvent("compositionend", { data: "font" });
  await expect(
    settingsSurface(page).getByRole("listbox").getByRole("option").first(),
  ).toBeVisible();
  await search.press("ArrowDown");
  await expect(search).toHaveAttribute("aria-activedescendant", /result-1$/);
  await search.press("ArrowUp");
  await expect(search).toHaveAttribute("aria-activedescendant", /result-0$/);
  await search.press("Escape");
  await expect(search).toHaveValue("");
  await expect(settingsSurface(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(settingsSurface(page)).toHaveCount(0);
});

test("typing in common Settings never starts hidden Agent reads or performs an action", async ({
  page,
}) => {
  await seedLayout(page, {
    layout: { agentShown: false, docsShown: true, page: "docs" },
  });
  await open(page);
  await openSettings(page);
  const calls = () =>
    page.evaluate(() =>
      (window.__scenarioHostCalls ?? []).filter((call) =>
        /providerStatus|agentAccessList|agentProviderCatalog|agentStart|installation\./.test(
          call,
        ),
      ),
    );
  const baseline = await calls();
  await settingsSearch(page).fill("provider");
  await settingsSearch(page).fill("remove");
  await settingsSearch(page).fill("installation");
  expect(await calls()).toEqual(baseline);
});

test("locale observations reindex search without replacing the selected common section", async ({
  page,
}) => {
  await open(page);
  await openSettings(page);
  await selectSettingsSection(
    page,
    "appearance",
    "desktop.settings.section_appearance",
  );
  await settingsSearch(page).fill("tamano terminal");
  await page.evaluate(() =>
    window.__scenarioLanguage?.publish({
      language: "es",
      persisted: true,
      profile: "Demo profile",
      revision: 50,
    }),
  );
  await expect(page.locator("html")).toHaveAttribute("lang", "es");
  await expect(
    settingsSurface(page).locator('[data-settings-section="appearance"]'),
  ).toBeVisible();
  await expect(
    settingsSurface(page).getByRole("listbox").getByRole("option"),
  ).toHaveCount(5);
  await expect(settingsSurface(page)).not.toContainText(
    /desktop\.(settings|providers)\./,
  );
  const labels = await settingsSurface(page)
    .locator("[aria-label]")
    .evaluateAll((nodes) =>
      nodes.map((node) => node.getAttribute("aria-label")),
    );
  expect(labels.join(" ")).not.toMatch(/desktop\./);
});

test("shared language pending and rejected saves keep the host-reported value and section", async ({
  page,
}) => {
  await open(page);
  await openSettings(page);
  await selectSettingsSection(
    page,
    "language",
    "desktop.settings.section_language",
  );
  const choice = settingsSurface(page).getByRole("combobox", {
    name: label("desktop.settings.language"),
  });
  await page.evaluate(() => window.__scenarioLanguage?.deferNextSet());
  await choice.selectOption("es");
  await expect(choice).toBeDisabled();
  await page.evaluate(() =>
    window.__scenarioLanguage?.completeSet({
      language: "en",
      persisted: true,
      profile: "Demo profile",
      revision: 30,
    }),
  );
  await expect(choice).toBeEnabled();
  await expect(choice).toHaveValue("en");
  await page.evaluate(() => window.__scenarioLanguage?.refuseNextSet());
  await choice.selectOption("hu");
  await expect(settingsSurface(page).getByRole("alert")).toHaveText(
    label("desktop.settings.language_failed"),
  );
  await expect(choice).toHaveValue("en");
});
