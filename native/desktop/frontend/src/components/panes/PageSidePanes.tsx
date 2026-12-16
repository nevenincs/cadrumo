import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import { ResizablePane } from "@/components/ui/resizable-pane";
import {
  usePanePreference,
  type PanePreferenceControl,
} from "../../shell/panePreference";
import { SidePaneNoticesProvider } from "./SidePaneNotices";

/** One pane beside a page's content: where it is kept, what it is called,
 * and how large it is drawn. Sizes are in rem. */
export type SidePaneSpec = {
  /** The name the pane is kept under in the viewer's preferences. */
  preference: string;
  /** The pane's name, and its toggle's. */
  label: string;
  /** What its separator is called for assistive technology. */
  resizeLabel: string;
  size: number;
  min: number;
  max: number;
  /** The most of the page's width it takes, 0 to 1. */
  share: number;
  /** Until the person chooses, the pane starts shown: always (true), never
   * (false), or from this page width in rem. */
  opens: boolean | number;
  /** False where what the page shows now has nothing for the pane: it is
   * not drawn and its toggle stays in place, unavailable, so the header
   * does not move. */
  offered?: boolean;
};

type OpenPane = {
  spec: SidePaneSpec;
  control: PanePreferenceControl;
  open: boolean;
  id: string;
};

export type PageSidePanes = {
  start: OpenPane | null;
  end: OpenPane | null;
  /** The least width in rem the page's content keeps between the panes. */
  contentLeast: number;
  body: RefObject<HTMLDivElement | null>;
  rem: number;
  /** How many notices the page holds, shown or not. */
  notices: number;
  setNotices: (count: number) => void;
};

const remPx = () =>
  parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;

function usePane(
  spec: SidePaneSpec | null,
  room: number | null,
  rem: number,
): OpenPane | null {
  const control = usePanePreference(spec?.preference ?? "");
  const id = useId();
  if (!spec) return null;
  const opens =
    typeof spec.opens === "boolean"
      ? spec.opens
      : room === null || room >= spec.opens * rem;
  const open = (control.preference.open ?? opens) && spec.offered !== false;
  return { spec, control, open, id };
}

/**
 * The panes beside a page's content, kept per page in the viewer's
 * preferences: a start pane for finding one's way (sections, filters), an
 * end pane for everything the page has to say about its state, so nothing
 * that comes or goes is drawn over the content or moves it. The page draws
 * `SidePaneToggles` where its header puts controls and `PageSidePaneFrame`
 * around its content. A spec that is null leaves that side without a pane.
 */
export function usePageSidePanes({
  start,
  end,
  contentLeast,
}: {
  start: SidePaneSpec | null;
  end: SidePaneSpec | null;
  contentLeast: number;
}): PageSidePanes {
  const body = useRef<HTMLDivElement>(null);
  const [room, setRoom] = useState<number | null>(null);
  const [notices, setNotices] = useState(0);
  useLayoutEffect(() => {
    const element = body.current;
    if (!element) return;
    const measure = () => setRoom(element.clientWidth);
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    measure();
    return () => observer.disconnect();
  }, []);
  const rem = remPx();
  return {
    start: usePane(start, room, rem),
    end: usePane(end, room, rem),
    contentLeast,
    body,
    rem,
    notices,
    setNotices,
  };
}

/**
 * The controls that show and hide a page's panes, together, as the
 * declaration workspace draws its own. A hidden end pane holding something
 * to see (`attention`, or a notice) carries a dot and says so.
 */
export function SidePaneToggles({
  panes,
  label,
  attention = false,
  attentionHint,
}: {
  panes: PageSidePanes;
  /** What the group of toggles is called. */
  label: string;
  attention?: boolean;
  /** What a hidden end pane holding something says of it. */
  attentionHint?: string;
}) {
  const { start, end } = panes;
  const calling = !!end && !end.open && (attention || panes.notices > 0);
  return (
    <div
      role="group"
      aria-label={label}
      data-pane-toggles=""
      className="flex flex-none items-center gap-1"
    >
      {start && (
        <IconButton
          label={start.spec.label}
          size="sm"
          aria-pressed={start.open}
          disabled={start.spec.offered === false}
          aria-controls={start.open ? start.id : undefined}
          data-pane-toggle="side"
          onClick={() => start.control.setOpen(!start.open)}
        >
          <Icon name="panelLeft" />
        </IconButton>
      )}
      {end && (
        <IconButton
          label={end.spec.label}
          hint={calling ? attentionHint : undefined}
          size="sm"
          aria-pressed={end.open}
          disabled={end.spec.offered === false}
          aria-controls={end.open ? end.id : undefined}
          data-pane-toggle="details"
          className="relative"
          onClick={() => end.control.setOpen(!end.open)}
        >
          <Icon name="panelRight" />
          {calling && (
            <span
              aria-hidden="true"
              data-attention=""
              className="absolute top-1 right-1 size-1.5 rounded-full bg-warning"
            />
          )}
        </IconButton>
      )}
    </div>
  );
}

/**
 * A page's content between its panes. Each shown pane is drawn at the size
 * the person set, within its bounds, and leaves the content its least
 * width; the end pane draws the page's notices above `end`.
 */
export function PageSidePaneFrame({
  panes,
  start,
  end,
  children,
}: {
  panes: PageSidePanes;
  start?: ReactNode;
  end?: ReactNode;
  /** The page's content: one scroll container of its own. */
  children: ReactNode;
}) {
  const { rem, contentLeast } = panes;
  const [noticePlace, setNoticePlace] = useState<HTMLElement | null>(null);
  // The page's own notices, and each shown scope's, make the count.
  const [own, setOwn] = useState(0);
  const [scoped, setScoped] = useState<Readonly<Record<string, number>>>({});
  const setScope = useCallback((id: string, count: number) => {
    setScoped((held) => {
      if ((held[id] ?? 0) === count) return held;
      const next = { ...held };
      if (count === 0) delete next[id];
      else next[id] = count;
      return next;
    });
  }, []);
  const { setNotices } = panes;
  const total = own + Object.values(scoped).reduce((a, b) => a + b, 0);
  useEffect(() => setNotices(total), [total, setNotices]);
  const place = panes.end?.open ? noticePlace : null;
  const leastOf = (pane: OpenPane | null) => (pane?.open ? pane.spec.min : 0);
  const pane = (side: OpenPane, edge: "start" | "end", content: ReactNode) => (
    <ResizablePane
      edge={edge}
      id={side.id}
      aria-label={side.spec.label}
      handleLabel={side.spec.resizeLabel}
      size={side.control.preference.side}
      onSize={(size) => side.control.setSize("side", size)}
      defaultSize={side.spec.size * rem}
      min={side.spec.min * rem}
      max={side.spec.max * rem}
      maxShare={side.spec.share}
      keep={
        (leastOf(edge === "start" ? panes.end : panes.start) + contentLeast) *
        rem
      }
      className="overflow-y-auto bg-chrome"
    >
      {content}
    </ResizablePane>
  );
  return (
    <SidePaneNoticesProvider place={place} onCount={setOwn}>
      <NoticeScopeContext.Provider value={{ place, setScope }}>
        <div ref={panes.body} className="flex min-h-0 flex-1">
          {panes.start?.open && pane(panes.start, "start", start)}
          {children}
          {panes.end?.open &&
            pane(
              panes.end,
              "end",
              <>
                <div
                  ref={setNoticePlace}
                  data-side-pane-notices=""
                  className="flex flex-col gap-2 p-3 empty:hidden"
                />
                {end}
              </>,
            )}
        </div>
      </NoticeScopeContext.Provider>
    </SidePaneNoticesProvider>
  );
}

const NoticeScopeContext = createContext<{
  place: HTMLElement | null;
  setScope: (id: string, count: number) => void;
} | null>(null);

/**
 * A part of a page that is kept drawn while another is shown, such as a
 * tab: its notices reach the status pane, and are counted, only while it is
 * shown, so a part out of sight never adds to or moves what the pane says.
 */
export function PageNoticeScope({
  shown,
  children,
}: {
  shown: boolean;
  children: ReactNode;
}) {
  const frame = useContext(NoticeScopeContext);
  const id = useId();
  const setScope = frame?.setScope;
  const report = useCallback(
    (count: number) => setScope?.(id, shown ? count : 0),
    [setScope, id, shown],
  );
  useEffect(() => () => setScope?.(id, 0), [setScope, id]);
  return (
    <SidePaneNoticesProvider
      place={shown ? (frame?.place ?? null) : null}
      onCount={report}
    >
      {children}
    </SidePaneNoticesProvider>
  );
}
