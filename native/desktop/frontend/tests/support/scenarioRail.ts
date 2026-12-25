import { expect, type Page } from "@playwright/test";
import { label } from "./strings";

/** Opens Home while the account withholds it. There are no tabs then: what
 * Home shows is its account of why, and the ways on. */
export async function openWithheldHome(target: Page, locale = "en") {
  await target.locator('[data-rail="home"]').click();
  const home = target.getByRole("region", {
    name: label("desktop.home.title", {}, locale),
    exact: true,
  });
  await expect(home).toBeVisible();
  await expect(calendarTab(target, locale)).toHaveCount(0);
  return home;
}

export const calendarTab = (target: Page, locale = "en") =>
  target.getByRole("tab", {
    name: label("desktop.home.tabs.calendar", {}, locale),
    exact: true,
  });

/** Opens Home from the rail and shows one of its tabs, the one way to the
 * filing calendar and to the AEAT sync. */
export async function openHomeTab(
  target: Page,
  tab: "calendar" | "aeat_sync",
  locale = "en",
) {
  await target.locator('[data-rail="home"]').click();
  await target
    .getByRole("tab", {
      name: label(`desktop.home.tabs.${tab}`, {}, locale),
      exact: true,
    })
    .click();
}

export const openCalendar = (target: Page, locale = "en") =>
  openHomeTab(target, "calendar", locale);

/** What Home has to say about its state: the notices of the tab shown, in the
 * status pane beside it. */
export const homeNotices = (target: Page, locale = "en") =>
  target
    .getByRole("complementary", {
      name: label("desktop.home.panes.status", {}, locale),
    })
    .locator("[data-side-pane-notices]");

export const messagesButton = (target: Page) =>
  target
    .getByRole("navigation", { name: label("desktop.rail.label") })
    .getByRole("button", { name: label("desktop.rail.messages") });
