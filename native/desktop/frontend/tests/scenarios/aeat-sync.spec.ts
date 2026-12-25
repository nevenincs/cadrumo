import { expect, test, type Locator, type Page } from "@playwright/test";
import {
  DEMO_FILED_YEARS,
  demoAeatSyncScope,
} from "../../src/dev/aeatSyncFixture";
import {
  SERVED_BORRADOR_IMPORT_YEARS,
  SERVED_RENTA_PAGE,
} from "../../src/dev/servedBorradorGuide";
import { AEAT_SYNC_AREAS } from "../../src/shell/aeatSync";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import { fixtureYear } from "../../src/dev/fixtureDates";

// The AEAT data page draws what the host serves for each area: whether it
// was ever brought, how current it is and the counts beside it. An update
// from it checks what it needs, goes on in view and ends in its results.

async function open(target: Page, scenario: string) {
  await target.goto(`/scenarios.html?scenario=${scenario}&latency=0&bar=off`);
  return reach(target);
}

async function reach(target: Page, language = "en") {
  await target.keyboard.press("ControlOrMeta+Shift+KeyK");
  const input = target.locator(".palette").getByRole("combobox", {
    name: label("desktop.palette.label", {}, language),
  });
  await expect(input).toBeFocused();
  await input.fill("aeat-sync");
  await target.keyboard.press("Enter");
  const page = target.locator(".aeat-sync-page");
  await expect(page).toBeVisible();
  return page;
}

const area = (page: Locator, id: string) => page.locator(`[data-area="${id}"]`);
const update = (page: Locator) =>
  page.getByRole("button", {
    name: label("desktop.aeat_sync.get"),
    exact: true,
  });
// Starting an update signs in to the AEAT, so the press asks first; the
// person's word is what starts it.
const confirmation = (page: Locator) => page.page().getByRole("dialog");
async function accept(page: Locator, language = "en") {
  await expect(confirmation(page)).toContainText(
    label("desktop.aeat_sync.confirm", {}, language),
  );
  await confirmation(page)
    .getByRole("button", {
      name: label("desktop.aeat_sync.get", {}, language),
      exact: true,
    })
    .click();
}
async function confirm(page: Locator, language = "en") {
  await accept(page, language);
  await expect(confirmation(page)).toHaveCount(0);
}
async function bring(page: Locator) {
  await update(page).click();
  await confirm(page);
}
// Where a check needs the person, the panel stays open and shows it there.
async function bringToChecks(page: Locator) {
  await update(page).click();
  await accept(page);
}
const done = (page: Locator) =>
  page.getByRole("button", {
    name: label("desktop.aeat_sync.progress.done_all"),
    exact: true,
  });
const progress = (page: Locator) => page.locator(".aeat-sync-progress");
const results = (page: Locator) => page.getByTestId("aeat-sync-results");
// What asks something of the person is a notice in the status pane beside the
// page, never a line inside it.
const notices = (page: Locator) =>
  page.page().locator("[data-side-pane-notices]");
const button = (scope: Locator, key: string, values = {}) =>
  scope.getByRole("button", { name: label(key, values), exact: true });
const calls = (target: Page, prefix: string) =>
  target.evaluate(
    (start: string) =>
      (window.__scenarioHostCalls ?? []).filter((call: string) =>
        call.startsWith(start),
      ),
    prefix,
  );

test("progress observation can reconnect before another update is allowed", async ({
  page: target,
}) => {
  await target.goto("/scenarios.html?scenario=aeat-sync&latency=0&bar=off");
  await expect
    .poll(() => target.evaluate(() => Boolean(window.__scenarioAeatRun)))
    .toBe(true);
  await target.evaluate(() => window.__scenarioAeatRun!.failObservations(true));
  const page = await reach(target);
  const reload = button(notices(page), "desktop.aeat_sync.progress.reload");
  await expect(reload).toBeVisible();
  await expect(update(page)).toBeDisabled();
  await expectNoCalls(target, "aeatSync.start");
  await target.evaluate(() =>
    window.__scenarioAeatRun!.failObservations(false),
  );
  await reload.click();
  await expect(update(page)).toBeEnabled();
  await target.evaluate(() => window.__scenarioAeatRun!.publish("running"));
  await expect(page.locator("[data-run=running]")).toBeVisible();
  await expectNoCalls(target, "aeatSync.start");
});

test("an unread first progress snapshot retains recovery for an existing run", async ({
  page: target,
}) => {
  await target.goto("/scenarios.html?scenario=aeat-sync&latency=0&bar=off");
  await expect
    .poll(() => target.evaluate(() => Boolean(window.__scenarioAeatRun)))
    .toBe(true);
  await target.evaluate(() => {
    window.__scenarioAeatRun!.publish("running");
    window.__scenarioAeatRun!.failReads(true);
  });
  const page = await reach(target);
  await expect(
    button(notices(page), "desktop.aeat_sync.progress.reload"),
  ).toBeVisible();
  await expect(update(page)).toBeDisabled();
  await target.evaluate(() => window.__scenarioAeatRun!.failObservations(true));
  await button(notices(page), "desktop.aeat_sync.progress.reload").click();
  await target.evaluate(() => {
    window.__scenarioAeatRun!.failReads(false);
    window.__scenarioAeatRun!.failObservations(false);
  });
  await button(notices(page), "desktop.aeat_sync.progress.reload").click();
  await expect(page.locator("[data-run=running]")).toBeVisible();
  await target.evaluate(() => window.__scenarioAeatRun!.publish("stopped"));
  await expect(page.locator("[data-run=stopped]")).toBeVisible();
  await expectNoCalls(target, "aeatSync.start");
});

test("unread progress does not certify a cached completed run", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await bring(page);
  await expect(done(page)).toBeVisible();
  await target.evaluate(() => window.__scenarioAeatRun!.failReads(true));
  await expect(
    button(notices(page), "desktop.aeat_sync.progress.reload"),
  ).toBeVisible();
  await expect(page.locator("[data-run=unknown]")).toContainText(
    label("desktop.aeat_sync.progress.last_known"),
  );
  await expect(done(page)).toHaveCount(0);
  await expect(results(page)).toBeVisible();
  await expect(update(page)).toHaveCount(0);
  const retries = results(page).getByRole("button", { name: /try again/i });
  expect(await retries.count()).toBeGreaterThan(0);
  for (const retry of await retries.all()) await expect(retry).toBeDisabled();
  await target.evaluate(() => window.__scenarioAeatRun!.failReads(false));
  await expect(done(page)).toBeVisible();
  expect(await calls(target, "aeatSync.start")).toHaveLength(1);
});

test("an accepted update with unread progress keeps a recovery action", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-running");
  await expect(update(page)).toBeEnabled();
  await target.evaluate(() => window.__scenarioAeatRun!.failAfterStart());
  await bring(page);
  await expect(
    button(notices(page), "desktop.aeat_sync.progress.reload"),
  ).toBeVisible();
  await expect(update(page)).toHaveCount(0);
  await expect(done(page)).toHaveCount(0);
  expect(await calls(target, "aeatSync.start")).toHaveLength(1);
  await target.evaluate(() => window.__scenarioAeatRun!.failReads(false));
  await expect(page.locator("[data-run=running]")).toBeVisible();
  expect(await calls(target, "aeatSync.start")).toHaveLength(1);
});

// A host call follows the click that causes it by a few turns of the event
// loop, so "never called" is held across a short window instead of read once.
async function expectNoCalls(target: Page, prefix: string) {
  const seen = await target.evaluate(
    (start: string) =>
      new Promise<string[]>((resolve) => {
        const found = () =>
          (window.__scenarioHostCalls ?? []).filter((call: string) =>
            call.startsWith(start),
          );
        const until = Date.now() + 300;
        const look = () => {
          if (found().length > 0 || Date.now() >= until) resolve(found());
          else setTimeout(look, 25);
        };
        look();
      }),
    prefix,
  );
  expect(seen).toEqual([]);
}

test("the page names its seven areas and their states from what is served", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await expect(page.locator("[data-area]")).toHaveCount(AEAT_SYNC_AREAS.length);
  const states: Record<string, string> = {
    census: "current",
    filed: "possibly_stale",
    expedientes: "current",
    notifications: "possibly_stale",
    iva: "never_brought",
    borrador: "unavailable",
    identity: "current",
  };
  for (const [id, state] of Object.entries(states))
    await expect(area(page, id), id).toHaveAttribute("data-state", state);
  await expect(area(page, "iva")).toContainText(
    label("desktop.aeat_sync.state.never_brought"),
  );
  await expect(area(page, "borrador")).toContainText(
    label("desktop.aeat_sync.state.unavailable"),
  );
  await expect(
    area(page, "notifications").locator('li[data-read="false"]'),
  ).toHaveCount(6);
  await expect(area(page, "filed")).toContainText(
    label("desktop.aeat_sync.count.filed_differing", { count: 1 }),
  );
  await expect(area(page, "expedientes")).toContainText(
    label("desktop.aeat_sync.count.expediente_declarations", { count: 14 }),
  );
});

test("a read not offered for the sign-in method is shown as not available, never as a failure", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-documents");
  await bring(page);
  await expect(results(page)).toBeVisible();
  const identity = results(page).locator('[data-state="not_available"]', {
    hasText: label("desktop.aeat_sync.part.nif_iva"),
  });
  await expect(identity).toContainText(
    label("desktop.aeat_sync.results.reason.sign_in_method"),
  );
  await expect(
    results(page).locator('[data-state="not_available"]', {
      hasText: label("desktop.aeat_sync.part.wallet"),
    }),
  ).toContainText(label("desktop.aeat_sync.results.reason.no_period"));
  await expect(
    results(page).getByRole("button", {
      name: label("desktop.aeat_sync.results.retry_named", {
        name: label("desktop.aeat_sync.part.nif_iva"),
      }),
    }),
  ).toHaveCount(0);
  await expect(results(page)).toContainText(
    label("desktop.aeat_sync.results.register_count.other", { count: 14 }),
  );
  await expectNoCalls(target, "aeatSyncRun.retry");
});

test("a card carries its name, and only the actions that apply", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await expect(
    area(page, "census").getByRole("heading", {
      name: label("desktop.aeat_sync.area.census.name"),
    }),
  ).toBeVisible();
  // The Borrador is imported from a file, never updated from AEAT.
  const borrador = area(page, "borrador");
  await expect(
    borrador.getByRole("button", {
      name: label("desktop.aeat_sync.get_area", {
        area: label("desktop.aeat_sync.area.borrador.name"),
      }),
    }),
  ).toHaveCount(0);
  await expect(
    borrador.getByRole("button", {
      name: label("desktop.aeat_sync.borrador_guide.import.action"),
    }),
  ).toBeEnabled();
});

test("one action brings everything and each area can be updated on its own", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await bring(page);
  await expect
    .poll(() => calls(target, "aeatSync.start"))
    .toEqual([
      "aeatSync.start census,filed,expedientes,notifications,iva,identity",
    ]);
  await done(page).click();
  await button(area(page, "notifications"), "desktop.aeat_sync.get_area", {
    area: label("desktop.aeat_sync.area.notifications.name"),
  }).click();
  await expect(
    confirmation(page).getByRole("heading", {
      name: label("desktop.aeat_sync.get_from"),
    }),
  ).toBeVisible();
  await confirm(page);
  await expect
    .poll(() => calls(target, "aeatSync.start"))
    .toEqual([
      "aeatSync.start census,filed,expedientes,notifications,iva,identity",
      "aeatSync.start notifications",
    ]);
});

test("an update reaches the AEAT only once the person says so", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  for (const leave of ["cancel", "escape"] as const) {
    await update(page).click();
    await expect(confirmation(page)).toContainText(
      label("desktop.aeat_sync.confirm"),
    );
    if (leave === "escape") await target.keyboard.press("Escape");
    else
      await confirmation(page)
        .getByRole("button", {
          name: label("desktop.aeat_sync.before.cancel"),
          exact: true,
        })
        .first()
        .click();
    await expect(confirmation(page)).toHaveCount(0);
    await expectNoCalls(target, "aeatSync.start");
  }
  await expect(page.getByTestId("aeat-sync-checking")).toHaveCount(0);
});

test("nothing brought yet shows every area as never brought, not as empty", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-never");
  for (const id of AEAT_SYNC_AREAS)
    await expect(area(page, id), id).toHaveAttribute(
      "data-state",
      "never_brought",
    );
});

test("a status that cannot be read says so and offers another try", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-unavailable");
  await expect(notices(page).getByTestId("aeat-sync-error")).toContainText(
    label("desktop.aeat_sync.unavailable"),
  );
  await expect(page.locator("[data-area]")).toHaveCount(0);
  await expect(
    notices(page).getByRole("button", {
      name: label("desktop.aeat_sync.retry"),
    }),
  ).toBeVisible();
});

test("an update goes from the overview to its progress and then to its results", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await bring(page);
  // Nothing blocks, so the checks are only passed through.
  await expect(page.locator("[data-run=running]")).toBeVisible();
  await expect(results(page)).toBeVisible();
  await expect(done(page)).toBeVisible();
  // Every part came out in order, so the results speak alone.
  await expect(progress(page)).toHaveCount(0);
  await done(page).click();
  await expect(area(page, "census")).toHaveAttribute("data-state", "current");
  await expect(results(page)).toHaveCount(0);
});

test("a running update is shown again when the page is, and stops when asked", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-running");
  await bring(page);
  await expect(page.locator("[data-run=running]")).toBeVisible();
  // Another page, then back: the update is still in view.
  await target
    .locator(".rail")
    .getByRole("button", { name: label("desktop.profile.title"), exact: true })
    .click();
  await expect(target.locator(".user-profile-page")).toBeVisible();
  await expect(target.locator(".aeat-sync-page")).toHaveCount(0);
  const again = await reach(target);
  await expect(again.locator("[data-run=running]")).toBeVisible();
  await expect(update(again)).toHaveCount(0);
  await button(again, "desktop.aeat_sync.progress.stop").click();
  await expect(again.locator("[data-run=stopped]")).toBeVisible();
  expect(await calls(target, "aeatSyncRun.stop")).toHaveLength(1);
  // What was reached is in the results, and the parts not reached say so.
  await expect(results(again)).toBeVisible();
  await expect(progress(again).locator('[data-area="iva"]')).toContainText(
    label("desktop.aeat_sync.progress.not_started"),
  );
  await done(again).click();
  await expect(update(again)).toBeEnabled();
});

test("a missing secure browser is installed in the page and the update then goes on", async ({
  page: target,
}) => {
  await target.goto(
    "/scenarios.html?scenario=aeat-sync-browser&latency=0&bar=off",
  );
  // Setup not complete opens nothing on its own.
  await expect(target.locator("[data-setup-content]")).toHaveCount(0);
  const page = await reach(target);
  await bringToChecks(page);
  const card = target.getByTestId("aeat-sync-browser");
  await expect(card).toContainText(
    label("desktop.aeat_sync.before.browser_title"),
  );
  await expectNoCalls(target, "aeatSync.start");
  await button(card, "desktop.aeat_sync.before.browser_install").click();
  await card
    .getByRole("button", {
      name: label("desktop.setup.approve_size", { size: "180 MB" }),
    })
    .click();
  // The setup finishes on the scenario's cue; the update then goes by itself.
  for (let step = 0; step < 40; step += 1) {
    if ((await calls(target, "aeatSync.start")).length > 0) break;
    await target.evaluate(() => window.__scenarioSetup?.step("browser"));
    await target.waitForTimeout(50);
  }
  await expect
    .poll(() => calls(target, "aeatSync.start"))
    .toEqual([
      "aeatSync.start census,filed,expedientes,notifications,iva,identity",
    ]);
  await expect(results(page)).toBeVisible();
});

test("AEAT access that is not set up leads to the access editor", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-access");
  await bringToChecks(page);
  const card = target.getByTestId("aeat-sync-access");
  await expect(card).toBeVisible();
  await expectNoCalls(target, "aeatSync.start");
  await button(card, "desktop.aeat_sync.before.access_open").click();
  await expect(
    target.getByRole("dialog", {
      name: label("desktop.profile.action.aeat_access"),
      exact: true,
    }),
  ).toBeVisible();
});

test("leaving the checks asks nothing of the host", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-access");
  await bringToChecks(page);
  await button(
    target.getByTestId("aeat-sync-access"),
    "desktop.aeat_sync.before.not_now",
  ).click();
  await expect(area(page, "census")).toBeVisible();
  await expectNoCalls(target, "aeatSync.start");
});

test("signed out, the page says so and offers no update; signing in shows the overview", async ({
  page: target,
}) => {
  await seedLayout(target, { layout: { page: "aeat-sync" } });
  await target.goto("/scenarios.html?scenario=signed-out&latency=0&bar=off");
  const page = target.locator(".aeat-sync-page");
  await expect(target.locator(".pane-docs")).toContainText(
    label("desktop.home.signed_out"),
  );
  await expect(page).toHaveCount(0);
  await expect(update(target.locator("body"))).toHaveCount(0);
  await target.locator("#profile-password").fill("anything");
  await target
    .locator(".sign-in")
    .getByRole("button", { name: label("desktop.signin.submit"), exact: true })
    .click();
  await expect(page).toBeVisible();
  await expect(page.locator("[data-area]")).toHaveCount(AEAT_SYNC_AREAS.length);
  await expect(update(page)).toBeEnabled();
  await expectNoCalls(target, "aeatSync.start");
});

test("waiting for the phone shows the approval and carries the update on once approved", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-phone");
  await bringToChecks(page);
  const phone = target.getByTestId("aeat-sync-phone");
  await expect(phone).toContainText(
    label("desktop.aeat_sync.before.phone_title"),
  );
  await expect(phone).toContainText(
    label("desktop.aeat_sync.before.phone_body"),
  );
  await expect(button(phone, "desktop.aeat_sync.before.cancel")).toBeVisible();
  await expectNoCalls(target, "aeatSync.start");
  await target.evaluate(() => window.__scenarioAeatPhone?.approve());
  await expect
    .poll(() => calls(target, "aeatSync.start"))
    .toEqual([
      "aeatSync.start census,filed,expedientes,notifications,iva,identity",
    ]);
  await expect(phone).toHaveCount(0);
  await expect(results(page)).toBeVisible();
});

test("cancelling the wait for the phone returns to the overview and starts nothing", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-phone");
  await bringToChecks(page);
  const phone = target.getByTestId("aeat-sync-phone");
  await button(phone, "desktop.aeat_sync.before.cancel").click();
  await expect(phone).toHaveCount(0);
  await expect(update(page)).toBeEnabled();
  await expect(page.locator("[data-area]")).toHaveCount(AEAT_SYNC_AREAS.length);
  await expectNoCalls(target, "aeatSync.start");
  await expectNoCalls(target, "aeatSyncRun");
});

test("a browser that cannot be downloaded says why, offers another try and a way back, and starts nothing", async ({
  page: target,
}) => {
  await target.goto(
    "/scenarios.html?scenario=aeat-sync-browser-blocked&latency=0&bar=off",
  );
  // Setup not complete opens nothing on its own.
  await expect(target.locator("[data-setup-content]")).toHaveCount(0);
  const page = await reach(target);
  await bringToChecks(page);
  const card = target.getByTestId("aeat-sync-browser");
  await button(card, "desktop.aeat_sync.before.browser_install").click();
  await expect(card.getByRole("alert")).toHaveText(
    label("desktop.setup.failure.host_unreachable"),
  );
  await expect(
    card.getByRole("button", {
      name: label("desktop.setup.action.set_up"),
      exact: true,
    }),
  ).toBeEnabled();
  await expectNoCalls(target, "aeatSync.start");
  await button(card, "desktop.aeat_sync.before.not_now").click();
  await expect(card).toHaveCount(0);
  await expect(update(page)).toBeEnabled();
  await expectNoCalls(target, "aeatSync.start");
});

test("a session that times out pauses the update until the person signs in again", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-timeout");
  await bring(page);
  // The pause is a notice in the status pane; signing in again is in the
  // panel, which then goes on with the update.
  const paused = target.locator(".aeat-sync-paused");
  await expect(paused).toContainText(
    label("desktop.aeat_sync.progress.paused"),
  );
  await expect(page.locator("[data-run=paused]")).toBeVisible();
  await button(paused, "desktop.aeat_sync.before.ended_sign_in").click();
  const ended = confirmation(page).getByTestId("aeat-sync-ended");
  await expect(ended).toBeVisible();
  await expectNoCalls(target, "aeatSyncRun.resume");
  await button(ended, "desktop.aeat_sync.before.ended_sign_in").click();
  await expect.poll(() => calls(target, "aeatSyncRun.resume")).toHaveLength(1);
  await expect(done(page)).toBeVisible();
  await expect(confirmation(page)).toHaveCount(0);
  await expect(paused).toHaveCount(0);
});

test("parts that failed are shown and read again only when asked", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-partial");
  await bring(page);
  await expect(page.locator("[data-run=done]")).toContainText(
    label("desktop.aeat_sync.progress.done_problems"),
  );
  await expect(results(page)).toBeVisible();
  await expectNoCalls(target, "aeatSyncRun.retry");
  await button(progress(page), "desktop.aeat_sync.progress.try_again_for", {
    name: label("desktop.aeat_sync.area.identity.name"),
  }).click();
  await expect
    .poll(() => calls(target, "aeatSyncRun.retry"))
    .toEqual(["aeatSyncRun.retry identity 2 acknowledged=false"]);
});

test("a part whose outcome is unknown is read again only after the warning", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-unknown");
  await bring(page);
  const name = label("desktop.aeat_sync.area.notifications.name");
  await expect(
    progress(page).locator('[data-area="notifications"]'),
  ).toHaveAttribute("data-outcome", "unknown");
  const check = button(
    progress(page),
    "desktop.aeat_sync.progress.check_again_for",
    { name },
  );
  await check.click();
  await expect(notices(page)).toContainText(
    label("desktop.aeat_sync.progress.warn_unknown"),
  );
  await expectNoCalls(target, "aeatSyncRun.retry");
  // Cancelling the warning leaves it unread.
  await button(notices(page), "desktop.aeat_sync.progress.warn_cancel").click();
  await expectNoCalls(target, "aeatSyncRun.retry");
  await check.click();
  await button(
    notices(page),
    "desktop.aeat_sync.progress.warn_confirm",
  ).click();
  await expect
    .poll(() => calls(target, "aeatSyncRun.retry"))
    .toEqual(["aeatSyncRun.retry notifications 3 acknowledged=true"]);
});

test("in the results, an area whose outcome is unknown is read again only after the warning", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-unknown");
  await bring(page);
  const census = results(page).locator('[data-area="census"]');
  await expect(census).toHaveAttribute("data-outcome", "unknown");
  await button(census, "desktop.aeat_sync.results.retry").click();
  await expect(notices(page)).toContainText(
    label("desktop.aeat_sync.progress.warn_unknown"),
  );
  await expectNoCalls(target, "aeatSyncResults.retry");
  // Cancelling the warning leaves it unread.
  await button(notices(page), "desktop.aeat_sync.progress.warn_cancel").click();
  await expectNoCalls(target, "aeatSyncResults.retry");
  await button(census, "desktop.aeat_sync.results.retry").click();
  await button(
    notices(page),
    "desktop.aeat_sync.progress.warn_confirm",
  ).click();
  await expect
    .poll(() => calls(target, "aeatSyncResults.retry"))
    .toEqual(["aeatSyncResults.retry census all acknowledged=true"]);
});

test("an update that finds nothing new says so in its results", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-quiet");
  await bring(page);
  await expect(results(page)).toBeVisible();
  await expect(progress(page)).toHaveCount(0);
  await expect(results(page)).toContainText(
    label("desktop.aeat_sync.results.nothing_new"),
  );
  await expect(done(page)).toBeVisible();
});

test("the results lead on to the census review", async ({ page: target }) => {
  const page = await open(target, "aeat-sync");
  await bring(page);
  await expect(results(page)).toBeVisible();
  await button(
    area(page, "census"),
    "desktop.aeat_sync.results.census_review",
  ).click();
  await expect(target.locator(".user-profile-page")).toBeVisible();
});

test("the census review takes over the pull that is going on and starts no second", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-census-running");
  // The run's census item began the pull at the host; this window did not.
  await target.evaluate(() => window.__scenarioCenso!.begin());
  await bring(page);
  await expect(results(page)).toBeVisible();
  await button(
    area(page, "census"),
    "desktop.aeat_sync.results.census_review",
  ).click();
  const band = target.getByRole("region", {
    name: label("desktop.profile.censo.band"),
    exact: true,
  });
  await expect(target.locator(".user-profile-page")).toBeVisible();
  await expect(
    band.getByText(label("desktop.profile.censo.reading")),
  ).toBeVisible();
  expect(await target.evaluate(() => window.__scenarioCenso!.pulls())).toBe(1);
  const review = target.getByRole("dialog", {
    name: label("desktop.profile.censo.review_title"),
  });
  await expect(review).toHaveCount(0);
  // The person asked to review it: the review opens by itself once the pull
  // reaches it.
  await target.evaluate(() => window.__scenarioCenso!.reachReview());
  await expect(review).toBeVisible();
  expect(await target.evaluate(() => window.__scenarioCenso!.pulls())).toBe(1);
});

test("filed declarations are grouped with their record, what AEAT showed and the receipt apart", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await bring(page);
  await expect(results(page)).toBeVisible();
  const filed = results(page).locator('[data-area="filed"]');
  for (const [match, count] of [
    ["aeat_only", 4],
    ["differing", 1],
    ["local_only", 1],
    ["matched", 2],
  ] as const) {
    await expect(filed.locator(`[data-group="${match}"]`)).toContainText(
      label(`desktop.aeat_sync.results.filed.group.${match}`, { count }),
    );
    await expect(filed.locator(`[data-match="${match}"]`)).toHaveCount(count);
  }
  await expect(filed.locator('[data-match="differing"]')).toContainText(
    label("desktop.aeat_sync.results.filed.differs.status"),
  );
  await expect(filed.locator('[data-match="local_only"]')).toContainText(
    label("desktop.aeat_sync.results.filed.aeat.none"),
  );
  await expect(filed).toContainText(
    label("desktop.aeat_sync.results.filed.receipt.confirmed"),
  );
  await expect(filed).not.toContainText(
    label("desktop.aeat_sync.results.filed.empty"),
  );
});

test("a filed row offers the reads the host served and settles each in place", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await bring(page);
  const filed = results(page).locator('[data-area="filed"]');
  const differing = filed.locator('[data-match="differing"]');
  const name = label("desktop.aeat_sync.results.filed.title_period", {
    form: "130",
    period: "3T",
    year: DEMO_FILED_YEARS[0]!,
  });
  const action = (id: string) =>
    button(differing, "desktop.aeat_sync.results.filed.action.label", {
      action: label(`desktop.aeat_sync.results.filed.action.${id}`),
      name,
    });
  for (const id of ["recapture", "sources", "receipt"])
    await expect(action(id)).toBeVisible();
  // A local-only declaration was never shown by AEAT, so it has no receipt.
  await expect(
    filed.locator('[data-match="local_only"] [data-action="receipt"]'),
  ).toHaveCount(0);

  await action("recapture").click();
  await expect(differing.locator('[data-action="recapture"]')).toHaveAttribute(
    "data-state",
    "brought",
  );
  await expect(differing).toContainText(
    label("desktop.aeat_sync.results.filed.action.brought"),
  );

  // A receipt whose outcome is unknown is read again only after the warning.
  await action("receipt").click();
  const receipt = differing.locator('[data-action="receipt"]');
  await expect(receipt).toHaveAttribute("data-state", "unknown");
  await action("receipt").click();
  await expect(notices(page)).toContainText(
    label("desktop.aeat_sync.progress.warn_unknown"),
  );
  await button(
    notices(page),
    "desktop.aeat_sync.progress.warn_confirm",
  ).click();
  await expect(receipt).toHaveAttribute("data-state", "brought");
  await expect
    .poll(() => calls(target, "aeatSyncResults.rowAction"))
    .toEqual([
      "aeatSyncResults.rowAction row-2 recapture acknowledged=false",
      "aeatSyncResults.rowAction row-2 receipt acknowledged=false",
      "aeatSyncResults.rowAction row-2 receipt acknowledged=true",
    ]);
});

test("a notification shows its date and no sender", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await bring(page);
  const list = results(page).locator('[data-area="notifications"]');
  await expect(list).toContainText("Requerimiento de información");
  await expect(list).not.toContainText("Agencia Tributaria");
});

for (const outcome of ["failed", "unknown"] as const)
  test(`${outcome} empty results never claim confirmed absence`, async ({
    page: target,
  }) => {
    const page = await open(target, `aeat-sync-${outcome}-empty`);
    await bring(page);
    for (const id of ["filed", "notifications"]) {
      const result = area(results(page), id);
      await expect(result).toHaveAttribute("data-outcome", outcome);
      await expect(result).toContainText(
        label(`desktop.aeat_sync.results.${outcome}`),
      );
      await expect(result).not.toContainText(
        label(`desktop.aeat_sync.results.${id}.empty`),
      );
    }
  });

test("confirmed empty results retain their explicit empty messages", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-empty");
  await bring(page);
  await expect(area(results(page), "filed")).toContainText(
    label("desktop.aeat_sync.results.filed.empty"),
  );
  await expect(area(results(page), "notifications")).toContainText(
    label("desktop.aeat_sync.messages.empty"),
  );
});

for (const language of ["en", "es", "ca", "hu"])
  test(`a failed local results refresh retains rows and reloads locally in ${language}`, async ({
    page: target,
  }) => {
    await target.goto(
      `/scenarios.html?scenario=aeat-sync-refresh-failed&lang=${language}&latency=0&bar=off`,
    );
    const page = await reach(target, language);
    const localButton = (scope: Locator, key: string) =>
      scope.getByRole("button", {
        name: label(key, {}, language),
        exact: true,
      });
    await localButton(page, "desktop.aeat_sync.get").click();
    await confirm(page, language);
    const saved = results(page);
    const rows = area(saved, "filed").locator('[data-match="matched"]');
    await expect(rows).toHaveCount(2);
    await area(saved, "notifications")
      .getByRole("button", {
        name: label(
          "desktop.aeat_sync.results.retry_named",
          {
            name: label(
              "desktop.aeat_sync.area.notifications.name",
              {},
              language,
            ),
          },
          language,
        ),
        exact: true,
      })
      .click();
    const warning = notices(page)
      .getByRole("alert")
      .filter({
        hasText: label(
          "desktop.aeat_sync.results.refresh_failed",
          {},
          language,
        ),
      });
    await expect(warning).toBeVisible();
    await expect(rows).toHaveCount(2);
    const retried = await calls(target, "aeatSyncResults.retry");
    expect(retried).toHaveLength(1);
    await localButton(warning, "desktop.aeat_sync.results.reload").click();
    await expect(warning).toHaveCount(0);
    await expect(rows).toHaveCount(2);
    expect(await calls(target, "aeatSyncResults.retry")).toEqual(retried);
  });

for (const attempt of [
  { area: "notifications", part: "0", year: null },
  { area: "filed", part: "all", year: null },
  { area: "filed", part: "1", year: DEMO_FILED_YEARS[0]! },
])
  test(`an unknown ${attempt.area}/${attempt.part} retry requires acknowledgement even when saved results cannot reload`, async ({
    page: target,
  }) => {
    const page = await open(target, "aeat-sync-retry-unknown");
    await bring(page);
    const result = area(results(page), attempt.area);
    const name =
      attempt.year === null
        ? label(`desktop.aeat_sync.area.${attempt.area}.name`)
        : label("desktop.aeat_sync.results.part.year", { year: attempt.year });
    const retry = () =>
      button(result, "desktop.aeat_sync.results.retry_named", { name });
    await retry().click();
    await expect(notices(page)).toContainText(
      label("desktop.aeat_sync.results.refresh_failed"),
    );
    await expect(notices(page)).toContainText(
      label("desktop.aeat_sync.results.retry_unknown"),
    );
    await retry().click();
    await expect(notices(page)).toContainText(
      label("desktop.aeat_sync.progress.warn_unknown"),
    );
    expect(await calls(target, "aeatSyncResults.retry")).toEqual([
      `aeatSyncResults.retry ${attempt.area} ${attempt.part} acknowledged=false`,
    ]);
    await button(
      notices(page),
      "desktop.aeat_sync.progress.warn_cancel",
    ).click();
    await retry().click();
    await button(
      notices(page),
      "desktop.aeat_sync.progress.warn_confirm",
    ).click();
    await expect
      .poll(() => calls(target, "aeatSyncResults.retry"))
      .toEqual([
        `aeatSyncResults.retry ${attempt.area} ${attempt.part} acknowledged=false`,
        `aeatSyncResults.retry ${attempt.area} ${attempt.part} acknowledged=true`,
      ]);
  });

test("retrying another year does not clear the original year's acknowledgement requirement", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-retry-unknown");
  await bring(page);
  const filed = area(results(page), "filed");
  const year = (value: number) =>
    button(filed, "desktop.aeat_sync.results.retry_named", {
      name: label("desktop.aeat_sync.results.part.year", { year: value }),
    });
  const [latest, earlier] = DEMO_FILED_YEARS;
  await year(latest!).click();
  await expect(notices(page)).toContainText(
    label("desktop.aeat_sync.results.refresh_failed"),
  );
  await year(earlier!).click();
  await expect
    .poll(() => calls(target, "aeatSyncResults.retry"))
    .toHaveLength(2);
  await expect(notices(page)).not.toContainText(
    label("desktop.aeat_sync.results.refresh_failed"),
  );
  await year(latest!).click();
  await expect(notices(page)).toContainText(
    label("desktop.aeat_sync.progress.warn_unknown"),
  );
  expect(await calls(target, "aeatSyncResults.retry")).toEqual([
    "aeatSyncResults.retry filed 1 acknowledged=false",
    "aeatSyncResults.retry filed 2 acknowledged=false",
  ]);
});

test("acknowledging one year does not clear an uncertain whole-area retry", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-retry-unknown");
  await bring(page);
  const filed = area(results(page), "filed");
  await button(filed, "desktop.aeat_sync.results.retry_named", {
    name: label("desktop.aeat_sync.area.filed.name"),
  }).click();
  await expect(notices(page)).toContainText(
    label("desktop.aeat_sync.results.refresh_failed"),
  );
  await button(filed, "desktop.aeat_sync.results.retry_named", {
    name: label("desktop.aeat_sync.results.part.year", {
      year: DEMO_FILED_YEARS[0]!,
    }),
  }).click();
  await button(
    notices(page),
    "desktop.aeat_sync.progress.warn_confirm",
  ).click();
  await expect(notices(page)).not.toContainText(
    label("desktop.aeat_sync.results.refresh_failed"),
  );
  await button(filed, "desktop.aeat_sync.results.retry_named", {
    name: label("desktop.aeat_sync.results.part.year", {
      year: DEMO_FILED_YEARS[1]!,
    }),
  }).click();
  await expect(notices(page)).toContainText(
    label("desktop.aeat_sync.progress.warn_unknown"),
  );
  expect(await calls(target, "aeatSyncResults.retry")).toEqual([
    "aeatSyncResults.retry filed all acknowledged=false",
    "aeatSyncResults.retry filed 1 acknowledged=true",
  ]);
});

test("a pending result retry disables other retries without issuing another request", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-retry-pending");
  await bring(page);
  const saved = results(page);
  await button(area(saved, "filed"), "desktop.aeat_sync.results.retry_named", {
    name: label("desktop.aeat_sync.results.part.year", {
      year: DEMO_FILED_YEARS[0]!,
    }),
  }).click();
  const retryButtons = saved.getByRole("button", {
    name: new RegExp(label("desktop.aeat_sync.results.retry")),
  });
  for (const retry of await retryButtons.all())
    await expect(retry).toBeDisabled();
  await button(
    area(saved, "notifications"),
    "desktop.aeat_sync.results.retry_named",
    { name: label("desktop.aeat_sync.area.notifications.name") },
  ).dispatchEvent("click");
  expect(await calls(target, "aeatSyncResults.retry")).toEqual([
    "aeatSyncResults.retry filed 1 acknowledged=false",
  ]);
});

test("the Borrador import is for the year the person chooses", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await bring(page);
  const borrador = results(page).locator('[data-area="borrador"]');
  const year = borrador.getByRole("combobox", {
    name: label("desktop.aeat_sync.results.borrador.year"),
  });
  const [latest, chosen] = SERVED_BORRADOR_IMPORT_YEARS;
  await expect(year.locator("option")).toHaveText(
    SERVED_BORRADOR_IMPORT_YEARS.map(String),
  );
  await expect(year).toHaveValue(String(latest));
  await year.selectOption(String(chosen));
  await button(
    borrador,
    "desktop.aeat_sync.borrador_guide.import.action",
  ).click();
  await expect
    .poll(() => calls(target, "aeatSyncResults.importBorrador"))
    .toEqual([`aeatSyncResults.importBorrador ${chosen}`]);
});

// The guide never reaches AEAT itself: it hands the Renta page the host serves
// to the person's own browser, then imports the draft they saved there and
// shows the stored draft the import served.
test("the guide opens the served Renta page in the person's browser and shows the imported draft", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await bring(page);
  const borrador = results(page).locator('[data-area="borrador"]');
  await button(
    borrador,
    "desktop.aeat_sync.borrador_guide.open.action",
  ).click();
  await expect
    .poll(() => calls(target, "openExternal "))
    .toEqual([`openExternal ${SERVED_RENTA_PAGE}`]);
  await expect(
    notices(page)
      .getByRole("status")
      .filter({
        hasText: label("desktop.aeat_sync.borrador_guide.open.opened"),
      }),
  ).toBeVisible();
  const [latest] = SERVED_BORRADOR_IMPORT_YEARS;
  await button(
    borrador,
    "desktop.aeat_sync.borrador_guide.import.action",
  ).click();
  const snapshot = borrador.locator("[data-borrador-snapshot]");
  await expect(snapshot).toHaveAttribute("data-state", "active");
  await expect(snapshot).toContainText(
    label("desktop.aeat_sync.borrador_guide.snapshot.title", {
      year: latest!,
    }),
  );
  expect(await calls(target, "aeatSyncResults.importBorrador")).toEqual([
    `aeatSyncResults.importBorrador ${latest}`,
  ]);
});

// Each area is served as up to date or possibly out of date by the backend,
// by its own horizon; the page words and marks what it is served.
const HORIZONS = [
  ["notifications", 7],
  ["iva", 30],
  ["census", 90],
  ["filed", 90],
  ["identity", 90],
] as const;
const DAY = 24 * 60 * 60 * 1000;
const NOON = new Date(Date.UTC(fixtureYear, 9, 29, 12));

const dayOf = (days: number) =>
  new Intl.DateTimeFormat("en", { dateStyle: "medium" }).format(
    new Date(NOON.getTime() - days * DAY),
  );

// Either side of its horizon a card says only the day it was downloaded,
// with no warning: the served state is kept, never drawn as an alarm.
for (const [scenario, days, state] of [
  ["aeat-sync-inside-horizon", -1, "current"],
  ["aeat-sync-past-horizon", 1, "possibly_stale"],
] as const)
  test(`${scenario}: each area says the day it was downloaded a day ${days < 0 ? "inside" : "past"} its horizon`, async ({
    page: target,
  }) => {
    await target.clock.setFixedTime(NOON);
    const page = await open(target, scenario);
    for (const [id, horizon] of HORIZONS) {
      const card = area(page, id);
      await expect(card, id).toHaveAttribute("data-state", state);
      await expect(card, id).toContainText(
        label("desktop.aeat_sync.state.current", {
          date: dayOf(horizon + days),
        }),
      );
      await expect(card.locator('[data-icon="alert"]'), id).toHaveCount(0);
    }
  });

test("a cancel of the wait for the phone that fails says why and keeps the wait", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-phone");
  await bringToChecks(page);
  const phone = target.getByTestId("aeat-sync-phone");
  await target.evaluate(() =>
    window.__scenarioAeatPhone!.failNextCancel("host_unavailable"),
  );
  await button(phone, "desktop.aeat_sync.before.cancel").click();
  await expect(notices(page).getByRole("alert")).toHaveText(
    label("desktop.aeat_sync.before.cancel_failed", {
      code: "host_unavailable",
    }),
  );
  await expect(phone).toBeVisible();
});

// Before "Download" the person chooses what to download from what the host
// serves, everything chosen to begin with: the kinds of data as chips, the
// years as one From–to range, the modelos in one menu; Download everything
// is offered beside them and says first that it cannot be stopped.

const chip = (scope: Locator, name: string) =>
  scope.getByRole("button", { name, exact: true });
const areaName = (id: string) => label(`desktop.aeat_sync.area.${id}.name`);
const formName = (form: string) =>
  label("desktop.aeat_sync.choose.form", { form });
const yearFrom = (dialog: Locator) =>
  dialog.locator("select.aeat-sync-year-from");
const yearTo = (dialog: Locator) => dialog.locator("select.aeat-sync-year-to");
const formsMenu = (dialog: Locator) => dialog.locator(".aeat-sync-forms");
const formItem = (dialog: Locator, form: string) =>
  dialog
    .page()
    .getByRole("menuitemcheckbox", { name: formName(form), exact: true });
const oldestFirst = (years: readonly { key: string; year: number }[]) =>
  [...years].sort((a, b) => a.year - b.year);

test("the update offers every served area, year and modelo, all chosen to begin with", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  const scope = demoAeatSyncScope();
  const years = oldestFirst(scope.filed.years);
  await update(page).click();
  const dialog = confirmation(page);
  for (const id of scope.areas)
    await expect(chip(dialog, areaName(id))).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  await expect(yearFrom(dialog)).toHaveValue(String(years[0]!.year));
  await expect(yearTo(dialog)).toHaveValue(String(years.at(-1)!.year));
  await expect(formsMenu(dialog)).toHaveText(
    label("desktop.aeat_sync.choose.forms_all"),
  );
  await formsMenu(dialog).click();
  for (const form of scope.filed.forms)
    await expect(formItem(dialog, form.form)).toHaveAttribute(
      "aria-checked",
      "true",
    );
  await target.keyboard.press("Escape");
  // Filed declarations left out leave their years and modelos in place, held.
  await chip(dialog, areaName("filed")).click();
  await expect(yearFrom(dialog)).toBeDisabled();
  await expect(formsMenu(dialog)).toBeDisabled();
  await chip(dialog, areaName("filed")).click();
  await expect(yearFrom(dialog)).toBeEnabled();
  await expect(yearFrom(dialog)).toHaveValue(String(years[0]!.year));
});

test("a choice of years and modelos is sent as the keys the host served", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  const scope = demoAeatSyncScope();
  const from = oldestFirst(scope.filed.years)[1]!.year;
  await update(page).click();
  const dialog = confirmation(page);
  const [firstForm, ...forms] = scope.filed.forms;
  await yearFrom(dialog).selectOption(String(from));
  await formsMenu(dialog).click();
  await formItem(dialog, firstForm!.form).click();
  await target.keyboard.press("Escape");
  await chip(dialog, areaName("census")).click();
  await confirm(page);
  const asked = scope.areas.filter((id) => id !== "census").join(",");
  const years = scope.filed.years.filter((year) => year.year >= from);
  await expect
    .poll(() => calls(target, "aeatSync.start"))
    .toEqual([
      `aeatSync.start ${asked} years=${years.map((y) => y.key).join(",")} forms=${forms.map((f) => f.key).join(",")}`,
    ]);
});

test("an update with nothing chosen cannot start", async ({ page: target }) => {
  const page = await open(target, "aeat-sync");
  const scope = demoAeatSyncScope();
  await update(page).click();
  const dialog = confirmation(page);
  const start = dialog.getByRole("button", {
    name: label("desktop.aeat_sync.get"),
    exact: true,
  });
  await formsMenu(dialog).click();
  await target
    .getByRole("menuitem", {
      name: label("desktop.aeat_sync.choose.clear"),
      exact: true,
    })
    .click();
  await target.keyboard.press("Escape");
  await expect(start).toBeDisabled();
  await expect(dialog).toContainText(label("desktop.aeat_sync.choose.none"));
  await chip(dialog, areaName("filed")).click();
  await expect(start).toBeEnabled();
  for (const id of scope.areas.filter((id) => id !== "filed"))
    await chip(dialog, areaName(id)).click();
  await expect(start).toBeDisabled();
  await target.keyboard.press("Escape");
  await expectNoCalls(target, "aeatSync.start");
});

test("a census its check refuses never hides why an update cannot start", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync-running");
  await update(page).click();
  const dialog = confirmation(page);
  const start = dialog.getByRole("button", {
    name: label("desktop.aeat_sync.get"),
    exact: true,
  });
  await expect(dialog).toContainText(label("desktop.profile.censo.blocked"));
  await expect(chip(dialog, areaName("census"))).toBeDisabled();
  await expect(start).toBeEnabled();
  for (const [choice, said, able] of [
    ["clear", "desktop.aeat_sync.choose.none", false],
    ["all", "desktop.profile.censo.blocked", true],
  ] as const) {
    await formsMenu(dialog).click();
    await target
      .getByRole("menuitem", {
        name: label(`desktop.aeat_sync.choose.${choice}`),
        exact: true,
      })
      .click();
    await target.keyboard.press("Escape");
    await expect(dialog).toContainText(label(said));
    await expect(start).toBeEnabled({ enabled: able });
  }
});

test("the whole history in one step says it cannot be stopped, runs without a stop and ends partly", async ({
  page: target,
}) => {
  const page = await open(target, "aeat-sync");
  await update(page).click();
  const dialog = confirmation(page);
  await dialog.locator(".aeat-sync-whole").getByRole("switch").click();
  await expect(dialog).toContainText(label("desktop.aeat_sync.whole.confirm"));
  await expectNoCalls(target, "aeatSync.startWholeHistory");
  await button(dialog, "desktop.aeat_sync.get").click();
  await expect(dialog).toHaveCount(0);
  const running = page.locator("[data-run=running]");
  await expect(running).toContainText(
    label("desktop.aeat_sync.progress.no_stop_hint"),
  );
  await expect(button(running, "desktop.aeat_sync.progress.stop")).toHaveCount(
    0,
  );
  // The queue was not asked for: "aeatSync.start " names only its starts.
  expect(await calls(target, "aeatSync.start ")).toEqual([]);
  expect(await calls(target, "aeatSync.startWholeHistory")).toHaveLength(1);
  await expect(page.locator("[data-run=done]")).toContainText(
    label("desktop.aeat_sync.progress.done_problems"),
  );
  const part = progress(page).locator('[data-area="filed"]');
  await expect(part).toHaveAttribute("data-outcome", "partial");
  await expect(part).toContainText(
    label("desktop.aeat_sync.progress.outcome.partial"),
  );
  await expect(
    button(part, "desktop.aeat_sync.progress.try_again_for", {
      name: areaName("filed"),
    }),
  ).toBeVisible();
});
