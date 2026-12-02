import { expect, test } from "@playwright/test";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import {
  startFromDocs,
  open,
  password,
  submit,
  calls,
} from "../support/scenarioShell";
import { errorsHeld } from "../support/scenarioLogView";
import { calendarButton } from "../support/scenarioRail";

// Where the keyboard goes around the sign-in dialog: refusals, origins, admission and terminals-unavailable.

test.beforeEach(async ({ page: target }) => {
  await startFromDocs(target);
});

test("a refusal does not take the keyboard back from where the person moved it", async ({
  page: target,
}) => {
  await target.goto("/scenarios.html?scenario=wrong-password&latency=600");
  await password(target).fill("not-the-password");
  await target.keyboard.press("Enter");
  const dismiss = target
    .locator(".sign-in")
    .getByRole("button", { name: label("desktop.signin.dismiss") });
  await dismiss.focus();
  await expect(target.locator(".sign-in")).toContainText(
    label("desktop.signin.refused.invalid"),
  );
  await expect(dismiss).toBeFocused();
});

for (const origin of ["start", "calendar", "palette", "header"] as const)
  test(`the dialog opened from the ${origin} holds the keyboard in the password field`, async ({
    page: target,
  }) => {
    await open(target, "signed-out");
    const dialog = target.locator(".sign-in");
    await expect(dialog).toBeVisible();
    const signIn = { name: label("desktop.signin.submit"), exact: true };
    if (origin !== "start") {
      await target.keyboard.press("Escape");
      await expect(dialog).toHaveCount(0);
    }
    if (origin === "calendar") {
      await calendarButton(target).click();
      await target
        .getByRole("region", { name: label("desktop.calendar.title") })
        .getByRole("button", signIn)
        .click();
    } else if (origin === "palette") {
      await target
        .getByRole("button", {
          name: label("desktop.rail.settings"),
          exact: true,
        })
        .focus();
      await target.keyboard.press("ControlOrMeta+k");
      await target
        .locator(".palette")
        .getByRole("combobox", { name: label("desktop.palette.label") })
        .fill(label("desktop.signin.submit"));
      await target.keyboard.press("Enter");
    } else if (origin === "header") {
      await target
        .getByRole("button", { name: label("desktop.titlebar.profile_menu") })
        .click();
      await target
        .locator(".account-menu")
        .getByRole("menuitem", signIn)
        .click();
    }
    await expect(password(target)).toBeFocused();
  });

test("terminals-unavailable: signed out, sign-in is the only way on", async ({
  page: target,
}) => {
  // Records keep arriving, so the shell is drawn again and again while a
  // wish for focus could still be granted.
  await open(target, "terminals-unavailable", "&feed=200");
  const dialog = target.locator(".sign-in");
  await expect(dialog).toBeVisible();
  await target.keyboard.press("Escape");
  await calendarButton(target).click();
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  await expect(page).toContainText(label("desktop.account.signed_out"));
  await expect(
    page.getByRole("button", {
      name: label("desktop.signin.submit"),
      exact: true,
    }),
  ).toBeVisible();
});

test("terminals-unavailable: the dialog keeps the keyboard while the account is read again", async ({
  page: target,
}) => {
  await open(target, "terminals-unavailable");
  await expect(password(target)).toBeFocused();
  // With the shell drawn again and again: each return to the window has the
  // account read again, and each answer draws the shell.
  const asked = calls(target, "signInStatus");
  const before = await asked();
  for (let draw = 0; draw < 4; draw++) {
    await target.evaluate(() => window.dispatchEvent(new Event("focus")));
    await target.waitForTimeout(330);
  }
  expect(await asked()).toBeGreaterThan(before + 2);
  await expect(password(target)).toBeFocused();
});

test("signing in from the calendar keeps the keyboard in the calendar", async ({
  page: target,
}) => {
  await open(target, "signed-out", "&feed=200");
  await target.keyboard.press("Escape");
  await expect(target.locator(".sign-in")).toHaveCount(0);
  await calendarButton(target).click();
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  await page
    .getByRole("button", { name: label("desktop.signin.submit"), exact: true })
    .click();
  await password(target).fill("demo");
  await submit(target).click();
  await expect(page.locator(".calendar-bar").first()).toBeVisible();
  // Nothing else takes the keyboard through several draws of the shell.
  const held = await errorsHeld(target)();
  await target.waitForTimeout(1300);
  expect(await errorsHeld(target)()).toBeGreaterThan(held);
  await expect(page).toBeFocused();
});

test("a view asked for while the sign-in dialog is leaving gets the keyboard", async ({
  page: target,
}) => {
  const filter = target.locator(".logview .filter-text");
  // Put aside, with the logs asked for before the dialog has gone.
  await open(target, "signed-out");
  await expect(password(target)).toBeFocused();
  await target.keyboard.press("Escape");
  await target.keyboard.press("Control+Shift+KeyL");
  await expect(filter).toBeFocused();
  await expect(target.locator(".sign-in")).toHaveCount(0);
  await expect(filter).toBeFocused();
});

test("a view asked for as a sign-in is admitted gets the keyboard, not the page the sign-in came from", async ({
  page: target,
}) => {
  const filter = target.locator(".logview .filter-text");
  // The calendar's way in is asked for, so the calendar would take the
  // keyboard back once admitted.
  await open(target, "signed-out");
  await target.keyboard.press("Escape");
  await expect(target.locator(".sign-in")).toHaveCount(0);
  await calendarButton(target).click();
  await target
    .getByRole("region", { name: label("desktop.calendar.title") })
    .getByRole("button", { name: label("desktop.signin.submit"), exact: true })
    .click();
  // The dialog is a moment in leaving; the chord is pressed in that moment,
  // by the page itself the instant the dialog starts to go.
  await password(target).fill("demo");
  await target.evaluate(() => {
    const dialog = document.querySelector(".sign-in");
    if (!dialog) throw new Error("no sign-in dialog");
    new MutationObserver((_, observer) => {
      if (dialog.getAttribute("data-state") !== "closed") return;
      observer.disconnect();
      document.body.dispatchEvent(
        new KeyboardEvent("keydown", {
          key: "L",
          code: "KeyL",
          ctrlKey: true,
          shiftKey: true,
          bubbles: true,
          cancelable: true,
        }),
      );
    }).observe(dialog, { attributes: true, attributeFilter: ["data-state"] });
  });
  await target.keyboard.press("Enter");
  await expect(target.locator(".sign-in")).toHaveCount(0);
  await expect(filter).toBeFocused();
});

test("the sign-in dialog leaves the keyboard in the documentation", async ({
  page: target,
}) => {
  await seedLayout(target);
  // Put aside: the pane that is shown takes it.
  await open(target, "signed-out");
  await expect(password(target)).toBeFocused();
  await target.keyboard.press("Escape");
  await expect(target.locator(".sign-in")).toHaveCount(0);
  await expect(target.locator(".docs-frame")).toBeFocused();
  // Admitted: the same.
  await open(target, "signed-out");
  await password(target).fill("demo");
  await submit(target).click();
  await expect(target.locator(".sign-in")).toHaveCount(0);
  await expect(target.locator(".docs-frame")).toBeFocused();
});
