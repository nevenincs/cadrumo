import { expect, test } from "@playwright/test";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import {
  openSettings,
  selectSettingsSection,
  settingsSurface,
} from "../support/settings";

test.use({ hasTouch: true });

test("workspace reset requires its actual confirmation and preserves typography; typography reset preserves terminal choices", async ({
  page,
}) => {
  await seedLayout(page, {
    prefs: {
      uiFont: "serif",
      uiScale: "125",
      terminals: "dark",
      fontSize: "large",
      appearance: "dark",
    },
    layout: { agentShown: false, panelOpen: true },
  });
  await page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await openSettings(page);
  await selectSettingsSection(
    page,
    "workspace",
    "desktop.settings.section_workspace",
  );
  await settingsSurface(page)
    .getByRole("button", { name: label("desktop.settings.reset_layout") })
    .click();
  const confirmation = page.getByRole("dialog", {
    name: label("desktop.dock.reset_layout"),
    exact: true,
  });
  await expect(confirmation).toBeVisible();
  await confirmation
    .getByRole("button", {
      name: label("desktop.dock.reset_layout"),
      exact: true,
    })
    .click();
  await expect(confirmation).toHaveCount(0);
  await expect(page.locator("html")).toHaveAttribute("data-ui-font", "serif");
  await expect(page.locator("html")).toHaveAttribute("data-ui-scale", "125");
  await selectSettingsSection(
    page,
    "appearance",
    "desktop.settings.section_appearance",
  );
  await settingsSurface(page)
    .getByRole("button", { name: label("desktop.settings.reset_typography") })
    .click();
  await expect(page.locator("html")).toHaveAttribute("data-ui-font", "default");
  await expect(page.locator("html")).toHaveAttribute("data-ui-scale", "100");
  await selectSettingsSection(
    page,
    "appearance",
    "desktop.settings.section_appearance",
  );
  await expect(
    settingsSurface(page).locator(
      '[data-settings-item="terminal-colors:dark"]',
    ),
  ).toBeChecked();
  await expect(
    settingsSurface(page).locator(
      '[data-settings-item="terminal-text-size:large"]',
    ),
  ).toBeChecked();
});

test("200 percent CSS zoom reflows the real Settings surface and keeps the final typography action reachable", async ({
  page,
}) => {
  await page.setViewportSize({ width: 640, height: 720 });
  await seedLayout(page, { prefs: { uiFont: "mono", uiScale: "150" } });
  await page.goto(
    "/scenarios.html?scenario=signed-in&latency=0&bar=off&lang=hu",
  );
  await openSettings(page);
  await page.evaluate(() => {
    document.documentElement.style.zoom = "2";
  });
  const reset = settingsSurface(page).getByRole("button", {
    name: label("desktop.settings.reset_typography", {}, "hu"),
  });
  await reset.focus();
  await expect(reset).toBeInViewport();
  const box = await settingsSurface(page).boundingBox();
  expect(box).not.toBeNull();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(640);
  await expect(
    settingsSurface(page).getByRole("combobox", {
      name: label("desktop.settings.section", {}, "hu"),
    }),
  ).toBeVisible();
});

test("font and fractional scale apply immediately, persist through pagehide/reload, and leave terminal options intact", async ({
  page,
}) => {
  await seedLayout(page, {
    prefs: { appearance: "dark", terminals: "dark", fontSize: "x-large" },
  });
  await page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await openSettings(page);
  const font = settingsSurface(page).getByLabel(
    label("desktop.settings.app_font"),
  );
  const scale = settingsSurface(page).getByLabel(
    label("desktop.settings.app_text_size"),
  );
  const before = await page
    .locator("html")
    .evaluate((root) => getComputedStyle(root).fontSize);
  await font.focus();
  await font.press("ArrowDown");
  const menu = page.getByRole("menu", {
    name: label("desktop.settings.app_font"),
  });
  await expect(
    menu.getByRole("menuitemradio", { checked: true }),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
  await expect(font).toBeFocused();
  await font.press("ArrowDown");
  await page.keyboard.press("End");
  await expect(
    menu.getByRole("menuitemradio", {
      name: label("desktop.settings.font_mono"),
    }),
  ).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(font).toBeFocused();
  await scale.click();
  await page
    .getByRole("menuitemradio", { name: "112.5%", exact: true })
    .click();
  await expect(scale).toBeFocused();
  await expect(page.locator("html")).toHaveAttribute("data-ui-font", "mono");
  await expect(page.locator("html")).toHaveAttribute("data-ui-scale", "112.5");
  await expect
    .poll(() =>
      page.locator("html").evaluate((root) => getComputedStyle(root).fontSize),
    )
    .not.toBe(before);
  await page.evaluate(() =>
    window.dispatchEvent(new PageTransitionEvent("pagehide")),
  );
  const stored = await page.evaluate(
    () =>
      JSON.parse(localStorage.getItem("cadrumo-shell-layout") ?? "{}").prefs,
  );
  expect(stored).toMatchObject({
    uiFont: "mono",
    uiScale: "112.5",
    appearance: "dark",
    terminals: "dark",
    fontSize: "x-large",
  });
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-ui-font", "mono");
  await expect(page.locator("html")).toHaveAttribute("data-ui-scale", "112.5");
  await openSettings(page);
  await selectSettingsSection(
    page,
    "appearance",
    "desktop.settings.section_appearance",
  );
  await expect(
    settingsSurface(page).locator(
      '[data-settings-item="terminal-colors:dark"]',
    ),
  ).toHaveAttribute("aria-checked", "true");
  await expect(
    settingsSurface(page).locator(
      '[data-settings-item="terminal-text-size:x-large"]',
    ),
  ).toHaveAttribute("aria-checked", "true");
});

for (const family of ["default", "system", "serif", "mono"] as const) {
  test(`maximum ${family} typography remains reachable at narrow/short width with coarse input and reduced motion`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 320, height: 480 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    await seedLayout(page, { prefs: { uiFont: family, uiScale: "150" } });
    await page.goto(
      "/scenarios.html?scenario=signed-in&latency=0&bar=off&lang=hu",
    );
    await openSettings(page);
    await expect(
      settingsSurface(page).getByRole("combobox", {
        name: label("desktop.settings.section", {}, "hu"),
      }),
    ).toBeVisible();
    await expect(settingsSurface(page).getByRole("navigation")).toBeHidden();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    ).toBe(true);
    const reset = settingsSurface(page).getByRole("button", {
      name: label("desktop.settings.reset_typography", {}, "hu"),
    });
    await reset.focus();
    await expect(reset).toBeInViewport();
    await reset.press("Enter");
    await expect(page.locator("html")).toHaveAttribute("data-ui-scale", "100");
    await expect(page.locator("html")).toHaveAttribute(
      "data-ui-font",
      "default",
    );
    await expect(settingsSurface(page)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.locator('[data-rail="settings"]')).toBeFocused();
  });
}

test("legacy and invalid typography fields fall back independently while valid preferences survive", async ({
  page,
}) => {
  await page.addInitScript(() =>
    localStorage.setItem(
      "cadrumo-shell-layout",
      JSON.stringify({
        prefs: {
          uiFont: "unknown-font",
          uiScale: "125",
          appearance: "light",
          terminals: "dark",
        },
      }),
    ),
  );
  await page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await expect(page.locator("html")).toHaveAttribute("data-ui-font", "default");
  await expect(page.locator("html")).toHaveAttribute("data-ui-scale", "125");
  await expect(page.locator("html")).toHaveAttribute("data-scheme", "light");
  await openSettings(page);
  await expect(
    settingsSurface(page).getByLabel(label("desktop.settings.app_font")),
  ).toHaveText(label("desktop.settings.font_default"));
  await selectSettingsSection(
    page,
    "appearance",
    "desktop.settings.section_appearance",
  );
  await expect(
    settingsSurface(page).locator(
      '[data-settings-item="terminal-colors:dark"]',
    ),
  ).toHaveAttribute("aria-checked", "true");
});

test("Follow system responds to OS changes and explicit appearance remains fixed", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/scenarios.html?scenario=signed-in&latency=0&bar=off");
  await openSettings(page);
  await expect(
    settingsSurface(page).getByRole("radio", {
      name: label("desktop.settings.follow_system"),
    }),
  ).toBeChecked();
  await expect(page.locator("html")).toHaveAttribute("data-scheme", "light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(page.locator("html")).toHaveAttribute("data-scheme", "dark");
  await settingsSurface(page)
    .getByRole("radio", { name: label("desktop.settings.light"), exact: true })
    .click();
  await page.emulateMedia({ colorScheme: "light" });
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(page.locator("html")).toHaveAttribute("data-scheme", "light");
});
