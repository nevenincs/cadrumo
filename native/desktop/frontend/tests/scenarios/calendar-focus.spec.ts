import { expect, test } from "@playwright/test";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import {
  startFromDocs,
  open,
  password,
  submit,
} from "../support/scenarioShell";
import {
  calendarTab,
  openCalendar,
  openWithheldHome,
} from "../support/scenarioRail";

// Where the keyboard goes as the filing calendar is shown, put aside, signed out of and replaced.

test.beforeEach(async ({ page: target }) => {
  await startFromDocs(target);
});

test("the documentation keeps its place under the calendar", async ({
  page: target,
}) => {
  await seedLayout(target);
  await open(target, "signed-in");
  const frame = target.frameLocator(".docs-frame");
  await frame.getByRole("link", { name: "Second page" }).click();
  await expect(frame.getByRole("heading", { level: 1 })).not.toHaveText(
    "Stand-in documentation",
  );
  const second = await frame.getByRole("heading", { level: 1 }).textContent();
  await openCalendar(target);
  await expect(target.locator(".docs-frame")).toBeHidden();
  await expect(target.locator(".docs-frame")).toHaveCount(1);
  // Put away by choosing another page, or by the pane's own way back.
  await target.locator('[data-rail="docs"]').click();
  await expect(target.locator(".docs-frame")).toBeVisible();
  await expect(frame.getByRole("heading", { level: 1 })).toHaveText(
    second ?? "",
  );
  await openCalendar(target);
  // The header speaks of the calendar while it shows it.
  const head = target.locator('[data-dock-header="docs"]');
  await expect(
    head.getByRole("button", { name: label("desktop.dock.expand") }),
  ).toBeVisible();
  await expect(
    head.getByRole("button", { name: label("desktop.pane.maximize_docs") }),
  ).toHaveCount(0);
  await head.getByRole("button", { name: label("desktop.dock.close") }).click();
  await expect(target.locator(".docs-frame")).toBeVisible();
  await expect(target.locator("#tab-docs")).toHaveText(
    label("desktop.pane.docs"),
  );
});

test("Home's sign-in gets focus back when the dialog is put aside", async ({
  page: target,
}) => {
  await open(target, "signed-out");
  await target.keyboard.press("Escape");
  await expect(target.locator(".sign-in")).toHaveCount(0);
  const home = await openWithheldHome(target);
  const signIn = home.getByRole("button", {
    name: label("desktop.signin.submit"),
    exact: true,
  });
  await signIn.click();
  await expect(password(target)).toBeFocused();
  await target.keyboard.press("Escape");
  await expect(target.locator(".sign-in")).toHaveCount(0);
  await expect(signIn).toBeFocused();
  await signIn.click();
  await password(target).fill("demo");
  await submit(target).click();
  await expect(calendarTab(target)).toBeVisible();
});

test("signing out from the calendar leaves Home saying so, with no tabs", async ({
  page: target,
}) => {
  await open(target, "signed-in");
  await openCalendar(target);
  await target.keyboard.press("ControlOrMeta+k");
  const palette = target.locator(".palette");
  await palette
    .getByRole("combobox", { name: label("desktop.palette.label") })
    .fill(label("desktop.account.sign_out"));
  await target.keyboard.press("Enter");
  const home = target.getByRole("region", {
    name: label("desktop.home.title"),
    exact: true,
  });
  await expect(home).toContainText(label("desktop.account.signed_out"));
  await expect(home.getByRole("listitem")).toHaveCount(0);
  await expect(calendarTab(target)).toHaveCount(0);
});

test("the calendar's own actions replace the documentation's while it is shown", async ({
  page: target,
}) => {
  await target.clock.install();
  await open(target, "signed-in");
  await openCalendar(target);
  await target
    .getByRole("button", { name: label("desktop.rail.search") })
    .click();
  const palette = target.locator(".palette");
  for (const key of ["desktop.action.zoom_in", "desktop.action.docs_back"]) {
    await palette
      .getByRole("combobox", { name: label("desktop.palette.label") })
      .fill(label(key));
    await expect(
      palette.locator(".palette-title").filter({ hasText: label(key) }),
    ).toHaveCount(0);
  }
  await target.keyboard.press("Escape");
  // A zoom chord changes nothing that is not on screen. The layout is
  // saved a quarter of a second after a change: the clock is run past it.
  await target.keyboard.press("ControlOrMeta+=");
  await target.clock.runFor(2000);
  await target.locator('[data-rail="docs"]').click();
  await target
    .getByRole("button", { name: label("desktop.rail.search") })
    .click();
  await palette
    .getByRole("combobox", { name: label("desktop.palette.label") })
    .fill(label("desktop.action.zoom_reset"));
  await expect(
    palette
      .locator(".palette-title")
      .filter({ hasText: label("desktop.action.zoom_reset") }),
  ).toHaveCount(1);
  expect(
    await target.evaluate(
      () =>
        JSON.parse(localStorage.getItem("cadrumo-shell-layout") ?? "{}").layout
          ?.zoom ?? 1,
    ),
  ).toBe(1);
});

test("the calendar chosen while the console is maximized takes the keyboard", async ({
  page: target,
}) => {
  await open(target, "signed-in");
  await openCalendar(target);
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  await expect(calendarTab(target)).toBeFocused();
  await target
    .locator('[data-dock-header="console"]')
    .getByRole("button", { name: label("desktop.dock.expand") })
    .click();
  await expect(page).toBeHidden();
  await target.locator('[data-terminal="console"] .xterm-screen').click();
  await target.keyboard.press("ControlOrMeta+Shift+k");
  const palette = target.locator(".palette");
  await palette
    .getByRole("combobox", { name: label("desktop.palette.label") })
    .fill(label("desktop.calendar.title"));
  await target.keyboard.press("Enter");
  await expect(palette).toHaveCount(0);
  await expect(page).toBeVisible();
  await expect(page).toBeFocused();
});

test("the calendar's chord opens Home saying why it is withheld, with no calendar", async ({
  page: target,
}) => {
  await seedLayout(target, {
    layout: { agentShown: false, docsShown: false, page: "docs" },
  });
  await open(target, "error");
  await expect(target.locator(".sign-in")).toBeVisible();
  await target.keyboard.press("Escape");
  await expect(target.locator(".sign-in")).toHaveCount(0);
  await target.keyboard.press("ControlOrMeta+Shift+D");
  await expect(
    target.getByRole("region", {
      name: label("desktop.home.title"),
      exact: true,
    }),
  ).toBeVisible();
  await expect(calendarTab(target)).toHaveCount(0);
  await expect(target.locator(".calendar-page")).toHaveCount(0);
});

test("the palette opens the calendar, and choosing it again keeps it open", async ({
  page: target,
}) => {
  await open(target, "signed-in");
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  for (let round = 0; round < 2; round++) {
    await target
      .getByRole("button", { name: label("desktop.rail.search") })
      .click();
    const palette = target.locator(".palette");
    await palette
      .getByRole("combobox", { name: label("desktop.palette.label") })
      .fill(label("desktop.calendar.title"));
    await target.keyboard.press("Enter");
    await expect(palette).toHaveCount(0);
    await expect(page).toBeFocused();
  }
});
