import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings";
import { selectSettingsSection } from "../support/settings";
import { FIXTURE_CATALOG } from "../../src/dev/fixtures/agentCatalog";
import {
  FIXTURE_RECOVERY_CODE,
  servedInstallation,
} from "../../src/dev/installationFixture";

// Real App on its synthetic Host with the delivered window primitive. These
// browser popups prove presentation and consumer lifetime, never OS ownership.
const URL =
  "/scenarios.html?scenario=signed-in&latency=0&bar=off&windows=native";
const surface = (view: Page) => view.locator(".settings");
const search = (view: Page) => surface(view).locator('input[role="combobox"]');
const gear = (page: Page) => page.locator('[data-rail="settings"]');
const calls = (page: Page) =>
  page.evaluate(() => window.__scenarioHostCalls ?? []);
const nav = (view: Page, key: string) =>
  surface(view)
    .locator("nav")
    .getByRole("button", { name: label(key), exact: true });

async function opened(page: Page, action: () => Promise<unknown>) {
  const [view] = await Promise.all([page.waitForEvent("popup"), action()]);
  await expect(view.locator("body")).toHaveAttribute(
    "data-task-window",
    "settings",
  );
  await expect(surface(view)).toBeVisible();
  await view.setViewportSize({ width: 1100, height: 900 });
  return view;
}

async function closed(page: Page, view: Page, action: () => Promise<unknown>) {
  await Promise.all([view.waitForEvent("close"), action()]);
  await expect.poll(() => page.evaluate(() => document.body.inert)).toBe(false);
}

let errors: string[];
test.beforeEach(({ page }) => {
  errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("popup", (view) =>
    view.on("pageerror", (error) => errors.push(error.message)),
  );
});
test.afterEach(() => expect(errors).toEqual([]));

test("gear, Show Settings and direct Agent entry open one named destination and restore their actual invoker", async ({
  page,
}) => {
  await page.goto(URL);
  let view = await opened(page, () => gear(page).click());
  await expect(search(view)).toBeFocused();
  await expect(page.locator(".settings")).toHaveCount(0);
  expect(await page.evaluate(() => document.body.inert)).toBe(true);
  // Reactivation uses the existing owner API while browser owner input is held.
  await gear(page).evaluate((node) => (node as HTMLButtonElement).click());
  await expect.poll(() => page.context().pages().length).toBe(2);
  await expect(
    view.locator('[data-settings-section="appearance"]'),
  ).toBeVisible();
  await closed(page, view, () => view.keyboard.press("Escape"));
  await expect(gear(page)).toBeFocused();

  await page.keyboard.press("Control+k");
  await page
    .locator(".palette")
    .locator('input[role="combobox"]')
    .fill(label("desktop.settings.show"));
  view = await opened(page, () =>
    page
      .locator(".palette")
      .getByRole("option", {
        name: new RegExp(label("desktop.settings.show")),
      })
      .click(),
  );
  await expect(search(view)).toBeFocused();
  await expect(page.locator(".palette")).toHaveCount(0);
  await closed(page, view, () =>
    surface(view)
      .getByRole("button", {
        name: label("desktop.settings.close"),
        exact: true,
      })
      .click(),
  );
  await expect(gear(page)).toBeFocused();

  const agent = page.locator(".pane-agent").getByRole("button", {
    name: label("desktop.agent.settings"),
    exact: true,
  });
  view = await opened(page, () => agent.click());
  await expect(
    view.locator('[data-settings-section="agent"] .provider-settings'),
  ).toBeVisible();
  await expect(page.locator(".provider-settings")).toHaveCount(0);
  await closed(page, view, () => view.close());
  await expect(agent).toBeFocused();
});

test("typography, scheme and real styles reach the open Settings document and the next named window", async ({
  page,
}) => {
  await page.goto(URL);
  const view = await opened(page, () => gear(page).click());
  const font = surface(view).locator('[data-settings-item="app-font"]');
  const scale = surface(view).locator('[data-settings-item="app-text-size"]');
  await font.click();
  await view
    .getByRole("menuitemradio", { name: label("desktop.settings.font_mono") })
    .click();
  await expect(font).toBeFocused();
  await scale.click();
  await view.getByRole("menuitemradio", { name: "125%", exact: true }).click();
  await expect(scale).toBeFocused();
  await surface(view).locator('[data-settings-item="theme:dark"]').click();
  const style = (target: Page) =>
    target.evaluate(() => ({
      font: document.documentElement.dataset.uiFont,
      scale: document.documentElement.dataset.uiScale,
      scheme: document.documentElement.dataset.scheme,
      root: getComputedStyle(document.documentElement).fontSize,
      body: getComputedStyle(document.body).fontFamily,
      color: getComputedStyle(document.body).color,
    }));
  await expect.poll(() => style(view)).toEqual(await style(page));
  expect(await style(view)).toMatchObject({
    font: "mono",
    scale: "125",
    scheme: "dark",
  });
  const dialogStyle = await surface(view).evaluate((node) => ({
    background: getComputedStyle(node).backgroundColor,
    width: node.getBoundingClientRect().width,
    viewport: node.ownerDocument.defaultView!.innerWidth,
    sheets: node.ownerDocument.styleSheets.length,
  }));
  expect(dialogStyle.background).not.toBe("rgba(0, 0, 0, 0)");
  expect(dialogStyle.width).toBeCloseTo(dialogStyle.viewport, 0);
  expect(dialogStyle.sheets).toBeGreaterThan(0);
  await closed(page, view, () => view.keyboard.press("Escape"));
  const next = await opened(page, () => page.keyboard.press("Control+Comma"));
  await expect.poll(() => style(next)).toEqual(await style(page));
  await expect(next.locator('[data-settings-item="app-font"]')).toHaveText(
    label("desktop.settings.font_mono"),
  );
  await expect(next.locator('[data-settings-item="app-text-size"]')).toHaveText(
    "125%",
  );
  await closed(page, next, () => next.keyboard.press("Escape"));
});

test("native-select and radio arrow focus survive portalling, with child then query then Settings Escape", async ({
  page,
}) => {
  await page.goto(URL);
  const view = await opened(page, () => gear(page).click());
  const radio = surface(view).getByRole("radio").first();
  await radio.focus();
  await view.keyboard.press("ArrowRight");
  await expect(
    surface(view).locator('[data-settings-item="theme:light"]'),
  ).toBeFocused();
  await expect(
    surface(view).locator('[data-settings-item="theme:light"]'),
  ).toBeChecked();
  await view.setViewportSize({ width: 320, height: 760 });
  const select = surface(view).getByRole("combobox", {
    name: label("desktop.settings.section"),
    exact: true,
  });
  await select.focus();
  await select.press("ArrowDown");
  await expect(select).toHaveValue("language");
  await expect(select).toBeFocused();
  await select.press("ArrowDown");
  await expect(select).toHaveValue("workspace");
  await expect(select).toBeFocused();
  await select.selectOption("workspace");
  await search(view).fill("font");
  const reset = surface(view).locator('[data-settings-item="reset-layout"]');
  await reset.click();
  const child = view.getByRole("dialog", {
    name: label("desktop.dock.reset_layout"),
    exact: true,
  });
  await expect(child).toBeVisible();
  await expect.poll(() => page.context().pages().length).toBe(2);
  await view.keyboard.press("Escape");
  await expect(child).toHaveCount(0);
  await expect(reset).toBeFocused();
  await expect(search(view)).toHaveValue("font");
  await view.keyboard.press("Escape");
  await expect(search(view)).toHaveValue("");
  await expect(search(view)).toBeFocused();
  await closed(page, view, () => view.keyboard.press("Escape"));
  await expect(gear(page)).toBeFocused();
});

test("Settings scrolls its pages and narrow layout inside the task window", async ({
  page,
}) => {
  await page.goto(`${URL}&installation=ready&setup=fresh`);
  const view = await opened(page, () => gear(page).click());
  const checkScrollLayout = async (viewport: {
    width: number;
    height: number;
  }) => {
    await view.setViewportSize(viewport);
    const scrollLayout = await surface(view).evaluate((dialog) => {
      const owner = dialog.ownerDocument;
      const windowLayers = [owner.documentElement, owner.body, dialog];
      const nodes = [
        ...windowLayers,
        ...dialog.querySelectorAll<HTMLElement>("*"),
      ];
      const scrolls = (node: Element) =>
        /^(auto|scroll)$/.test(getComputedStyle(node).overflowY) &&
        node.scrollHeight > node.clientHeight + 1;
      return {
        windowOverflow: windowLayers.map(
          (node) => getComputedStyle(node).overflowY,
        ),
        scrollable: nodes.filter(scrolls).map((node) => ({
          slot: node.getAttribute("data-slot"),
          tag: node.tagName,
          classes: node.getAttribute("class"),
        })),
      };
    });
    expect(scrollLayout, JSON.stringify(viewport)).toMatchObject({
      windowOverflow: ["clip", "clip", "clip"],
    });
    const allowed =
      viewport.width === 360
        ? ["settings-scrollport"]
        : ["settings-page", "settings-navigation"];
    for (const { slot } of scrollLayout.scrollable)
      expect(allowed).toContain(slot);
  };
  await nav(view, "desktop.pane.agent").click();
  await expect(view.locator(".provider-settings")).toBeVisible();
  await checkScrollLayout({ width: 966, height: 493 });
  await checkScrollLayout({ width: 966, height: 413 });

  await nav(view, "desktop.settings.section_data_management").click();
  const acts = view.locator("[data-installation-act]");
  await expect(acts.first()).toBeVisible();
  const title = surface(view).locator('[data-slot="dialog-title"]');
  const scrollport = surface(view).locator('[data-slot="settings-scrollport"]');
  const lastControl = view.locator(
    '[data-installation-row="report_verify_document"] [data-installation-choose-file]',
  );

  for (const viewport of [
    { width: 1100, height: 900 },
    { width: 930, height: 500 },
    { width: 360, height: 420 },
  ]) {
    await checkScrollLayout(viewport);
    expect(
      await scrollport.evaluate((node) => node.scrollWidth - node.clientWidth),
    ).toBeLessThanOrEqual(1);
    await view.locator("section h2").focus();
    await lastControl.focus();
    await expect(lastControl).toBeFocused();
    await expect(lastControl).toBeInViewport({ ratio: 1 });
    await expect(title).toBeInViewport({ ratio: 1 });
    if (viewport.width === 1100) {
      const current = nav(view, "desktop.settings.section_data_management");
      await expect(current).toHaveAttribute("data-variant", "ghost");
      await expect(current).toHaveAttribute("aria-current", "page");
      await expect(current).toBeInViewport({ ratio: 1 });
      const radii = await current.evaluate((node) => {
        const style = getComputedStyle(node);
        return [
          style.borderTopLeftRadius,
          style.borderTopRightRadius,
          style.borderBottomLeftRadius,
          style.borderBottomRightRadius,
        ];
      });
      expect(
        radii.every((radius) => radius === radii[0] && parseFloat(radius) > 0),
      ).toBe(true);
    }
    if (viewport.height <= 500) {
      const scrollOwner =
        viewport.width === 360
          ? scrollport
          : surface(view).locator('[data-slot="settings-page"]');
      expect(
        await scrollOwner.evaluate((node) => node.scrollTop),
      ).toBeGreaterThan(0);
    }
    expect(await surface(view).evaluate((node) => node.scrollTop)).toBe(0);
  }
  await closed(page, view, () => view.keyboard.press("Escape"));
  await expect(gear(page)).toBeFocused();
});

test("narrow Settings keeps sections and scrolled search results reachable by keyboard", async ({
  page,
}) => {
  await page.goto(`${URL}&installation=ready&setup=fresh`);
  const view = await opened(page, () => gear(page).click());
  await view.setViewportSize({ width: 360, height: 420 });
  const scrollport = surface(view).locator('[data-slot="settings-scrollport"]');
  for (const [id, key] of [
    ["appearance", "desktop.settings.section_appearance"],
    ["language", "desktop.settings.section_language"],
    ["workspace", "desktop.settings.section_workspace"],
    ["agent", "desktop.pane.agent"],
    ["component-setup", "desktop.settings.section_component_setup"],
    ["data-management", "desktop.settings.section_data_management"],
    ["diagnostics", "desktop.settings.section_diagnostics"],
    ["development", "desktop.settings.section_development"],
    ["danger-zone", "desktop.settings.section_danger_zone"],
  ] as const) {
    await selectSettingsSection(view, id, key);
    await expect
      .poll(
        () =>
          scrollport.evaluate((node) => node.scrollWidth - node.clientWidth),
        id,
      )
      .toBeLessThanOrEqual(1);
  }
  await selectSettingsSection(
    view,
    "workspace",
    "desktop.settings.section_workspace",
  );
  await expect(view.locator("[data-about-open]")).toHaveAttribute(
    "data-variant",
    "ghost",
  );
  await selectSettingsSection(
    view,
    "component-setup",
    "desktop.settings.section_component_setup",
  );
  await expect(
    view.locator('[data-setup-element="local_ai"] [data-setup-row="local_ai"]'),
  ).toBeVisible();
  await selectSettingsSection(
    view,
    "data-management",
    "desktop.settings.section_data_management",
  );
  const input = search(view);
  await input.fill("a");
  const options = surface(view).getByRole("listbox").getByRole("option");
  await expect.poll(() => options.count()).toBeGreaterThan(6);
  await input.press("ArrowUp");
  const active = surface(view)
    .getByRole("listbox")
    .getByRole("option", { selected: true });
  await expect(active).toHaveAttribute("data-variant", "ghost");
  await expect(active).toBeInViewport({ ratio: 1 });
  await expect(input).toBeFocused();
  await input.press("Escape");
  await expect(input).toHaveValue("");
  await expect(input).toBeFocused();
  await expect(input).toBeInViewport({ ratio: 1 });
  await closed(page, view, () => view.keyboard.press("Escape"));
  await expect(gear(page)).toBeFocused();
});

test("the actual Agent task popup stays in the destination window and child Escape preserves query and assignment", async ({
  page,
}) => {
  await page.goto(URL);
  const view = await opened(page, () =>
    page
      .locator(".pane-agent")
      .getByRole("button", {
        name: label("desktop.agent.settings"),
        exact: true,
      })
      .click(),
  );
  const tasks = surface(view)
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
  const before = await tasks.innerText();
  const mutations = async () =>
    (await calls(page)).filter((call) =>
      /localModelsSetTask|providerSet|agentAccessIssue/.test(call),
    );
  const beforeCalls = await mutations();
  await search(view).fill("font");
  await change.click();
  const popup = view.getByRole("dialog", {
    name: label("desktop.providers.task_model_model", { task }),
    exact: true,
  });
  await expect(popup).toBeVisible();
  await expect(page.locator("[data-settings-agent-layer]")).toHaveCount(0);
  expect(
    await popup.evaluate((node) => node.ownerDocument.body.dataset.taskWindow),
  ).toBe("settings");
  await view.keyboard.press("Escape");
  await expect(popup).toHaveCount(0);
  await expect(change).toBeFocused();
  await expect(search(view)).toHaveValue("font");
  expect(await tasks.innerText()).toBe(before);
  expect(await mutations()).toEqual(beforeCalls);
  await view.keyboard.press("Escape");
  await nav(view, "desktop.settings.section_appearance").click();
  await nav(view, "desktop.pane.agent").click();
  await expect(view.locator(".provider-settings")).toHaveCount(1);
  await expect(tasks).toContainText(task);
  await closed(page, view, () =>
    surface(view)
      .getByRole("button", {
        name: label("desktop.settings.close"),
        exact: true,
      })
      .click(),
  );
});

test("reader replacement clears the actual portalled Agent draft and rejects the old held access reply", async ({
  page,
}) => {
  await page.goto(URL);
  await page.evaluate(() => window.__scenarioAgentAccessHold!.hold());
  const view = await opened(page, () =>
    page
      .locator(".pane-agent")
      .getByRole("button", {
        name: label("desktop.agent.settings"),
        exact: true,
      })
      .click(),
  );
  const lane = view.locator('.provider-settings [data-lane="kimi_api"]');
  await lane.locator('[data-settings-action="key"]').click();
  await lane
    .locator('input[type="password"]')
    .fill("FAKE-native-old-reader-draft");
  await page.evaluate(() =>
    window.__scenarioLanguage!.switchAccount("Other profile", "en"),
  );
  await expect(view.locator('[data-settings-section="agent"]')).toHaveCount(0);
  await expect(
    view.locator('[data-settings-section="appearance"]'),
  ).toBeVisible();
  await page.evaluate(() => window.__scenarioAgentAccessHold!.release());
  await expect(view.locator('input[type="password"]')).toHaveCount(0);
  expect(await view.locator("body").textContent()).not.toContain(
    "FAKE-native-old-reader-draft",
  );
  await nav(view, "desktop.pane.agent").click();
  await expect(view.locator(".agent-access")).toBeVisible();
  await expect(
    view.locator('.provider-settings input[type="password"]'),
  ).toHaveCount(0);
  await closed(page, view, () => view.keyboard.press("Escape"));
});

test("closing the child during installation handover reopens the guarded visit and preserves reader-independent secret and locale safety", async ({
  page,
}) => {
  await page.goto(`${URL}&installation=ready`);
  let view = await opened(page, () => gear(page).click());
  await nav(view, "desktop.settings.section_data_management").click();
  const served = servedInstallation("en");
  const words = served.catalogue.words;
  const offer = served.catalogue.families
    .flatMap((family) => family.acts)
    .find((act) => act.delivers_secret)!;
  const action = view.locator(`[data-installation-act="${offer.act}"]`);
  const row = view.locator(`[data-installation-row="${offer.act}"]`);
  await row
    .getByLabel(words.passphrase_label, { exact: true })
    .fill("synthetic native visit passphrase");
  await action.click();
  await expect(view.locator("[data-installation-recovery-code]")).toHaveText(
    FIXTURE_RECOVERY_CODE,
  );
  await view
    .getByLabel(words.recovery_prompt, { exact: true })
    .fill(FIXTURE_RECOVERY_CODE);
  const before = (await calls(page)).filter(
    (call) => call === "installation.catalogue",
  ).length;
  view = await opened(page, () => view.close());
  await expect(view.locator("[data-installation-recovery-code]")).toHaveText(
    FIXTURE_RECOVERY_CODE,
  );
  await expect(
    view.getByLabel(words.recovery_prompt, { exact: true }),
  ).toHaveValue(FIXTURE_RECOVERY_CODE);
  await expect.poll(() => page.context().pages().length).toBe(2);
  await page.evaluate(() =>
    window.__scenarioLanguage!.switchAccount("Other profile", "es"),
  );
  await expect(view.locator("html")).toHaveAttribute("lang", "es");
  expect(
    (await calls(page)).filter((call) => call === "installation.catalogue")
      .length,
  ).toBe(before);
  await view.keyboard.press("Escape");
  await expect(view.locator("[data-installation-recovery-code]")).toHaveText(
    FIXTURE_RECOVERY_CODE,
  );
  await view
    .getByRole("button", { name: words.recovery_confirm, exact: true })
    .click();
  await expect(view.locator("[data-installation-outcome]")).toBeVisible();
  await expect(
    view.locator(`[data-installation-act="${offer.act}"]`),
  ).toHaveText(servedInstallation("es").catalogue.words.run);
  const stored = await page.evaluate(() => JSON.stringify(localStorage));
  expect(stored).not.toContain(FIXTURE_RECOVERY_CODE);
  expect(stored).not.toContain("synthetic native visit passphrase");
  await closed(page, view, () => view.close());
  await expect(gear(page)).toBeFocused();
});

test("a delayed installation run survives child Close and locale/reader replacement before its real fixture answer settles", async ({
  page,
}) => {
  await page.goto(`${URL}&installation=ready`);
  let view = await opened(page, () => gear(page).click());
  await nav(view, "desktop.settings.section_data_management").click();
  const served = servedInstallation("en");
  const words = served.catalogue.words;
  const offer = served.catalogue.families
    .flatMap((family) => family.acts)
    .find((act) => act.delivers_secret)!;
  const action = view.locator(`[data-installation-act="${offer.act}"]`);
  const row = view.locator(`[data-installation-row="${offer.act}"]`);
  await row
    .getByLabel(words.passphrase_label, { exact: true })
    .fill("synthetic held run passphrase");
  await page.evaluate(() => window.__scenarioInstallation!.holdRun());
  await action.click();
  await expect(
    view.locator("[data-installation]").getByRole("status"),
  ).toHaveText(words.progress);
  await expect(
    view.locator('[data-installation-act="profile_list"]'),
  ).toBeDisabled();
  view = await opened(page, () => view.close());
  await expect(
    view.locator("[data-installation]").getByRole("status"),
  ).toHaveText(words.progress);
  await expect(
    view
      .locator(`[data-installation-row="${offer.act}"]`)
      .getByLabel(words.passphrase_label, { exact: true }),
  ).toHaveValue("synthetic held run passphrase");
  await page.evaluate(() =>
    window.__scenarioLanguage!.switchAccount("Other profile", "es"),
  );
  await expect(view.locator("html")).toHaveAttribute("lang", "es");
  await view.keyboard.press("Escape");
  await expect(
    view.locator("[data-installation]").getByRole("status"),
  ).toHaveText(words.progress);
  expect(
    (await calls(page)).filter((call) => call.startsWith("installation.act:")),
  ).toEqual([`installation.act:${offer.act}`]);
  await page.evaluate(() => window.__scenarioInstallation!.releaseRun());
  await expect(view.locator("[data-installation-recovery-code]")).toHaveText(
    FIXTURE_RECOVERY_CODE,
  );
  await expect(
    view
      .locator(`[data-installation-row="${offer.act}"]`)
      .getByLabel(words.passphrase_label, { exact: true }),
  ).toHaveCount(0);
  await view
    .getByRole("button", { name: words.recovery_cancel, exact: true })
    .click();
  await expect(view.locator("[data-installation-outcome]")).toBeVisible();
  expect(await calls(page)).toContain("installation.read_back:declined");
  const stored = await page.evaluate(() => JSON.stringify(localStorage));
  expect(stored).not.toContain("synthetic held run passphrase");
  expect(stored).not.toContain(FIXTURE_RECOVERY_CODE);
  await closed(page, view, () => view.close());
  await expect(gear(page)).toBeFocused();
});
