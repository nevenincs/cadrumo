import type { FilingCalendarServed } from "../../shell/calendarContract";
import type { listedMonths } from "../../shell/calendarEntries";

type Listed = ReturnType<typeof listedMonths>[number];

/** One month of the list, in one of its two parts. */
export type AgendaMonth = {
  key: string;
  title: string;
  entries: FilingCalendarServed["entries"][number][];
  events: FilingCalendarServed["events"][number][];
};

/**
 * The list's months as an agenda: what is ahead of the day the product
 * evaluated first, in the order it falls due, and then the rest, the most
 * recent first. Obligations part where the product serves them as ahead,
 * as the months already part them around the mark for today; what was
 * observed parts by its day, since nothing observed is ahead of it.
 */
export function agendaOf(
  months: readonly Listed[],
  turning: string | null,
  today: string,
): { ahead: AgendaMonth[]; past: AgendaMonth[] } {
  const ahead: AgendaMonth[] = [];
  const past: AgendaMonth[] = [];
  for (const [key, month] of months) {
    const split =
      turning === null || key < turning
        ? month.entries.length
        : key === turning
          ? month.behind
          : 0;
    const later = {
      key,
      title: month.title,
      entries: month.entries.slice(split),
      events: month.events.filter((event) => event.event_date > today),
    };
    const earlier = {
      key,
      title: month.title,
      entries: month.entries.slice(0, split).reverse(),
      events: month.events
        .filter((event) => event.event_date <= today)
        .reverse(),
    };
    if (later.entries.length + later.events.length > 0) ahead.push(later);
    if (earlier.entries.length + earlier.events.length > 0) past.push(earlier);
  }
  return { ahead, past: past.reverse() };
}
