import type { IconName } from "@/components/ui/icon";
import type { OverviewPeriodState } from "@/shell/calendarContract";
import type { FilingCalendarServed } from "@/shell/calendarContract";

export const STATE_TONE: Record<
  OverviewPeriodState,
  "neutral" | "danger" | "success" | "warning"
> = { due: "neutral", late: "danger", filed: "success", unknown: "warning" };

/**
 * How what was observed is marked on its day: a filing made is a filled
 * mark and a message a hollow one, told apart by shape, with or without
 * colour.
 */
export const EVENT_MARK: Record<
  FilingCalendarServed["events"][number]["event_type"],
  string
> = {
  filing: "bg-success forced-colors:bg-[CanvasText]",
  message: "border-(length:--mark-edge) border-muted-foreground",
};

/**
 * The mark each of the product's readings of an obligation carries wherever
 * it is drawn, so that it is never told by colour alone. What is simply due
 * carries none: it is the reading the others are set against.
 */
export const STATE_MARK: Record<OverviewPeriodState, IconName | null> = {
  due: null,
  late: "alert",
  filed: "check",
  unknown: "info",
};

/** The readings in the order the legend names them: what needs the person
 * first. */
export const STATE_ORDER: readonly OverviewPeriodState[] = [
  "late",
  "due",
  "unknown",
  "filed",
];
