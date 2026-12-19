import { memo } from "react";
import { Badge } from "@/components/ui/badge";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import { deadlineDistance } from "@/shell/calendar";
import { facts, labelled } from "@/shell/compose";
import { isoDay as day } from "@/shared/dates";
import { dateFormats } from "@/shared/dateFormats";
import { closeUnknown, entryKey } from "@/shell/calendarEntries";
import { useStrings } from "@/shell/strings";
import type { FilingCalendarServed } from "@/shell/calendarContract";
import { STATE_MARK, STATE_TONE } from "./calendarMarks";

// A row is drawn again only when it changes: choosing one obligation does
// not redraw the others.
export const CalendarEntryRow = memo(function CalendarEntryRow({
  entry,
  locale,
  selected,
  onSelect,
  onOpen,
}: {
  entry: FilingCalendarServed["entries"][number];
  locale: string;
  /** Chosen, here or in the months beside the list. */
  selected: boolean;
  onSelect: (key: string) => void;
  onOpen?: (entry: FilingCalendarServed["entries"][number]) => void;
}) {
  const t = useStrings();
  const closes = day(entry.adjusted_closes_on);
  const { short, full, weekday, relative: distance } = dateFormats(locale);
  // A close the product does not know has no distance to it: its date is
  // only the earliest it can close, and is said as that and nothing more.
  const unknown = closeUnknown(entry);
  const earliest = unknown
    ? t("desktop.calendar.earliest_close", { date: short.format(closes) })
    : null;
  // How far the binding date is from the day the product evaluated, as the
  // product counts it; it gives no count for a close it does not know.
  const away = entry.days_until_close;
  const said =
    away === null ? null : deadlineDistance(away, entry.days_overdue !== null);
  // A filed obligation has no distance left to say.
  const relative =
    entry.user_state === "filed" || said === null
      ? null
      : distance.format(said.value, said.unit);
  const name = t("desktop.calendar.modelo", { modelo: entry.modelo });
  // Where the obligation stands is the product's one filing status, said
  // once in the badge: the local record and the AEAT's evidence are already
  // decided into it, and are not said again beside it.
  const notes = [
    earliest,
    !unknown && entry.adjusted_closes_on !== entry.closes_on
      ? t("desktop.calendar.moved", {
          date: short.format(day(entry.closes_on)),
        })
      : null,
    entry.payment_cutoff_on
      ? t("desktop.calendar.payment_cutoff", {
          date: short.format(day(entry.payment_cutoff_on)),
        })
      : null,
  ].filter((note): note is string => note !== null);
  return (
    <li
      data-entry={entryKey(entry)}
      aria-current={selected || undefined}
      // The chosen row carries a bar as well as a surface, as a chosen item
      // does everywhere in the window.
      className="grid scroll-mt-[calc(var(--calendar-head)+--spacing(8))] grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 border-b border-l-(length:--selection-edge) border-l-transparent px-4 py-2 hover:bg-accent aria-[current=true]:border-l-ring aria-[current=true]:bg-selected forced-colors:border-l-[Canvas] forced-colors:aria-[current=true]:border-l-[Highlight]"
    >
      {unknown ? (
        // No day is drawn where a deadline's day would stand: the earliest
        // close is said in the notes, as the earliest and nothing more.
        <span className="calendar-close-unknown grid w-10 justify-items-center text-muted-foreground @max-sm:row-span-2">
          <Icon name={STATE_MARK.unknown ?? "info"} size="sm" />
        </span>
      ) : (
        <time
          dateTime={entry.adjusted_closes_on}
          className="grid w-10 justify-items-center @max-sm:row-span-2"
        >
          {/* The eye has the month in the heading above; read aloud, a day
              and a weekday alone are not a date, so the whole date is said. */}
          <span className="sr-only">{full.format(closes)}</span>
          <span
            aria-hidden="true"
            className="text-md leading-tight font-semibold tabular-nums"
          >
            {closes.getDate()}
          </span>
          <span aria-hidden="true" className="text-xs text-muted-foreground">
            {weekday.format(closes)}
          </span>
        </time>
      )}
      <div className="grid min-w-0 gap-0.5">
        {/* The row's name is what chooses it: the same obligation is then
            shown among the months. */}
        <button
          type="button"
          aria-pressed={selected}
          className="flex min-h-control-xs cursor-pointer flex-wrap items-center gap-x-2 justify-self-start rounded-sm text-left hover:underline"
          onClick={() => onSelect(entryKey(entry))}
        >
          <span className="font-medium">{name}</span>
          <span className="text-muted-foreground">{entry.period_words}</span>
        </button>
        <span className="text-sm text-muted-foreground">{facts(t, notes)}</span>
        {/* In a narrow pane the distance moves under the notes: it is what
            the person came for, and is never the thing left out. */}
        {relative && (
          <span className="calendar-distance text-sm text-muted-foreground @md:hidden">
            {relative}
          </span>
        )}
      </div>
      {/* In a list drawn narrow the status goes under the name, so neither
          is squeezed under the other. */}
      <div className="flex items-center gap-2 @max-sm:col-start-2 @max-sm:justify-between">
        <span className="grid justify-items-end gap-0.5 @max-sm:justify-items-start">
          <Badge
            variant={STATE_TONE[entry.user_state]}
            lang={entry.filing_status_words_language}
            className="calendar-status max-w-48 text-right whitespace-normal @max-sm:text-left"
          >
            {entry.filing_status_words}
          </Badge>
          {relative && (
            <span className="calendar-distance text-xs text-muted-foreground @max-md:hidden">
              {relative}
            </span>
          )}
        </span>
        {onOpen && (
          <IconButton
            label={t("desktop.calendar.open_tui")}
            accessibleName={labelled(
              t,
              t("desktop.calendar.open_tui"),
              `${name} ${entry.period_words}`,
            )}
            side="left"
            onClick={() => onOpen(entry)}
          >
            <Icon name="arrow" />
          </IconButton>
        )}
      </div>
    </li>
  );
});
