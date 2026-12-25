import { expect, test } from "@playwright/test";
import { paneWidth, seedLayout } from "../support/layout";
import { label } from "../support/strings";
import {
  startFromDocs,
  open,
  password,
  submit,
  calls,
} from "../support/scenarioShell";
import {
  calendarTab,
  homeNotices,
  messagesButton,
  openCalendar,
  openWithheldHome,
} from "../support/scenarioRail";
import { list } from "../support/scenarioModelo";
import { calendarReads, FIXTURE_DAY } from "../support/scenarioCalendar";
import { FIXTURE_CALENDAR } from "../../src/dev/fixtures/calendar";
import {
  fixtureDay,
  fixtureMonth,
  fixtureYear,
} from "../../src/dev/fixtureDates";

// When the filing calendar is read: on showing, after sign-out, past midnight, and when a read fails.

test.beforeEach(async ({ page: target }) => {
  await startFromDocs(target);
});

test("the filing calendar is a page of the first pane, read when it is shown", async ({
  page: target,
}) => {
  await seedLayout(target);
  await target.clock.setFixedTime(FIXTURE_DAY);
  await open(target, "signed-in");
  const pane = target.locator(".pane-docs");
  await expect(pane.locator(".docs-frame")).toBeVisible();
  // Nothing is read for a page nobody is looking at.
  expect(await calendarReads(target)()).toBe(0);
  // Beside another pane, the calendar has a pane's width.
  await paneWidth(target);
  await openCalendar(target);
  await expect(target.locator("#tab-docs")).toHaveText(
    label("desktop.home.title"),
  );
  await expect(calendarTab(target)).toHaveAttribute("aria-selected", "true");
  await expect(calendarTab(target)).toBeFocused();
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  // A pane shows one face of the calendar at a time, the months first; the
  // list is the other, and says where each obligation stands.
  await expect(page.locator(".calendar-months")).toBeVisible();
  await expect(page.locator(".calendar-list")).toHaveCount(0);
  await page
    .getByRole("radio", { name: label("desktop.calendar.view_list") })
    .click();
  await expect(page.locator(".calendar-months")).toHaveCount(0);
  const rows = page.locator(".calendar-list li[data-entry]");
  // The obligations, by month, each with the product's own reading. A
  // month in which something was only observed has its heading too, and the
  // current month has one on each side of today.
  const month = new Intl.DateTimeFormat("en", {
    month: "long",
    year: "numeric",
  });
  await expect(page.getByRole("heading", { level: 2 })).toHaveText(
    [
      [fixtureYear, 9],
      [fixtureYear + 1, 1],
      [fixtureYear + 1, 5],
      [fixtureYear, 9],
      [fixtureYear, 8],
      [fixtureYear, 6],
    ].map(([year, at]) => month.format(new Date(year!, at!, 1))),
  );
  await expect(rows).toHaveCount(9);
  await expect(rows.filter({ hasText: `${fixtureYear}-3T` })).toHaveCount(4);
  const late = page.locator(
    `.calendar-list li[data-entry="130:${fixtureYear}-2T"]`,
  );
  await expect(late.locator("[data-slot=badge]")).toHaveText(
    FIXTURE_CALENDAR.entries.find(
      (entry) => entry.modelo === "130" && entry.period === `${fixtureYear}-2T`,
    )!.filing_status_words,
  );
  // How the returns stand is the declarations list's to say, in its words,
  // the pressing ones first, never a count of the months on screen.
  const served = list();
  const standing = [
    served.overdue_count_words,
    served.due_count_words,
    served.undetermined_count_words,
  ].filter((words): words is string => words !== null);
  expect(standing.length).toBeGreaterThan(0);
  await expect(page.locator(".calendar-standing [data-slot=badge]")).toHaveText(
    standing,
  );
  // How far each is: lateness in the product's own days, a near date in
  // days, a far one in months.
  const said = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  await expect(late).toContainText(said.format(-78, "day"));
  await expect(
    rows.filter({ hasText: `${fixtureYear}-3T` }).last(),
  ).toContainText(said.format(14, "day"));
  await expect(rows.filter({ hasText: `${fixtureYear}-4T` })).toContainText(
    said.format(3, "month"),
  );
  // The standing is a list of readings, each with its count.
  await expect(page.locator("ul.calendar-standing > li")).toHaveCount(
    standing.length,
  );
  // Read aloud, each obligation says its whole date, not a day and a
  // weekday that only the heading above makes a date.
  await expect(late.locator("time .sr-only")).toHaveText(
    new Intl.DateTimeFormat("en", { dateStyle: "full" }).format(
      new Date(fixtureYear, 6, 20),
    ),
  );
  await expect(late.locator("time [aria-hidden=true]")).toHaveCount(2);
  // Where the calendar stands is marked once, in the language's word for
  // today: what is ahead follows it, and what is behind comes after, under a
  // line of its own.
  const mark = page.locator(".calendar-today");
  await expect(mark).toHaveCount(1);
  await expect(mark).toHaveAccessibleName(
    new RegExp(`^${said.format(0, "day")} · `, "i"),
  );
  expect(
    await page.evaluate((element) => {
      const order = [
        ...element.querySelectorAll(
          ".calendar-today, .calendar-past, li[data-entry]",
        ),
      ];
      const at = order.findIndex((node) =>
        node.classList.contains("calendar-past"),
      );
      const dates = (nodes: Element[]) =>
        nodes.map((node) => node.querySelector("time")?.dateTime ?? "");
      return {
        marked: order[0]?.classList.contains("calendar-today"),
        ahead: dates(order.slice(1, at)),
        behind: dates(order.slice(at + 1)),
      };
    }),
  ).toEqual({
    marked: true,
    behind: [fixtureDay(7, 20), fixtureDay(7, 20)],
    ahead: [
      fixtureDay(10, 20),
      fixtureDay(10, 20),
      fixtureDay(10, 20),
      fixtureDay(10, 20),
      fixtureDay(2, 1, 1),
      fixtureDay(2, 1, 1),
      fixtureDay(6, 30, 1),
    ],
  });
  // The list opens on that mark, not on the oldest thing in the range.
  await expect(mark).toBeInViewport();
  // What was observed stands in its month, apart from what is due: two
  // filings and a message, the latest first, each with its day and the
  // product's sentence.
  const observed = page.getByRole("list", {
    name: label("desktop.calendar.observed"),
  });
  await expect(observed).toHaveCount(3);
  await expect(observed.locator("li")).toHaveText([
    new RegExp(
      `^Oct 2 · ${label("desktop.calendar.event.filing")} · Modelo 111 ${fixtureYear}-3T filed$`,
    ),
    new RegExp(`^Sep 3 · ${label("desktop.calendar.event.message")} · `),
    new RegExp(
      `^Jul 17 · ${label("desktop.calendar.event.filing")} · Modelo 303 ${fixtureYear}-2T filed$`,
    ),
  ]);
  // What could not be determined is said, not left out: in Home's status
  // pane, whose control is marked while a narrow page keeps it hidden.
  const status = target.locator('.home-page [data-pane-toggle="details"]');
  await expect(status).toHaveAttribute("aria-pressed", "false");
  await expect(status.locator("[data-attention]")).toBeVisible();
  await status.click();
  await expect(homeNotices(target)).toContainText("347");
  await expect.poll(calendarReads(target)).toBe(1);
  // A whole year is asked for, in whole months.
  const asked = await target.evaluate(() =>
    (
      window as unknown as { __scenarioHostCalls: string[] }
    ).__scenarioHostCalls.find((made) => made.startsWith("filingCalendar ")),
  );
  const expected = await target.evaluate(() => {
    const iso = (day: Date) =>
      [
        day.getFullYear(),
        String(day.getMonth() + 1).padStart(2, "0"),
        String(day.getDate()).padStart(2, "0"),
      ].join("-");
    const today = new Date();
    // From the first day three months back to the last day eight ahead.
    return `filingCalendar ${iso(
      new Date(today.getFullYear(), today.getMonth() - 3, 1),
    )} ${iso(new Date(today.getFullYear(), today.getMonth() + 9, 0))}`;
  });
  expect(asked).toBe(expected);
  // No row offers a way to a place the window cannot reach.
  await expect(
    page.getByRole("button", { name: label("desktop.calendar.open_tui") }),
  ).toHaveCount(0);
});

test("a calendar read again after a sign-out opens on the current month, as the first did", async ({
  page: target,
}) => {
  await target.setViewportSize({ width: 1280, height: 640 });
  await open(target, "signed-in");
  await openCalendar(target);
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  const october = page.locator(
    `.calendar-month[data-month="${fixtureMonth(10)}"] h2`,
  );
  await expect(october).toBeInViewport();
  const first = await page
    .locator(".calendar-scroll")
    .evaluate((element) => element.scrollTop);
  expect(first).toBeGreaterThan(100);
  // Something is chosen, and then the profile is signed out.
  const chosen = page
    // The part that says the deadline, where it closes, is what is pressed.
    .locator(
      `.calendar-bar[data-entry="303:${fixtureYear}-3T"]:not([tabindex="-1"])`,
    );
  await chosen.click();
  await expect(chosen).toHaveAttribute("aria-pressed", "true");
  // Signed out from the page, and in again from it.
  await target.keyboard.press("ControlOrMeta+k");
  await target
    .locator(".palette")
    .getByRole("combobox", { name: label("desktop.palette.label") })
    .fill(label("desktop.account.sign_out"));
  await target.keyboard.press("Enter");
  const home = target.getByRole("region", {
    name: label("desktop.home.title"),
    exact: true,
  });
  await expect(home).toContainText(label("desktop.home.signed_out"));
  await expect(calendarTab(target)).toHaveCount(0);
  await home
    .getByRole("button", { name: label("desktop.signin.submit"), exact: true })
    .click();
  await password(target).fill("demo");
  await submit(target).click();
  await expect(october).toBeInViewport();
  expect(
    await page
      .locator(".calendar-scroll")
      .evaluate((element) => element.scrollTop),
  ).toBe(first);
  // Nothing made of the page before is carried into the new sign-in.
  await expect(chosen).toHaveAttribute("aria-pressed", "false");
  await expect(page.locator("[data-selected]")).toHaveCount(0);
});

test("a calendar left on screen past midnight is read again for the new day", async ({
  page: target,
}) => {
  await target.clock.install({ time: new Date(fixtureYear, 9, 6, 23, 59, 40) });
  await open(target, "signed-in");
  // Beside another pane, the calendar has a pane's width.
  await paneWidth(target);
  await openCalendar(target);
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  await page
    .getByRole("radio", { name: label("desktop.calendar.view_list") })
    .click();
  const mark = page.locator(".calendar-today");
  const said = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  await expect(mark).toHaveAccessibleName(
    new RegExp(`^${said.format(0, "day")} · `, "i"),
  );
  await expect.poll(calendarReads(target)).toBe(1);
  // Every distance on the page is counted from the day it was read: at
  // midnight it is asked for again, without anyone touching it.
  await target.clock.fastForward("01:00");
  await expect.poll(calendarReads(target)).toBe(2);
  // The fixture still answers for the sixth, which is no longer today.
  await expect(mark).toHaveAccessibleName(
    new Intl.DateTimeFormat("en", { dateStyle: "medium" }).format(FIXTURE_DAY),
  );
  // Put away, nothing is read at the next midnight for a page nobody sees.
  await target.locator('[data-rail="docs"]').click();
  await target.clock.fastForward("24:00:00");
  await target.clock.runFor(1000);
  expect(await calendarReads(target)()).toBe(2);
});

test("the calendar is not read again for being put away and brought back", async ({
  page: target,
}) => {
  await target.clock.install();
  await open(target, "signed-in");
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  for (let round = 0; round < 3; round++) {
    await openCalendar(target);
    await expect(page.getByRole("listitem").first()).toBeVisible();
    await target.locator('[data-rail="docs"]').click();
    await expect(page).toHaveCount(0);
  }
  expect(await calendarReads(target)()).toBe(1);
  // Refresh always asks.
  await openCalendar(target);
  await page
    .getByRole("button", { name: label("desktop.calendar.refresh") })
    .click();
  await expect.poll(calendarReads(target)).toBe(2);
  await target.locator('[data-rail="docs"]').click();
  // Shown anew after a while, it is read again.
  await target.clock.runFor(31_000);
  await openCalendar(target);
  await expect.poll(calendarReads(target)).toBe(3);
  await expect(page.getByRole("listitem").first()).toBeVisible();
});

test("Home asks for a sign-in, then the calendar reads; a sign-out drops what was read", async ({
  page: target,
}) => {
  await open(target, "signed-out");
  await expect(target.locator(".sign-in")).toBeVisible();
  await target.keyboard.press("Escape");
  const home = await openWithheldHome(target);
  await expect(home).toContainText(label("desktop.home.signed_out"));
  expect(await calendarReads(target)()).toBe(0);
  await home
    .getByRole("button", { name: label("desktop.signin.submit"), exact: true })
    .click();
  await password(target).fill("demo");
  await submit(target).click();
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  await expect(page.getByRole("listitem").first()).toBeVisible();
  await expect.poll(calendarReads(target)).toBe(1);
  // Signed out again, nothing of the profile stays on screen.
  await target
    .getByRole("button", { name: label("desktop.titlebar.profile_menu") })
    .click();
  await target
    .locator(".account-menu")
    .getByRole("menuitem", {
      name: label("desktop.account.sign_out"),
      exact: true,
    })
    .click();
  await expect(home).toContainText(label("desktop.home.signed_out"));
  await expect(calendarTab(target)).toHaveCount(0);
  await expect(home.getByRole("listitem")).toHaveCount(0);
});

test("views-refused: a read that fails is said, never drawn as an empty calendar", async ({
  page: target,
}) => {
  await open(target, "views-refused");
  await openCalendar(target);
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  // Why is said in Home's status pane, beside the calendar.
  const alert = homeNotices(target).getByRole("alert");
  await expect(alert).toContainText(label("desktop.calendar.failed"));
  await expect(alert).not.toContainText("timed_out");
  await expect(page).not.toContainText(label("desktop.calendar.empty"));
  await expect.poll(calendarReads(target)).toBe(1);
  const again = page.getByRole("button", {
    name: label("desktop.calendar.refresh"),
  });
  // Marked, so the same elements can be told from new ones afterwards.
  await alert.evaluate((node) => {
    node.setAttribute("data-heard", "");
  });
  await again.evaluate((node) => node.setAttribute("data-kept", ""));
  // Both refusals so far, the calendar's and the messages', are on
  // screen, so the status read each asked for has been made.
  await expect(messagesButton(target).locator("[data-pin=failed]")).toHaveCount(
    1,
  );
  const statusReads = await calls(target, "signInStatus")();
  await again.focus();
  await target.keyboard.press("Enter");
  await expect.poll(calendarReads(target)).toBe(2);
  await expect(alert).toContainText(label("desktop.calendar.failed"));
  await expect(alert).not.toContainText("timed_out");
  // The button that asked is the same one, and still holds the keyboard.
  await expect(again).toBeFocused();
  await expect(again).toHaveAttribute("data-kept", "");
  // The failure is said by a new alert, so it is heard a second time.
  await expect(alert).not.toHaveAttribute("data-heard");
  // This refusal has the account looked at again: one more status read.
  await expect.poll(calls(target, "signInStatus")).toBe(statusReads + 1);
});

test("unsupported: where sign-in is the TUI's, the calendar is asked for and shown", async ({
  page: target,
}) => {
  await open(target, "unsupported");
  await openCalendar(target);
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  await expect(page.getByRole("listitem").first()).toBeVisible();
  await expect(page).not.toContainText(label("desktop.calendar.signed_out"));
});

test("empty: a calendar with nothing due says so", async ({ page: target }) => {
  await open(target, "empty");
  await openCalendar(target);
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  await expect(page).toContainText(label("desktop.calendar.empty"));
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("no-views: a host that offers no profile views shows no way into one", async ({
  page: target,
}) => {
  await open(target, "no-views");
  await expect(target.locator('[data-rail="home"]')).toHaveCount(0);
  await expect(messagesButton(target)).toHaveCount(0);
  await target
    .getByRole("button", { name: label("desktop.rail.search") })
    .click();
  const palette = target.locator(".palette");
  for (const key of ["desktop.calendar.title", "desktop.rail.messages"]) {
    await palette
      .getByRole("combobox", { name: label("desktop.palette.label") })
      .fill(label(key));
    await expect(
      palette.locator(".palette-title").filter({ hasText: label(key) }),
    ).toHaveCount(0);
  }
  expect(await calls(target, "notifications")()).toBe(0);
});

test("a calendar shown again after a failed read says the new failure once", async ({
  page: target,
}) => {
  await open(target, "views-refused");
  await openCalendar(target);
  const page = target.getByRole("region", {
    name: label("desktop.calendar.title"),
  });
  // Why is said in Home's status pane, beside the calendar.
  const alert = homeNotices(target).getByRole("alert");
  await expect(alert).toBeVisible();
  await target.locator('[data-rail="docs"]').click();
  await expect(page).toHaveCount(0);
  // Every alert of the calendar's failure put into the document from here on
  // is counted; Home says its own failure apart.
  await target.evaluate((failure) => {
    const counted = window as unknown as { alerts: number };
    counted.alerts = 0;
    new MutationObserver((changes) => {
      for (const change of changes)
        for (const node of change.addedNodes)
          if (node instanceof Element)
            counted.alerts += [
              node,
              ...node.querySelectorAll("[role=alert]"),
            ].filter(
              (said) =>
                said.matches("[role=alert]") && said.textContent === failure,
            ).length;
    }).observe(document.body, { childList: true, subtree: true });
  }, label("desktop.calendar.failed"));
  await openCalendar(target);
  await expect(alert).toBeVisible();
  await expect.poll(calendarReads(target)).toBe(2);
  expect(
    await target.evaluate(
      () => (window as unknown as { alerts: number }).alerts,
    ),
  ).toBe(1);
});

test("signed out, Home offers sign-in and does not read the account again or send the person to the TUI", async ({
  page: target,
}) => {
  await open(target, "signed-out");
  await target.keyboard.press("Escape");
  await expect(target.locator(".sign-in")).toHaveCount(0);
  const before = await calls(target, "signInStatus")();
  const home = await openWithheldHome(target);
  await expect(home).toContainText(label("desktop.account.signed_out"));
  await expect(home.getByRole("button", { name: /TUI/ })).toHaveCount(0);
  // The account is known to be signed out: opening the page does not ask
  // again, and nothing of the profile is read.
  await target.waitForTimeout(600);
  expect(await calls(target, "signInStatus")()).toBe(before);
  expect(await calendarReads(target)()).toBe(0);
  await home
    .getByRole("button", { name: label("desktop.signin.submit"), exact: true })
    .click();
  await expect(password(target)).toBeFocused();
});
