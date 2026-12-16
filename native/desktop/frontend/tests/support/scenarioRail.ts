import { type Page } from "@playwright/test";
import { label } from "./strings";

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

export const calendarButton = (target: Page, locale = "en") =>
  target
    .getByRole("navigation", { name: label("desktop.rail.label", {}, locale) })
    .getByRole("button", { name: label("desktop.calendar.title", {}, locale) });

export const messagesButton = (target: Page) =>
  target
    .getByRole("navigation", { name: label("desktop.rail.label") })
    .getByRole("button", { name: label("desktop.rail.messages") });
