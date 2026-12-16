import type { Decorator } from "@storybook/react-vite";
import {
  createContext,
  useContext,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { AeatSyncTab } from "@/components/aeatSync/AeatSyncTab";
import {
  FilingCalendarView,
  type CalendarMemory,
} from "@/components/FilingCalendar";
import { HOME_PANE_IDS, HomePage } from "@/components/home/HomePage";
import type { PastFilingsMemory } from "@/components/home/PastFilings";
import { PastFilingsTab } from "@/components/PastFilingsTab";
import { aeatSyncFixture, type AeatSyncMode } from "@/dev/aeatSyncFixture";
import { aeatSyncResultsFixture } from "@/dev/aeatSyncResultsFixture";
import { FIXTURE_CALENDAR, FIXTURE_TODAY } from "@/dev/fixtures/calendar";
import { FIXTURE_HOME } from "@/dev/fixtures/home";
import { modeloFixture } from "@/dev/modeloFixture";
import profiles from "@fixtures/desktop-profile/userProfile.json" with { type: "json" };
import type { AeatSyncPort } from "@/shell/aeatSync";
import type { AeatSyncResultsPort } from "@/shell/aeatSyncResults";
import type { CalendarState } from "@/shell/calendar";
import type { HomeState } from "@/shell/home";
import type { HomeTab } from "@/shell/layout";
import type { ModeloPort } from "@/shell/modelo";
import type { OutputLanguage } from "@/shell/modeloContract/modelo";
import { writePanePreference } from "@/shell/panePreference";
import { translator } from "@/shell/strings";
import type { UserProfile } from "@/shell/userProfile";

const noop = () => undefined;

/** The AEAT sync results as read, with no filed declaration in them, or a
 * read that fails. */
type ResultsMode = "read" | "empty" | "failed";

// One results port for the frame, read by the past filings and the AEAT sync
// tab alike, as the application shares one read between them.
const results = (mode: ResultsMode): AeatSyncResultsPort => {
  const port = aeatSyncResultsFixture(
    mode === "empty" ? "empty" : "mixed",
    noop,
  );
  return mode === "failed"
    ? {
        ...port,
        results: () => Promise.reject(new Error("synthetic results failure")),
      }
    : port;
};

const FiltersPlace = createContext<HTMLElement | null>(null);

/** The element Home's filters pane gives the shown tab, null while that
 * pane is hidden: a story drawn in the past filings tab's place passes it on
 * as Home passes it to the tab. */
export const useHomeFiltersPlace = () => useContext(FiltersPlace);

export type HomeFrameProps = {
  /** The tab shown first. */
  tab: HomeTab;
  language: string;
  state?: HomeState;
  calendar?: CalendarState;
  /** Both panes hidden, as the person may leave them. */
  panesHidden?: boolean;
  /** As narrow as the window can be beside the rail and the agent. */
  narrow?: boolean;
  /** What was brought from the AEAT, as the AEAT sync status says it. */
  aeat?: AeatSyncMode;
  /** The AEAT sync results both the past filings and the AEAT sync tab
   * read: as read, holding no filed declaration, or a read that fails. */
  results?: ResultsMode;
  /** What the shown tab holds in place of its own view over the synthetic
   * ports: a story of that tab, or of a part of it. */
  content?: ReactNode;
};

/**
 * Home as the application mounts it, with its three tabs over the synthetic
 * ports their own stories use, its status pane and its filters pane. A
 * story of a tab, or of a part of one, is drawn in that tab's place, so its
 * notices go to the status pane as they do in the application, and nothing
 * is shown that the application never draws.
 */
export function HomeFrame({
  tab: first,
  language,
  state = { kind: "ready", home: FIXTURE_HOME },
  calendar = { kind: "ready", calendar: FIXTURE_CALENDAR },
  panesHidden = false,
  narrow = false,
  aeat: aeatMode = "mixed",
  results: resultsMode = "read",
  content,
}: HomeFrameProps) {
  const [tab, setTab] = useState<HomeTab>(first);
  const page = useRef<HTMLElement | null>(null);
  const calendarMemory = useRef<CalendarMemory>({});
  const pastMemory = useRef<PastFilingsMemory>({});
  const ports = useRef<{
    modelo: ModeloPort;
    aeat: AeatSyncPort;
    results: AeatSyncResultsPort;
  } | null>(null);
  if (ports.current === null) {
    for (const id of Object.values(HOME_PANE_IDS))
      writePanePreference(id, {
        // A narrow window follows the page: the status pane starts hidden.
        open: panesHidden ? false : narrow ? null : true,
        side: null,
        bottom: null,
      });
    ports.current = {
      modelo: modeloFixture({
        say: noop,
        translate: translator,
        wait: async () => undefined,
        signedIn: () => true,
        shape: "fixture",
      }),
      aeat: aeatSyncFixture(aeatMode, noop),
      results: results(resultsMode),
    };
  }
  const { modelo, aeat, results: read } = ports.current;
  const own = (id: HomeTab, view: () => ReactNode) => () =>
    content !== undefined && id === first ? content : view();
  return (
    <div
      className={
        narrow
          ? "flex h-dvh w-full max-w-3xl min-w-0 flex-col border-r"
          : "flex h-dvh min-h-0 flex-col"
      }
    >
      <HomePage
        state={state}
        locale={language}
        page={page}
        pane={{ controls: [], onToggleMaximize: noop }}
        tab={tab}
        onTab={setTab}
        tabs={[
          {
            id: "calendar",
            width: "full",
            render: own("calendar", () => (
              <FilingCalendarView
                state={calendar}
                profile={
                  (profiles[language as keyof typeof profiles] ??
                    profiles.en) as UserProfile
                }
                onNavigate={noop}
                locale={language}
                memory={calendarMemory}
                today={FIXTURE_TODAY}
                withheld={null}
                onRefresh={noop}
                onOpen={noop}
              />
            )),
          },
          {
            id: "past-filings",
            width: "page",
            filters: true,
            render: ({ filters }) =>
              content !== undefined && first === "past-filings" ? (
                <FiltersPlace.Provider value={filters}>
                  {content}
                </FiltersPlace.Provider>
              ) : (
                <PastFilingsTab
                  aeat={aeat}
                  results={read}
                  onUpdate={() => setTab("aeat-sync")}
                  port={modelo}
                  reader="synthetic"
                  withheld={null}
                  language={language as OutputLanguage}
                  shown
                  memory={pastMemory}
                  filtersPlace={filters}
                  onOpen={noop}
                />
              ),
          },
          {
            id: "aeat-sync",
            width: "page",
            render: own("aeat-sync", () => (
              <AeatSyncTab
                port={aeat}
                results={read}
                reader="synthetic"
                language={language}
                shown
                onOpenAccess={noop}
                onOpenAeat={noop}
                onOpenExternal={noop}
                onReviewCensus={noop}
              />
            )),
          },
        ]}
        onRefresh={noop}
        onOpen={noop}
      />
    </div>
  );
}

/**
 * Draws a story of one of Home's tabs, or of a part of one, in that tab's
 * place inside Home, where the application mounts it. The story's meta sets
 * `parameters: { fill: true, layout: "fullscreen" }`.
 */
export const inHomeTab =
  (tab: HomeTab): Decorator =>
  (Story, context) => (
    <HomeFrame
      tab={tab}
      language={String(context.globals.locale ?? "en")}
      content={<Story />}
    />
  );
