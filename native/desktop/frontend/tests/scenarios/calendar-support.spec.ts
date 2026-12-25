import { expect, test, type Locator, type Page } from "@playwright/test";
import { seedLayout } from "../support/layout";
import { label } from "../support/strings";
import { startFromDocs, open } from "../support/scenarioShell";
import { homeNotices, openCalendar } from "../support/scenarioRail";
import { calendarReads, FIXTURE_DAY } from "../support/scenarioCalendar";
import { fixtureYear } from "../../src/dev/fixtureDates";
import {
  SUPPORT_OPEN,
  SUPPORT_PROJECTED,
} from "../../src/dev/fixtures/calendarSupport";

// Where the requested range sits in the filing-year envelope is the
// product's to say, and the page says it: every year is answered, and a
// range outside the declared span is projected from the nearest edition.

test.beforeEach(async ({ page: target }) => {
  await startFromDocs(target);
  await seedLayout(target);
  await target.clock.setFixedTime(FIXTURE_DAY);
});

const shown = async (target: Page, shape: string | null) => {
  await open(target, "signed-in", shape === null ? "" : `&calendar=${shape}`);
  await openCalendar(target);
  return target.getByRole("region", { name: label("desktop.calendar.title") });
};

const step = (page: Locator, by: "previous" | "next") =>
  page.getByRole("button", { name: label(`desktop.calendar.year_${by}`) });

const rows = (page: Locator) => page.locator(".calendar-months [data-entry]");

const year = (page: Locator) =>
  page.getByRole("group", { name: label("desktop.calendar.year") });

const words = {
  projectedNote: () =>
    label("desktop.calendar.support_projected", {
      horizon: SUPPORT_PROJECTED.horizon,
    }),
};

test("a supported read draws the calendar with no note", async ({
  page: target,
}) => {
  const page = await shown(target, "support_supported");
  await expect(page.locator(".calendar-months")).toBeVisible();
  expect(await rows(page).count()).toBeGreaterThan(0);
  await expect(homeNotices(target)).toHaveCount(1);
  await expect(target.locator("[data-calendar-support]")).toHaveCount(0);
  await expect(page.getByText(label("desktop.calendar.empty"))).toHaveCount(0);
});

test("a read that carries no support is drawn as supported", async ({
  page: target,
}) => {
  const page = await shown(target, null);
  await expect(page.locator(".calendar-months")).toBeVisible();
  expect(await rows(page).count()).toBeGreaterThan(0);
  await expect(homeNotices(target)).toHaveCount(1);
  await expect(target.locator("[data-calendar-support]")).toHaveCount(0);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(homeNotices(target).getByRole("alert")).toHaveCount(0);
  await expect(step(page, "previous")).toBeEnabled();
  await expect(step(page, "next")).toBeEnabled();
});

test("a projected read keeps its rows and says they are projected", async ({
  page: target,
}) => {
  const page = await shown(target, "support_projected");
  await expect(page.locator(".calendar-months")).toBeVisible();
  expect(await rows(page).count()).toBeGreaterThan(0);
  await expect(
    homeNotices(target).locator('[data-calendar-support="projected"]'),
  ).toHaveText(words.projectedNote());
  await expect(page.getByText(label("desktop.calendar.empty"))).toHaveCount(0);
});

test("every year can be asked for in both directions", async ({
  page: target,
}) => {
  const page = await shown(target, "support_supported");
  await expect(page.locator(".calendar-months")).toBeVisible();
  // Past the floor and past the horizon alike: no year is out of reach.
  const reach = fixtureYear - SUPPORT_OPEN.floor + 2;
  for (let count = 1; count <= reach; count++) {
    await expect(step(page, "previous")).toBeEnabled();
    await step(page, "previous").click();
    await expect.poll(calendarReads(target)).toBe(count + 1);
    await expect(year(page)).toContainText(String(fixtureYear - count));
  }
  for (let count = 1; count <= reach + 3; count++) {
    await expect(step(page, "next")).toBeEnabled();
    await step(page, "next").click();
    await expect.poll(calendarReads(target)).toBe(reach + count + 1);
    await expect(year(page)).toContainText(String(fixtureYear - reach + count));
  }
});
