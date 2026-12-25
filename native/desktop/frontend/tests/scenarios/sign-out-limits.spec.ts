import { expect, test, type Page } from "@playwright/test";
import type { SignInExpiry, SignOutNotice } from "../../src/ipc/signInContract";
import { calls, password } from "../support/scenarioShell";
import { label } from "../support/strings";

const signedIn = "/scenarios.html?scenario=signed-in&latency=0&bar=off";
const profile = (page: Page) => page.locator(".titlebar .profile-name");
const expire = (page: Page, limit: SignInExpiry) =>
  page.evaluate((value) => window.__scenarioRuntime!.expire(value), limit);
const announce = (page: Page, reason: SignOutNotice["reason"]) =>
  page.evaluate(
    (value) =>
      window.__scenarioRuntime!.announceSignOut({
        signalId: `signal-${value}`,
        reason: value,
        deadline: new Date(Date.now() + 120_000).toISOString(),
      }),
    reason,
  );
const warning = (page: Page) =>
  page.getByRole("dialog", { name: label("desktop.signin.ending_title") });

test("the sign-in dialog says which limit ended the session, as the runtime served it", async ({
  page,
}) => {
  await page.goto(signedIn);
  await expect(profile(page)).toBeVisible();
  await expire(page, { reason: "idle", limitMinutes: 15 });
  const dialog = page.locator(".sign-in");
  await expect(dialog).toContainText(
    label("desktop.signin.ended_idle", { duration: "15 minutes" }),
  );
  await expect(dialog).toContainText("15 minutes");
  await expire(page, { reason: "absolute_limit", limitMinutes: 240 });
  await expect(dialog).toContainText(
    label("desktop.signin.ended_limit", { duration: "4 hours" }),
  );
  await expect(dialog).toContainText("4 hours");
});

test("a sign-in that no limit ended is asked for with its ordinary words", async ({
  page,
}) => {
  await page.goto("/scenarios.html?scenario=signed-out&latency=0&bar=off");
  await expect(page.locator(".sign-in")).toContainText(
    label("desktop.signin.lead"),
  );
});

test("an announced sign-out counts down in a dialog and the person's input takes it away", async ({
  page,
}) => {
  await page.goto(signedIn);
  await expect(profile(page)).toBeVisible();
  await announce(page, "idle");
  await expect(warning(page)).toContainText(
    label("desktop.signin.ending_idle", { time: "" }).trim(),
  );
  await expect(warning(page)).toContainText(/1:5\d/);
  const first = await warning(page).textContent();
  await expect.poll(() => warning(page).textContent()).not.toBe(first);
  await expect.poll(calls(page, "noteActivity")).toBe(0);
  await warning(page)
    .getByRole("button", { name: label("desktop.signin.stay") })
    .first()
    .press("Enter");
  await expect(warning(page)).toHaveCount(0);
  await expect.poll(calls(page, "noteActivity")).toBe(1);
  await expect(profile(page)).toBeVisible();
});

test("the longest duration has its own words, and the end replaces the warning", async ({
  page,
}) => {
  await page.goto(signedIn);
  await expect(profile(page)).toBeVisible();
  await announce(page, "absolute_limit");
  await expect(warning(page)).toContainText(
    label("desktop.signin.ending_limit", { time: "" }).trim(),
  );
  await expire(page, { reason: "absolute_limit", limitMinutes: 240 });
  await expect(warning(page)).toHaveCount(0);
  await expect(password(page)).toBeVisible();
});
