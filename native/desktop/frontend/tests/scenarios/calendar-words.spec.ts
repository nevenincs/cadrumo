import { expect, test } from "@playwright/test";
import { paneWidth } from "../support/layout";
import { label } from "../support/strings";
import { startFromDocs, open } from "../support/scenarioShell";
import { list } from "../support/scenarioModelo";
import { FIXTURE_DAY, showCalendar } from "../support/scenarioCalendar";
import { fixtureMonth, fixtureYear } from "../../src/dev/fixtureDates";
import { FIXTURE_CALENDAR } from "../../src/dev/fixtures/calendar";

// What the calendar says: every window drawn with its name and a key to its
// colours, one served filing status per obligation, and counts that say what
// they count.

test.beforeEach(async ({ page: target }) => {
  await startFromDocs(target);
  await target.clock.setFixedTime(FIXTURE_DAY);
  await open(target, "signed-in");
  // Beside another pane, the calendar has a pane's width.
  await paneWidth(target);
  await showCalendar(target);
});

const page = (target: import("@playwright/test").Page) =>
  target.getByRole("region", { name: label("desktop.calendar.title") });

test("every window drawn in a month carries its name, and each week draws it once", async ({
  page: target,
}) => {
  // January, where the fourth quarter's 303 and the annual 390 are open
  // over the same weeks and close in the same week.
  const january = page(target).locator(
    `.calendar-month[data-month="${fixtureMonth(1, 1)}"]`,
  );
  await january.scrollIntoViewIfNeeded();
  const bars = january.locator(".calendar-bar");
  expect(await bars.count()).toBeGreaterThan(2);
  for (const bar of await bars.all()) {
    const key = (await bar.getAttribute("data-entry"))!;
    const entry = FIXTURE_CALENDAR.entries.find(
      (served) => `${served.modelo}:${served.period}` === key,
    )!;
    // Its Modelo is seen in every week it crosses, and the whole window,
    // with its period, is said to the pointer.
    await expect(
      bar.getByText(entry.modelo, { exact: true }),
      key,
    ).toBeVisible();
    await expect(bar, key).toHaveAttribute(
      "title",
      new RegExp(
        `^${label("desktop.calendar.modelo", { modelo: entry.modelo })} ${entry.period_words}, `,
      ),
    );
  }
  // Two windows over the same weeks are two bars in each week, never one
  // window drawn twice.
  const weeks = await january
    .locator(".calendar-bar")
    .evaluateAll((drawn) =>
      [...new Set(drawn.map((bar) => bar.parentElement))].map((week) =>
        [...week!.querySelectorAll(".calendar-bar")].map(
          (bar) => bar.getAttribute("data-entry") ?? "",
        ),
      ),
    );
  expect(weeks.length).toBeGreaterThan(1);
  for (const keys of weeks) expect(new Set(keys).size).toBe(keys.length);
  for (const keys of weeks)
    expect([...keys].sort()).toEqual([
      `303:${fixtureYear}-4T`,
      `390:${fixtureYear}`,
    ]);
});

test("the colours of the windows are named in a key", async ({
  page: target,
}) => {
  const key = page(target).locator(".calendar-legend");
  await expect(key).toHaveAccessibleName(label("desktop.calendar.legend"));
  // Each reading the windows are drawn in, and only those, named.
  const drawn = new Set(
    FIXTURE_CALENDAR.entries.map((entry) => entry.user_state),
  );
  const named = (["late", "due", "unknown", "filed"] as const).filter((state) =>
    drawn.has(state),
  );
  await expect(key.getByRole("listitem")).toHaveText(
    named.map((state) => label(`desktop.calendar.state.${state}`)),
  );
});

test("an obligation's filing status is the product's own words, said once", async ({
  page: target,
}) => {
  await page(target)
    .getByRole("radio", { name: label("desktop.calendar.view_list") })
    .click();
  // The second quarter's 130: recorded here as filed, nothing seen from the
  // agency. Its one status says both, in the words the product served.
  const served = FIXTURE_CALENDAR.entries.find(
    (entry) => entry.modelo === "130" && entry.period === `${fixtureYear}-2T`,
  )!;
  const row = page(target).locator(
    `.calendar-list li[data-entry="130:${fixtureYear}-2T"]`,
  );
  await expect(row.locator("[data-slot=badge]")).toHaveText(
    served.filing_status_words,
  );
  await expect(row.locator("[data-slot=badge]")).toHaveAttribute(
    "lang",
    served.filing_status_words_language,
  );
  // No second reading of the local record or the agency's evidence beside it.
  const text = (await row.textContent()) ?? "";
  expect(text.split(served.filing_status_words).length - 1).toBe(1);
  await expect(row).not.toContainText(label("desktop.calendar.state.late"));
  await expect(row).not.toContainText(label("desktop.calendar.state.filed"));
});

test("the count of modelos not known to apply says what would settle them", async ({
  page: target,
}) => {
  const words = list().undetermined_count_words;
  expect(words).not.toBeNull();
  const count = page(target).locator(
    '.calendar-standing [data-standing="unknown"]',
  );
  await expect(count.locator("[data-slot=badge]")).toHaveText(words!);
  await expect(count.locator("[data-slot=badge]")).toHaveAttribute(
    "title",
    label("desktop.calendar.standing_undetermined"),
  );
  // Read aloud too, not only to the pointer.
  await expect(count).toContainText(
    label("desktop.calendar.standing_undetermined"),
  );
});
