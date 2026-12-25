import { expect, test, type Page } from "@playwright/test";
import { homeNotices, openHomeTab } from "../support/scenarioRail";
import { label } from "../support/strings";

async function openCalendar(
  page: Page,
  scenario: string,
  extra = "",
  locale = "en",
) {
  await page.goto(
    `/scenarios.html?scenario=${scenario}&latency=0&lang=${locale}${extra}`,
  );
  await openHomeTab(page, "calendar", locale);
  return page.getByRole("region", {
    name: label("desktop.calendar.title", {}, locale),
  });
}

for (const locale of ["en", "es", "ca", "hu"]) {
  test(`calendar coverage retains each reason without asserting no obligations (${locale})`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 700, height: 900 });
    const calendar = await openCalendar(
      page,
      "signed-in",
      "&calendar=advice_only",
      locale,
    );
    const messages = [
      label(
        "desktop.calendar.coverage.applicable_window_missing",
        {
          modelos: new Intl.ListFormat(locale, { type: "conjunction" }).format([
            "123",
            "216",
          ]),
        },
        locale,
      ),
      label(
        "desktop.calendar.coverage.applicability_undetermined",
        { modelos: "347" },
        locale,
      ),
      label(
        "desktop.calendar.coverage.registry_unmodeled",
        { modelos: "720" },
        locale,
      ),
    ];
    // Too narrow a window to open the status pane by itself: its control
    // says the pane holds something, and opens it.
    const status = page.getByRole("button", {
      name: label("desktop.home.panes.status", {}, locale),
    });
    await expect(status.locator("[data-attention]")).toBeVisible();
    await status.click();
    const notices = homeNotices(page, locale);
    for (const message of messages) {
      expect(message).not.toContain("desktop.calendar.");
      await expect(notices.getByText(message, { exact: true })).toBeVisible();
    }
    const note = notices.getByRole("list").filter({ hasText: messages[0] });
    await expect(note.getByRole("listitem")).toHaveText(messages);
    expect(
      await note.evaluate(
        (element) => element.scrollWidth <= element.clientWidth,
      ),
    ).toBe(true);
    // Put away, it leaves the calendar as it was.
    await status.click();
    await expect(calendar).toContainText(
      label("desktop.calendar.coverage.no_dates", {}, locale),
    );
    await expect(calendar).not.toContainText(
      label("desktop.calendar.empty", {}, locale),
    );
  });
}

test("in a page too narrow for both, the status pane stands in for the calendar only while it is asked for", async ({
  page,
}) => {
  const calendar = await openCalendar(page, "signed-in", "&calendar=advice");
  const status = page.getByRole("button", {
    name: label("desktop.home.panes.status"),
  });
  const pane = page.getByRole("complementary", {
    name: label("desktop.home.panes.status"),
  });
  const home = page.locator(".home-page");
  // Shown by the person where there is room for both.
  await status.click();
  await expect(pane).toHaveCount(0);
  await status.click();
  await expect(pane).toBeVisible();
  await expect(calendar).toBeVisible();
  // The window narrows: the calendar keeps its place, and the control says
  // the pane holds something.
  await page.setViewportSize({ width: 700, height: 900 });
  await expect(pane).toHaveCount(0);
  await expect(calendar).toBeVisible();
  await expect(status).toHaveAttribute("aria-pressed", "false");
  await expect(status.locator("[data-attention]")).toBeVisible();
  // Asked for there, it has the whole width, and its words fit it.
  await status.click();
  await expect(pane).toBeVisible();
  await expect(calendar).toBeHidden();
  const [paneBox, homeBox] = [
    (await pane.boundingBox())!,
    (await home.boundingBox())!,
  ];
  expect(paneBox.width).toBeCloseTo(homeBox.width, 0);
  expect(
    await pane.evaluate(
      (element) => element.scrollWidth <= element.clientWidth,
    ),
  ).toBe(true);
  // The same control brings the calendar back.
  await status.click();
  await expect(pane).toHaveCount(0);
  await expect(calendar).toBeVisible();
});

test("coverage advice remains visible beside dated obligations", async ({
  page,
}) => {
  const calendar = await openCalendar(page, "signed-in", "&calendar=advice");
  await expect(homeNotices(page)).toContainText(
    label("desktop.calendar.coverage.registry_unmodeled", { modelos: "720" }),
  );
  await expect(calendar).not.toContainText(
    label("desktop.calendar.coverage.no_dates"),
  );
});

test("an empty calendar without advice adds no coverage note", async ({
  page,
}) => {
  const calendar = await openCalendar(page, "empty");
  await expect(calendar).toContainText(label("desktop.calendar.empty"));
  await expect(calendar).not.toContainText(
    label("desktop.calendar.coverage.no_dates"),
  );
  // The only list is the count of how the returns stand, which is the
  // declarations list's to say and is said over an empty range too: no
  // list of advice, there or in the status pane.
  await expect(calendar.locator(".calendar-standing")).toHaveCount(1);
  await expect(
    calendar
      .getByRole("list")
      .and(calendar.locator(":not(.calendar-standing)")),
  ).toHaveCount(0);
  await expect(homeNotices(page)).toHaveCount(1);
  await expect(homeNotices(page).getByRole("list")).toHaveCount(0);
});
