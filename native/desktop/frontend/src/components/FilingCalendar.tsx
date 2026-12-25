import { dateFormats } from "../shared/dateFormats";
import { isoDay as day, localDay } from "../shared/dates";
import { CalendarEntryRow } from "./calendar/CalendarEntryRow";
import { CalendarTodayMarker } from "./calendar/CalendarTodayMarker";
import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { flushSync } from "react-dom";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { EmptyState } from "@/components/ui/empty";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import { ResizablePane } from "@/components/ui/resizable-pane";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@/components/ui/segmented-control";
import {
  evaluatedDay,
  evaluatedWord,
  type CalendarState,
} from "../shell/calendar";
import { entryKey, listedMonths } from "../shell/calendarEntries";
import { factsGap, listed } from "../shell/compose";
import { useScrolls } from "@/components/ui/useScrolls";
import { useMetric } from "../shell/metrics";
import { usePanePreference } from "../shell/panePreference";
import { useStrings } from "../shell/strings";
import type {
  CoverageAdviceReason,
  OverviewPeriodState,
} from "../shell/calendarContract";
import type { FilingCalendarServed } from "../shell/calendarContract";
import type { UserProfile } from "../shell/userProfile";
import { agendaOf, type AgendaMonth } from "./calendar/calendarAgenda";
import { CalendarMonths } from "./calendar/CalendarMonths";
import { CalendarSupportNote } from "./calendar/CalendarSupport";
import { CalendarSuppressed } from "./calendar/CalendarSuppressed";
import type { CalendarStanding } from "./calendar/DeclarationsStanding";
import { CalendarYear } from "./calendar/CalendarYear";
import { EVENT_MARK, STATE_MARK, STATE_TONE } from "./calendar/calendarMarks";
import { SidePaneNotices } from "./panes/SidePaneNotices";
import { ProfileCompletionNotice } from "./profile/ProfileCompletionNotice";

/** A reader's place in a face: what is at the top of their view, by its
 * month or its obligation, and how far under the head it sits; or that
 * they are at the very start. */
type Place = { key: string; top: number; start: boolean };

/**
 * What the calendar keeps of a reader's use of it, held by whoever shows
 * the page so that it outlives the page being put away: the face, the
 * choice, the crowded months asked for whole, and the place in each face.
 */
export type CalendarMemory = {
  view?: "months" | "list";
  selected?: string | null;
  asked?: ReadonlySet<string>;
  months?: Place | null;
  list?: Place | null;
  /** Whether the chosen obligation was in view when the reader last moved. */
  chosenSeen?: boolean;
};

/** The wire token a served warning starts with when a covered year has no
 * deadline windows; the year follows it. */
const UNKNOWN_WINDOWS_CODE = "deadline.windows_unavailable";

/** The room above the current month where the months open on it: its name
 * then stands where the list's mark for today does, so switching faces
 * keeps the first line in place. */
const TODAY_AIR = 6;
/** Where the size the person draws the list beside the months is kept. */
const LIST_PANE_ID = "calendar.list";

/** Where a face shows the chosen obligation: its row in the list, and among
 * the months the part that names it, where its window closes. */
const chosenPart = (face: "months" | "list", key: string) =>
  face === "months"
    ? `.calendar-months .calendar-bar[data-entry="${CSS.escape(key)}"]:not([tabindex="-1"])`
    : `.calendar-list [data-entry="${CSS.escape(key)}"]`;

const markKey = (mark: HTMLElement) =>
  mark.dataset.month ?? mark.dataset.entry ?? "today";

/**
 * The filing calendar: every obligation in a range of dates, by month, with
 * the product's own reading of where each stands. It keeps apart what the
 * product keeps apart: the local filing work, what has been seen of the tax
 * agency, and what could not be determined at all.
 *
 * Each face scrolls in its own region and neither is inside the other: the
 * months in their column, the list beside them in its own. A region that
 * scrolls can hold focus, so the keyboard scrolls it. A control that held
 * focus and has gone, because the read it asked for answered or the sign-in
 * ended, leaves focus on the shown face's region, or on the page where no
 * face is shown, rather than on nothing.
 */
export function FilingCalendarView({
  state,
  withheld,
  attempt = 0,
  locale,
  today: localToday,
  defaultView = "months",
  onViewChange,
  memory,
  refreshing = false,
  page,
  onRefresh,
  year = null,
  yearFailed = false,
  onYearStep,
  onYearCurrent,
  onOpen,
  profile = null,
  onNavigate,
  standing: servedStanding = null,
}: {
  state: CalendarState;
  /** What stands in the page while the account withholds the calendar: the
   * account's own account of why, and the ways on. */
  withheld?: ReactNode;
  /** Which read this is. A failure is announced again when a new read
   * fails the same way. */
  attempt?: number;
  /** The chrome language, for dates. */
  locale: string;
  /** The local day, as an ISO date, from whoever keeps it current. The
   * calendar's mark is called today only where its day is this one. */
  today?: string;
  /** The face a page too narrow for both shows first. */
  defaultView?: "months" | "list";
  onViewChange?: (view: "months" | "list") => void;
  /** Where the reader's use of the page is kept while it is away. Left
   * out, the page keeps it only for as long as it is shown. */
  memory?: RefObject<CalendarMemory>;
  /** A newer read is in flight over what is shown. */
  refreshing?: boolean;
  /** The page's own element, for whoever sends focus to it. */
  page?: RefObject<HTMLElement | null>;
  onRefresh: () => void;
  /** The filing year on screen; null while it is the range around today.
   * Left out with its handlers, the page offers no choice of year. */
  year?: number | null;
  /** The year asked for last could not be read; what is shown is unchanged. */
  yearFailed?: boolean;
  onYearStep?: (by: -1 | 1) => void;
  onYearCurrent?: () => void;
  /** Take the person to where this obligation is worked on. Left out where
   * the window cannot: no row then offers a way it does not have. */
  onOpen?: (entry: FilingCalendarServed["entries"][number]) => void;
  profile?: UserProfile | null;
  onNavigate?: (url: string) => void;
  /** How the profile's returns stand, as the declarations list serves it;
   * null until it is read, or where the window has no declarations list. */
  standing?: CalendarStanding | null;
}) {
  const t = useStrings();
  const heading = useId();
  const own = useRef<HTMLElement>(null);
  const root = page ?? own;
  const calendar = state.kind === "ready" ? state.calendar : null;

  // The calendar has two faces that complete each other: the months, where
  // each obligation is drawn across the days its window is open, and the
  // list, which says where each stands. A wide page shows both side by
  // side; a narrower one shows one, the months first, with a switch.
  //
  // What the reader has made of it is kept by whoever shows the page, so
  // that putting the page away and bringing it back loses none of it: the
  // face, the choice, the months asked for whole, and the place in each face.
  const ownMemory = useRef<CalendarMemory>({});
  const remembered = memory ?? ownMemory;
  const [view, setViewNow] = useState<"months" | "list">(
    () => remembered.current.view ?? defaultView,
  );
  const setView = (next: "months" | "list") => {
    remembered.current.view = next;
    setViewNow(next);
    onViewChange?.(next);
  };
  const [asked, setAsked] = useState<ReadonlySet<string>>(
    () => remembered.current.asked ?? new Set(),
  );
  const onAsked = useCallback(
    (month: string, whole: boolean) =>
      setAsked((held) => {
        const next = new Set(held);
        if (whole) next.add(month);
        else next.delete(month);
        remembered.current.asked = next;
        return next;
      }),
    [remembered],
  );
  const evaluatedOn = calendar ? evaluatedDay(calendar) : null;
  const here = localToday ?? localDay();
  const splitAt = useMetric("--calendar-split", 576);
  const tallAt = useMetric("--calendar-tall", 352);
  // The list beside the months is as wide as the person draws it, from its
  // least to as much as leaves the months one column.
  const listLeast = useMetric("--calendar-list-min", 320);
  const listOpens = useMetric("--calendar-list-size", 416);
  const monthLeast = useMetric("--calendar-month-min", 256);
  const listPane = usePanePreference(LIST_PANE_ID);
  // Only what changes the drawing is state: whether there is room for both
  // faces, and whether the page is tall enough for its whole head to stay.
  // The sizes themselves go to the page's styles as they are measured, and
  // draw nothing again.
  const [room, setRoom] = useState({ wide: false, tall: true });
  const wide = room.wide;
  const widthWas = useRef<number | null>(null);
  const wideNow = useRef(false);
  // The row of controls stays at the top while the page scrolls under it.
  const head = useRef<HTMLDivElement>(null);
  const bar = useRef<HTMLDivElement>(null);
  const aside = useRef<HTMLDivElement>(null);
  const column = useRef<HTMLDivElement>(null);
  // Each scroller is a Tab stop while it scrolls, so the Page and End keys
  // reach it without the pointer.
  const [pageEl, setPageEl] = useState<HTMLElement | null>(null);
  const [asideEl, setAsideEl] = useState<HTMLDivElement | null>(null);
  const [columnEl, setColumnEl] = useState<HTMLDivElement | null>(null);
  const pageScrolls = useScrolls(pageEl);
  const asideScrolls = useScrolls(asideEl);
  const columnScrolls = useScrolls(columnEl);
  const takePage = useCallback(
    (el: HTMLElement | null) => {
      root.current = el;
      setPageEl(el);
    },
    [root],
  );
  const takeAside = useCallback((el: HTMLDivElement | null) => {
    aside.current = el;
    setAsideEl(el);
  }, []);
  const takeColumn = useCallback((el: HTMLDivElement | null) => {
    column.current = el;
    setColumnEl(el);
  }, []);
  // How much of the page's top the head keeps: all of it, or its controls.
  const kept = useCallback(
    () => head.current?.offsetHeight || bar.current?.offsetHeight || 0,
    [],
  );

  // The reader's place in each face: the month, or the row of the list, at
  // the top of their view and how far under the head it sits, or that they
  // are at the very start. A face is put back on its place whenever it is
  // laid out anew. Measured from under the head, because the head's own
  // height changes with the page's width.
  const place = useRef<{ months: Place | null; list: Place | null }>({
    months: null,
    list: null,
  });
  // The scroll position this page last set by itself, per scroller: the
  // scroll event that reports it is not the reader's, and is not taken for
  // a new place. Taken for one, a place would drift a little at each layout.
  const ours = useRef(new WeakMap<Element, number>());
  // Whether the chosen obligation was in view among the months when the
  // reader last moved: if so it is kept in view when they are laid out anew.
  const chosenSeen = useRef(false);

  /** Where the months, or the list, are scrolled and what stays above them. */
  const frame = useCallback(
    (face: "months" | "list") => {
      const el = root.current;
      if (!el) return null;
      const inAside = face === "list" && wideNow.current;
      const scroller = inAside ? aside.current : column.current;
      if (!scroller || !el.querySelector(`.calendar-${face}`)) return null;
      // The list keeps a month's name above its rows as well.
      const name =
        face === "list"
          ? (el.querySelector<HTMLElement>(".calendar-list h2")?.offsetHeight ??
            0)
          : 0;
      return {
        scroller,
        under:
          scroller.getBoundingClientRect().top + (inAside ? 0 : kept()) + name,
        marks: [
          ...el.querySelectorAll<HTMLElement>(
            face === "months"
              ? ".calendar-month"
              : ".calendar-list :is(li[data-entry], .calendar-today)",
          ),
        ],
      };
    },
    [root, kept],
  );
  const scrollTo = useCallback((scroller: HTMLElement, top: number) => {
    scroller.scrollTop = top;
    ours.current.set(scroller, scroller.scrollTop);
  }, []);
  const remember = useCallback(
    (face: "months" | "list") => {
      const at = frame(face);
      if (!at) return;
      let on: Place | null = null;
      if (at.scroller.scrollTop <= 0) on = { key: "", top: 0, start: true };
      else {
        // The row at the top of the view: the first that reaches below what
        // stays at the top, whether it begins there or far above. A month
        // drawn whole can be taller than the page, and the reader inside it
        // is on that month, not on the next one down.
        let row: number | null = null;
        const current = evaluatedOn?.slice(0, 7);
        for (const mark of at.marks) {
          const box = mark.getBoundingClientRect();
          if (row !== null && box.top > row + 1) break;
          if (row === null && box.bottom <= at.under + 1) continue;
          // Of the months of that row, the current one where it is among
          // them: a view left where it opened stays on the current month
          // however its row is made up next. Otherwise the row's first.
          if (row === null || (face === "months" && markKey(mark) === current))
            on = { key: markKey(mark), top: box.top - at.under, start: false };
          row ??= box.top;
        }
      }
      if (!on) return;
      place.current[face] = on;
      remembered.current[face] = on;
    },
    [frame, evaluatedOn, remembered],
  );
  /** Puts a face back on the reader's place. False where it has none. */
  const restore = useCallback(
    (face: "months" | "list") => {
      const at = frame(face);
      const on = place.current[face];
      if (!at || !on) return false;
      if (on.start) {
        scrollTo(at.scroller, 0);
        return true;
      }
      const mark = at.marks.find((candidate) => markKey(candidate) === on.key);
      if (!mark) return false;
      scrollTo(
        at.scroller,
        at.scroller.scrollTop +
          mark.getBoundingClientRect().top -
          at.under -
          on.top,
      );
      return true;
    },
    [frame, scrollTo],
  );

  /** Brings the chosen obligation back among the months, where the reader
   * had it in view before they were laid out anew. */
  const keepChosen = useCallback(() => {
    const key = remembered.current.selected ?? null;
    const scroller = column.current;
    if (key === null || !chosenSeen.current || !scroller) return;
    const part = root.current?.querySelector(chosenPart("months", key));
    if (!part) return;
    part.scrollIntoView({ block: "nearest" });
    ours.current.set(scroller, scroller.scrollTop);
  }, [remembered, root]);

  const shown = calendar !== null;
  useLayoutEffect(() => {
    const el = root.current;
    if (!el) return;
    const fit = () => {
      wideNow.current = el.clientWidth >= splitAt;
      setRoom((held) => {
        const next = {
          wide: el.clientWidth >= splitAt,
          tall: el.clientHeight >= tallAt,
        };
        return held.wide === next.wide && held.tall === next.tall ? held : next;
      });
    };
    const measure = () => {
      el.style.setProperty("--calendar-head", `${kept()}px`);
      el.style.setProperty("--calendar-height", `${el.clientHeight}px`);
    };
    const resized = () => {
      measure();
      const width = el.clientWidth;
      const changed = widthWas.current !== null && width !== widthWas.current;
      widthWas.current = width;
      // A change of face is drawn now, before the browser paints: a page
      // that has just become wide enough for both faces is never shown for
      // a moment with one, laid out for the other. The faces it shows are
      // then placed by their own rule. How much of the head stays can wait
      // for the next frame, and has to: drawn here it would resize what is
      // being observed, inside the observation.
      if (width >= splitAt !== wideNow.current) {
        flushSync(fit);
        measure();
        return;
      }
      fit();
      // The same faces at another width: their rows are made up anew, and
      // each is put back on the reader's place, here, before the browser
      // reports the scroll that the new layout caused.
      if (changed) {
        restore("months");
        keepChosen();
        restore("list");
      }
    };
    measure();
    fit();
    widthWas.current = el.clientWidth;
    const observer = new ResizeObserver(resized);
    observer.observe(el);
    if (head.current) observer.observe(head.current);
    if (bar.current) observer.observe(bar.current);
    return () => observer.disconnect();
  }, [root, splitAt, tallAt, shown, kept, restore, keepChosen]);

  // The obligation chosen, by Modelo and period, and which face it was
  // chosen in: the other face brings it into view.
  const [selected, setSelected] = useState<string | null>(
    () => remembered.current.selected ?? null,
  );
  const chosenIn = useRef<"months" | "list">("months");
  const select = useCallback(
    (key: string, from: "months" | "list") => {
      chosenIn.current = from;
      setSelected((held) => {
        const next = held === key ? null : key;
        remembered.current.selected = next;
        return next;
      });
    },
    [remembered],
  );
  // Another memory is another profile's, or the same one signed in anew:
  // nothing made of the page before is carried into it.
  const [memoryWas, setMemoryWas] = useState(remembered);
  if (memoryWas !== remembered) {
    setMemoryWas(remembered);
    setViewNow(defaultView);
    setAsked(new Set());
    setSelected(null);
  }
  const selectInList = useCallback(
    (key: string) => select(key, "list"),
    [select],
  );
  const selectInMonths = useCallback(
    (key: string) => select(key, "months"),
    [select],
  );
  /** A scroll of one of the page's scrollers, as the reader's or not. */
  const scrolled = (scroller: HTMLElement, faces: ("months" | "list")[]) => {
    checkToday();
    const el = root.current;
    // Reported while the page is a width its faces have not yet been put
    // back for: the new layout's doing, not the reader's.
    if (!el || el.clientWidth !== widthWas.current) return;
    // Reported for a position this page set by itself.
    const set = ours.current.get(scroller);
    ours.current.delete(scroller);
    if (set !== undefined && Math.abs(set - scroller.scrollTop) < 1) return;
    for (const face of faces) remember(face);
    const chosen =
      selected === null
        ? null
        : el.querySelector(chosenPart("months", selected));
    if (chosen) {
      const box = chosen.getBoundingClientRect();
      const page = el.getBoundingClientRect();
      chosenSeen.current =
        box.bottom > page.top + kept() && box.top < page.bottom;
      remembered.current.chosenSeen = chosenSeen.current;
    }
  };

  // A face that comes to be shown opens on where the person is. One that
  // was already shown, beside or without the other, and is only laid out
  // anew goes back to the reader's place, with what they chose kept in
  // view if it was. One shown afresh opens on what is chosen, or else on
  // the place it was left at, or else where the calendar stands: the month
  // of the day the product evaluated, and the list's mark for today.
  const placed = useRef<string | null>(null);
  // Another memory, another reader: the places start afresh with the rest,
  // whether or not the page was ever without a calendar in between.
  useLayoutEffect(() => {
    placed.current = null;
    place.current = { months: null, list: null };
    chosenSeen.current = false;
  }, [remembered]);
  useLayoutEffect(() => {
    const el = root.current;
    if (!el) return;
    if (evaluatedOn === null) {
      // Nothing is shown: a calendar read anew opens as a first one does.
      placed.current = null;
      place.current = { months: null, list: null };
      remembered.current.months = null;
      remembered.current.list = null;
      return;
    }
    // The width was measured in this same pass and the drawing may not have
    // caught up with it: the faces are placed when it has, so that a page
    // brought back wide places both of its faces as brought back.
    if (wideNow.current !== wide) return;
    const face = wide ? "both" : view;
    if (placed.current === face) return;
    if (
      !el.querySelector(face === "list" ? ".calendar-list" : ".calendar-months")
    )
      return;
    const before = placed.current;
    // A page brought back has the places it was put away with.
    if (before === null) {
      place.current = {
        months: remembered.current.months ?? null,
        list: remembered.current.list ?? null,
      };
      chosenSeen.current = remembered.current.chosenSeen ?? false;
    }
    placed.current = face;
    const chosen = (within: "months" | "list") =>
      selected === null
        ? null
        : el.querySelector<HTMLElement>(chosenPart(within, selected));
    // Its top to just under what stays at the top, with some air.
    const bring = (
      of: "months" | "list",
      to: Element | null,
      air: number,
    ): boolean => {
      const at = frame(of);
      if (!at || !to) return false;
      scrollTo(
        at.scroller,
        at.scroller.scrollTop + to.getBoundingClientRect().top - at.under - air,
      );
      // A place the page chose is the reader's until they move.
      remember(of);
      return true;
    };
    const had = (of: "months" | "list") =>
      before === of ||
      before === "both" ||
      (before === null && place.current[of] !== null);
    if (face !== "list") {
      const window = chosen("months");
      const stands = () =>
        bring(
          "months",
          el.querySelector(`[data-month="${evaluatedOn.slice(0, 7)}"]`),
          TODAY_AIR,
        );
      if (had("months")) {
        if (!restore("months")) stands();
        keepChosen();
      } else if (!(window && bring("months", window, 48)) && !restore("months"))
        stands();
    }
    if (face !== "months") {
      const row = chosen("list");
      const stands = () =>
        bring("list", el.querySelector(".calendar-list .calendar-today"), 0);
      if (had("list")) {
        if (!restore("list")) stands();
      } else if (!(row && bring("list", row, 0)) && !restore("list")) stands();
    }
  }, [
    evaluatedOn,
    root,
    room,
    view,
    wide,
    selected,
    frame,
    scrollTo,
    remember,
    restore,
    keepChosen,
    remembered,
  ]);
  // The counts above the months come from the declarations list, which is
  // read apart from the calendar and may answer after the faces were
  // placed. Where the head scrolls with the page, they push the months
  // down: each face is put back on the reader's place when they change.
  const standingSaid = JSON.stringify([
    servedStanding?.overdue_count_words ?? null,
    servedStanding?.due_count_words ?? null,
    servedStanding?.undetermined_count_words ?? null,
  ]);
  const standingWas = useRef(standingSaid);
  useLayoutEffect(() => {
    if (standingWas.current === standingSaid) return;
    standingWas.current = standingSaid;
    if (placed.current === null) return;
    restore("months");
    restore("list");
  }, [standingSaid, restore]);
  // Back to where the calendar stands: the month of the evaluated day among
  // the months, and its mark in the list, each where a face first opens.
  // Where each shown face's scroller would have to be for that, kept within
  // how far it can scroll.
  const todayPlaces = useCallback(() => {
    const el = root.current;
    const places: {
      face: "months" | "list";
      scroller: HTMLElement;
      top: number;
    }[] = [];
    if (!el || evaluatedOn === null) return places;
    for (const [face, to, air] of [
      [
        "months",
        el.querySelector(
          `.calendar-months [data-month="${evaluatedOn.slice(0, 7)}"]`,
        ),
        TODAY_AIR,
      ],
      ["list", el.querySelector(".calendar-list .calendar-today"), 0],
    ] as const) {
      const at = frame(face);
      if (!at || !to) continue;
      const wanted =
        at.scroller.scrollTop + to.getBoundingClientRect().top - at.under - air;
      const furthest = at.scroller.scrollHeight - at.scroller.clientHeight;
      places.push({
        face,
        scroller: at.scroller,
        top: Math.max(0, Math.min(wanted, furthest)),
      });
    }
    return places;
  }, [root, evaluatedOn, frame]);
  const toToday = () => {
    for (const { face, scroller, top } of todayPlaces()) {
      scroller.scrollTop = top;
      remember(face);
    }
  };
  // Whether the way back to today would move anything: where today is
  // already in place, the control has nothing to do and is not offered.
  const [awayFromToday, setAwayFromToday] = useState(false);
  const checkToday = useCallback(
    () =>
      setAwayFromToday(
        todayPlaces().some(
          ({ scroller, top }) => Math.abs(scroller.scrollTop - top) >= 1,
        ),
      ),
    [todayPlaces],
  );
  useLayoutEffect(checkToday);
  // Just chosen, an obligation is in view: it was pressed, or is brought
  // into view below. Whether it still is, is the reader's scrolling to say.
  const selectedWas = useRef(selected);
  useEffect(() => {
    // Only when the choice changes: a page brought back with its choice
    // has what was last said of it.
    if (selectedWas.current === selected) return;
    selectedWas.current = selected;
    chosenSeen.current = selected !== null;
    remembered.current.chosenSeen = chosenSeen.current;
    if (selected === null) return;
    // And the face it was not chosen in brings it into view.
    const other = chosenIn.current === "months" ? "list" : "months";
    root.current
      ?.querySelector(chosenPart(other, selected))
      ?.scrollIntoView({ block: "nearest" });
  }, [selected, remembered, root]);

  // Whether the last thing focused or pressed was in the page. Removing a
  // focused control reports nothing, so this is how its loss is known.
  const within = useRef(false);
  useEffect(() => {
    const track = (event: Event) => {
      within.current =
        event.target instanceof Node &&
        (root.current?.contains(event.target) ?? false);
    };
    document.addEventListener("focusin", track);
    document.addEventListener("pointerdown", track);
    return () => {
      document.removeEventListener("focusin", track);
      document.removeEventListener("pointerdown", track);
    };
  }, [root]);
  useEffect(() => {
    if (within.current && document.activeElement === document.body)
      (column.current ?? root.current)?.focus();
  });

  const months = useMemo(() => {
    const month = dateFormats(locale).month;
    return listedMonths(
      { entries: calendar?.entries ?? [], events: calendar?.events ?? [] },
      (iso) => month.format(day(iso)),
    );
  }, [calendar, locale]);
  // The day the product worked the states out for, and the month in which
  // the first obligation the product serves as ahead of it falls: the mark
  // for today stands just before that obligation, or after the last one
  // when none is ahead.
  const today = evaluatedOn;
  const turning = months.find(([, month]) => month.ahead > 0)?.[0] ?? null;

  let body: ReactNode;
  if (state.kind === "loading") {
    body = (
      <EmptyState
        role="status"
        busy
        description={t("desktop.calendar.loading")}
      />
    );
  } else if (state.kind === "withheld") {
    body = withheld ?? (
      <EmptyState
        icon="lock"
        heading={t("desktop.account.signed_out")}
        description={t("desktop.calendar.signed_out")}
      />
    );
  } else if (state.kind === "failed") {
    body = (
      <>
        {/* Why, in the words the product served for its refusal; where it
            served none, the stable code the host reported. */}
        <SidePaneNotices>
          <Alert
            key={attempt}
            tone="danger"
            role="group"
            icon={<Icon name="alert" />}
            className="mx-4 mt-3 w-auto"
          >
            {/* Only the sentence is announced, not the code under it. */}
            <AlertTitle role="alert">{t("desktop.calendar.failed")}</AlertTitle>
            <span data-calendar-failure="" className="text-muted-foreground">
              {state.words ??
                t("desktop.operations.error_code", { code: state.code })}
            </span>
          </Alert>
        </SidePaneNotices>
        <EmptyState icon="alert" description={t("desktop.calendar.failed")}>
          <Button variant="outline" pending={refreshing} onClick={onRefresh}>
            {t("desktop.calendar.refresh")}
          </Button>
        </EmptyState>
      </>
    );
  } else {
    const { warnings, coverage } = state.calendar;
    // The served sentence of a warning is its `text`; its `message` is a
    // locale key and never shown. A warning served without a sentence says
    // nothing here rather than its key.
    // A year the registry has no deadline windows for comes back as a warning
    // with this code, not as rows: the range is unknown there, which an empty
    // list must not be read as "nothing due".
    const unknown = warnings.filter((warning) =>
      warning.code.startsWith(UNKNOWN_WINDOWS_CODE),
    );
    const sentences = (served: typeof warnings) =>
      served.flatMap((warning) => (warning.text ? [warning.text] : []));
    // A warning about one profile answer opens that answer's field.
    const evidenceOf = (served: typeof warnings) =>
      served.flatMap((warning) =>
        warning.text
          ? [{ text: warning.text, path: warning.profile_field_path }]
          : [],
      );
    // Without the taxpayer's model the product places no obligation, and its
    // reason says so first, in its own words, rather than an empty calendar.
    const undeclared =
      !state.calendar.taxpayer_model_declared &&
      state.calendar.incomplete_reason
        ? [{ text: state.calendar.incomplete_reason, path: null }]
        : [];
    const profileEvidence = [
      ...undeclared,
      ...evidenceOf(
        warnings.filter(
          (warning) => !warning.code.startsWith(UNKNOWN_WINDOWS_CODE),
        ),
      ),
    ];
    const unknownWords = [...new Set(sentences(unknown))];
    // How the profile's returns stand, as the declarations list counts and
    // says it, so the page and the list never tell two stories: the calendar
    // shows a range of months, and a count of that range would leave out
    // what fell due before it. Nothing is said until the list is read.
    const said: [OverviewPeriodState, string | null][] = [
      ["late", servedStanding?.overdue_count_words ?? null],
      ["due", servedStanding?.due_count_words ?? null],
      ["unknown", servedStanding?.undetermined_count_words ?? null],
    ];
    const standing = said.flatMap(([kind, words]) =>
      words === null ? [] : [[kind, words] as const],
    );
    const short = dateFormats(locale).short;
    const { support } = state.calendar;
    const nothing = months.length === 0;
    const observedKinds = (["filing", "message"] as const).filter((kind) =>
      state.calendar.events.some((event) => event.event_type === kind),
    );
    // The list is an agenda: from the mark for today, what is ahead in the
    // order it falls due, and then the rest, the most recent first.
    const agenda = today
      ? agendaOf(months, turning, today)
      : {
          ahead: months.map(([key, month]): AgendaMonth => ({ key, ...month })),
          past: [],
        };
    const pastWord = t("desktop.calendar.past");
    const monthOf = (month: AgendaMonth, part: "ahead" | "past") => (
      <section
        key={`${part}-${month.key}`}
        aria-labelledby={`${heading}-${part}-${month.key}`}
      >
        <h2
          id={`${heading}-${part}-${month.key}`}
          className={cn(
            "sticky top-(--calendar-head) z-(--layer-separator) border-b bg-background px-4 pt-3 pb-1.5",
            "text-xs font-semibold tracking-wider text-muted-foreground uppercase",
          )}
        >
          {month.title}
        </h2>
        {month.entries.length > 0 && (
          <ul>
            {month.entries.map((entry) => (
              <CalendarEntryRow
                key={entryKey(entry)}
                entry={entry}
                locale={locale}
                selected={selected === entryKey(entry)}
                onSelect={selectInList}
                onOpen={onOpen}
              />
            ))}
          </ul>
        )}
        {/* What was observed that month: the profile's own filing history
            and the agency's messages, each on its day. */}
        {month.events.length > 0 && (
          <ul
            className="calendar-observed"
            aria-label={t("desktop.calendar.observed")}
          >
            {month.events.map((event) => (
              <li
                key={event.reference_id}
                data-event={event.event_type}
                className="grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-3 border-b px-4 py-1.5 pl-[calc(--spacing(4)+var(--selection-edge))] text-sm text-muted-foreground"
              >
                <span className="grid w-10 justify-items-center">
                  <Icon
                    name={event.event_type === "filing" ? "check" : "mail"}
                    size="sm"
                  />
                </span>
                <span className="min-w-0">
                  <time dateTime={event.event_date}>
                    {short.format(day(event.event_date))}
                  </time>
                  {factsGap(t)}
                  {t(`desktop.calendar.event.${event.event_type}`)}
                  {factsGap(t)}
                  <span className="text-foreground">{event.summary}</span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    );
    const list = (
      <div className="calendar-list @container">
        {today && (
          <CalendarTodayMarker on={today} today={here} locale={locale} />
        )}
        {agenda.ahead.map((month) => monthOf(month, "ahead"))}
        {agenda.past.length > 0 && (
          <div
            role="separator"
            aria-label={pastWord}
            className="calendar-past flex items-center gap-2 px-4 pt-4 pb-1.5 text-xs font-semibold text-muted-foreground"
          >
            <span aria-hidden="true">{pastWord}</span>
            <span
              aria-hidden="true"
              className="h-px flex-1 bg-current opacity-40"
            />
          </div>
        )}
        {agenda.past.map((month) => monthOf(month, "past"))}
      </div>
    );
    const advice: Record<CoverageAdviceReason, string[]> = {
      applicable_window_missing: [],
      applicability_undetermined: [],
      registry_unmodeled: [],
    };
    for (const { modelo, reason } of coverage.advised)
      advice[reason].push(modelo);
    const note = coverage.advised.length > 0 && (
      <ul
        role="list"
        className="grid gap-1 px-4 py-3 text-sm text-muted-foreground"
      >
        {Object.entries(advice).map(([reason, modelos]) =>
          modelos.length > 0 ? (
            <li key={reason}>
              {t(`desktop.calendar.coverage.${reason}`, {
                modelos: listed(t, modelos),
              })}
            </li>
          ) : null,
        )}
      </ul>
    );
    // Whether the page has anything to say beside what it shows: a mounted
    // notice counts as one in the page's status pane, so it is mounted only
    // then. The profile's part is said where ProfileCompletionNotice says it.
    const profileSays =
      profile?.setup_state === "incomplete" ||
      (profile !== null &&
        (!profile.valid ||
          profile.missing_required.length > 0 ||
          state.calendar.undeclared_profile_facts.length > 0)) ||
      (profile?.notices.length ?? 0) > 0 ||
      profileEvidence.length > 0;
    const notices =
      support?.state === "projected" ||
      unknownWords.length > 0 ||
      profileSays ||
      coverage.advised.length > 0 ||
      state.calendar.suppressed_entries.length > 0;
    body = (
      <div
        className={cn(
          "calendar-layout flex min-h-0 flex-1",
          wide && !nothing && "items-start",
        )}
      >
        <div
          ref={takeColumn}
          tabIndex={columnScrolls ? 0 : -1}
          aria-label={
            columnScrolls
              ? t(
                  !wide && view === "list"
                    ? "desktop.calendar.view_list"
                    : "desktop.calendar.view_months",
                )
              : undefined
          }
          onScroll={(event) =>
            scrolled(event.currentTarget, wide ? ["months"] : [view])
          }
          className={cn(
            "calendar-scroll relative max-h-full min-h-0 min-w-0 flex-1 self-stretch overflow-y-auto",
            "outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
            // With months to show, the scrollbar's room is kept whether or
            // not there is one: a month drawn whole must not change the
            // column's width by making it scroll.
            state.calendar.entries.length + state.calendar.events.length > 0 &&
              "[scrollbar-gutter:stable]",
          )}
        >
          {/* The head stays while the page scrolls under it: the calendar
              opens on the current month, which is seldom the first. Where
              the page is narrow or short only the controls stay, and the
              counts and the sentence scroll with the rest. */}
          <div
            ref={head}
            className="calendar-head contents @md:group-data-[head=whole]/calendar:sticky @md:group-data-[head=whole]/calendar:top-0 @md:group-data-[head=whole]/calendar:z-(--layer-pinned) @md:group-data-[head=whole]/calendar:block @md:group-data-[head=whole]/calendar:border-b @md:group-data-[head=whole]/calendar:bg-background"
          >
            <div className="contents @md:group-data-[head=whole]/calendar:grid @md:group-data-[head=whole]/calendar:grid-cols-[minmax(0,1fr)_auto] @md:group-data-[head=whole]/calendar:items-center @md:group-data-[head=whole]/calendar:gap-x-3 @md:group-data-[head=whole]/calendar:px-4 @md:group-data-[head=whole]/calendar:py-1.5">
              {/* The counts are also the key to the months' colours. With
                  nothing to count, the controls stand alone at the end. */}
              {standing.length > 0 ? (
                <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 px-4 pt-2.5 @md:group-data-[head=whole]/calendar:p-0">
                  <ul
                    className="calendar-standing flex flex-wrap gap-1.5"
                    aria-label={t("desktop.calendar.standing")}
                  >
                    {standing.map(([kind, words]) => {
                      // A count of modelos not yet known to apply says what
                      // would settle them, to the pointer and read aloud.
                      const why =
                        kind === "unknown"
                          ? t("desktop.calendar.standing_undetermined")
                          : undefined;
                      return (
                        <li key={kind} className="flex" data-standing={kind}>
                          <Badge variant={STATE_TONE[kind]} title={why}>
                            {/* The same mark the reading has among the months. */}
                            {STATE_MARK[kind] && (
                              <Icon
                                name={STATE_MARK[kind] ?? "info"}
                                size="xs"
                              />
                            )}
                            {words}
                          </Badge>
                          {why && <span className="sr-only">{why}</span>}
                        </li>
                      );
                    })}
                  </ul>
                  {/* What the marks on the months' days are. Its room is kept
                    while the list is the face shown, so switching faces moves
                    nothing. */}
                  {observedKinds.length > 0 && (
                    <ul
                      className={cn(
                        "calendar-key flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground",
                        !wide && view === "list" && "invisible",
                      )}
                      aria-label={t("desktop.calendar.observed")}
                    >
                      {observedKinds.map((kind) => (
                        <li key={kind} className="flex items-center gap-1.5">
                          <span
                            aria-hidden="true"
                            className={cn(
                              "size-2 rounded-full",
                              EVENT_MARK[kind],
                            )}
                          />
                          {t(`desktop.calendar.event.${kind}`)}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ) : (
                <span />
              )}
              <div
                ref={bar}
                className="calendar-controls sticky top-0 z-(--layer-pinned) flex items-center justify-end gap-2 border-b bg-background px-4 py-1 @md:group-data-[head=whole]/calendar:static @md:group-data-[head=whole]/calendar:border-b-0 @md:group-data-[head=whole]/calendar:p-0"
              >
                {/* One face at a time where there is no room for both. */}
                {!wide && !nothing && (
                  <SegmentedControl
                    className="calendar-view"
                    aria-label={t("desktop.calendar.view")}
                    value={view}
                    onValueChange={(next) =>
                      setView(next === "list" ? "list" : "months")
                    }
                  >
                    <SegmentedControlItem value="months">
                      {t("desktop.calendar.view_months")}
                    </SegmentedControlItem>
                    <SegmentedControlItem value="list">
                      {t("desktop.calendar.view_list")}
                    </SegmentedControlItem>
                  </SegmentedControl>
                )}
                {onYearStep && onYearCurrent && (
                  <CalendarYear
                    year={year}
                    failed={yearFailed}
                    onStep={onYearStep}
                    onCurrent={onYearCurrent}
                  />
                )}
                {/* The way back to where the calendar stands, from
                    wherever the reader has gone in it. */}
                {!nothing && today && (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="calendar-to-today min-w-control-sm"
                    // Named for today it needs no more. Named for another
                    // day, the day alone is not a name: it says where to.
                    aria-label={
                      today === here
                        ? undefined
                        : t("desktop.calendar.to_day", {
                            date: dateFormats(locale).medium.format(day(today)),
                          })
                    }
                    // Kept in the Tab order where it has nothing to do, as
                    // the year's own controls are.
                    aria-disabled={awayFromToday ? undefined : true}
                    onClick={() => {
                      if (awayFromToday) toToday();
                    }}
                  >
                    {evaluatedWord(today, here, locale)}
                  </Button>
                )}
                <IconButton
                  label={t("desktop.calendar.refresh")}
                  pending={refreshing}
                  onClick={onRefresh}
                >
                  {!refreshing && <Icon name="reset" />}
                </IconButton>
              </div>
            </div>
          </div>
          {notices && (
            <SidePaneNotices>
              <CalendarSupportNote support={support} />
              {unknownWords.length > 0 && (
                <Alert
                  tone="warning"
                  icon={<Icon name="alert" />}
                  className="mx-4 mt-3 w-auto"
                >
                  {unknownWords.map((words) => (
                    <p key={words}>{words}</p>
                  ))}
                </Alert>
              )}
              <ProfileCompletionNotice
                key={profile?.profile_id ?? "unknown"}
                profile={profile}
                evidence={profileEvidence}
                missingPaths={state.calendar.undeclared_profile_facts}
                onNavigate={onNavigate}
                className="mx-4 mt-3 w-auto"
              />
              {note}
              <CalendarSuppressed
                entries={state.calendar.suppressed_entries}
                onNavigate={onNavigate}
              />
            </SidePaneNotices>
          )}
          {nothing ? (
            <EmptyState
              role="status"
              icon="calendar"
              description={
                unknownWords.length > 0
                  ? unknownWords.join(" ")
                  : t(
                      coverage.advised.length > 0
                        ? "desktop.calendar.coverage.no_dates"
                        : "desktop.calendar.empty",
                    )
              }
            />
          ) : wide || view === "months" ? (
            <CalendarMonths
              calendar={state.calendar}
              locale={locale}
              today={here}
              selected={selected}
              onSelect={selectInMonths}
              asked={asked}
              onAsked={onAsked}
            />
          ) : (
            list
          )}
        </div>
        {/* Beside the months where the page is wide: the list keeps its own
            place and scrolls by itself, as tall as the page. */}
        {wide && !nothing && (
          <ResizablePane
            edge="end"
            aria-label={t("desktop.calendar.view_list")}
            handleLabel={t("desktop.split.resize")}
            size={listPane.preference.side}
            onSize={(size) => listPane.setSize("side", size)}
            defaultSize={listOpens}
            min={listLeast}
            max={Number.POSITIVE_INFINITY}
            maxShare={1}
            keep={monthLeast}
            boxClassName="sticky top-0 h-(--calendar-height) self-start"
            className="border-l bg-background"
          >
            <div
              ref={takeAside}
              tabIndex={asideScrolls ? 0 : undefined}
              aria-label={
                asideScrolls ? t("desktop.calendar.view_list") : undefined
              }
              onScroll={(event) => scrolled(event.currentTarget, ["list"])}
              className={cn(
                "calendar-aside relative min-h-0 flex-1 overflow-y-auto [--calendar-head:calc(var(--spacing)*0)]",
                asideScrolls &&
                  "outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
              )}
            >
              {list}
            </div>
          </ResizablePane>
        )}
      </div>
    );
  }

  return (
    <section
      ref={takePage}
      tabIndex={pageScrolls ? 0 : -1}
      aria-label={t("desktop.calendar.title")}
      aria-busy={refreshing || undefined}
      data-head={room.tall ? "whole" : "controls"}
      className={cn(
        "group/calendar calendar-page @container flex min-h-0 flex-1 flex-col bg-background focus-visible:-outline-offset-2",
        // A calendar scrolls inside its faces. A page that only says
        // something, that it is loading, withheld or failed, scrolls itself.
        calendar !== null ? "overflow-hidden" : "overflow-y-auto",
      )}
    >
      {body}
    </section>
  );
}
