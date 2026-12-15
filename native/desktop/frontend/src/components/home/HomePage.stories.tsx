import type { Meta, StoryObj } from "@storybook/react-vite";
import { useRef, useState } from "react";
import { aeatSyncFixture } from "@/dev/aeatSyncFixture";
import {
  FIXTURE_CALENDAR,
  FIXTURE_TODAY,
  UNKNOWN_YEAR_CALENDAR,
} from "@/dev/fixtures/calendar";
import {
  EMPTY_HOME,
  FIXTURE_HOME,
  PARTIAL_HOME,
  UNAVAILABLE_HOME,
} from "@/dev/fixtures/home";
import { modeloFixture } from "@/dev/modeloFixture";
import profiles from "@fixtures/desktop-profile/userProfile.json" with { type: "json" };
import type { AeatSyncPort } from "../../shell/aeatSync";
import type { CalendarState } from "../../shell/calendar";
import type { HomeState } from "../../shell/home";
import type { HomeTab } from "../../shell/layout";
import type { ModeloPort } from "../../shell/modelo";
import type { OutputLanguage } from "../../shell/modeloContract/modelo";
import { writePanePreference } from "../../shell/panePreference";
import { translator } from "../../shell/strings";
import type { UserProfile } from "../../shell/userProfile";
import { AeatSyncTab } from "../aeatSync/AeatSyncTab";
import { FilingCalendarView, type CalendarMemory } from "../FilingCalendar";
import { HOME_PANE_IDS, HomePage } from "./HomePage";
import { PastFilings, type PastFilingsMemory } from "./PastFilings";

// Home, the overview a profile opens on, with each of its tabs over the
// synthetic ports their own stories use: the filing calendar, the returns
// already filed and the AEAT sync. The status pane on the right holds Home's
// own read and every notice a tab has; the filters pane on the left is there
// for the tab that has filters. Stories set the panes as the person left
// them, so each opens the same way on any machine.

const noop = () => undefined;

type Args = {
  state: HomeState;
  tab: HomeTab;
  calendar?: CalendarState;
  /** Both panes hidden, as the person may leave them. */
  panesHidden?: boolean;
  /** As narrow as the window can be beside the rail and the agent. */
  narrow?: boolean;
};

function Page({
  state,
  tab: first,
  calendar = { kind: "ready", calendar: FIXTURE_CALENDAR },
  panesHidden = false,
  narrow = false,
  language,
}: Args & { language: string }) {
  const [tab, setTab] = useState<HomeTab>(first);
  const page = useRef<HTMLElement | null>(null);
  const calendarMemory = useRef<CalendarMemory>({});
  const pastMemory = useRef<PastFilingsMemory>({});
  const ports = useRef<{ modelo: ModeloPort; aeat: AeatSyncPort } | null>(null);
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
      aeat: aeatSyncFixture("mixed", noop),
    };
  }
  const { modelo, aeat } = ports.current;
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
            render: () => (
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
            ),
          },
          {
            id: "past-filings",
            width: "page",
            filters: true,
            render: ({ filters }) => (
              <PastFilings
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
            render: () => (
              <AeatSyncTab
                port={aeat}
                reader="synthetic"
                language={language}
                shown
                onOpenAccess={noop}
                onOpenAeat={noop}
                onOpenExternal={noop}
                onReviewCensus={noop}
              />
            ),
          },
        ]}
        onRefresh={noop}
        onOpen={noop}
      />
    </div>
  );
}

const meta: Meta<typeof Page> = {
  title: "Home/Page",
  component: Page,
  render: (args, { globals }) => (
    <Page {...args} language={String(globals.locale ?? "en")} />
  ),
  parameters: { fill: true, layout: "fullscreen" },
};
export default meta;
type Story = StoryObj<typeof Page>;

const ready: HomeState = { kind: "ready", home: FIXTURE_HOME };

/** The calendar tab, Home opened as a profile is unlocked. */
export const Calendar: Story = { args: { state: ready, tab: "calendar" } };
/** The returns already filed, their filters in the start pane. */
export const PastFilingsTab: Story = {
  name: "Past filings",
  args: { state: ready, tab: "past-filings" },
};
/** What was brought from the AEAT, and a way to bring it again. */
export const AeatSync: Story = {
  name: "AEAT sync",
  args: { state: ready, tab: "aeat-sync" },
};
/** Both panes hidden: the status toggle carries a dot while a notice
 * waits in it. */
export const PanesHidden: Story = {
  args: {
    state: { kind: "ready", home: UNAVAILABLE_HOME },
    tab: "calendar",
    calendar: { kind: "ready", calendar: UNKNOWN_YEAR_CALENDAR },
    panesHidden: true,
  },
};
/** A narrow window: the status pane starts hidden, the tabs stay in the
 * header. */
export const NarrowWindow: Story = {
  args: { state: ready, tab: "past-filings", narrow: true },
};
/** Warnings present: Home's own read unavailable and the calendar's year
 * without dates, both drawn in the status pane, never above the tab. */
export const WarningsPresent: Story = {
  args: {
    state: { kind: "ready", home: UNAVAILABLE_HOME },
    tab: "calendar",
    calendar: { kind: "ready", calendar: UNKNOWN_YEAR_CALENDAR },
  },
};
export const ZonesNotShowingData: Story = {
  args: { state: { kind: "ready", home: PARTIAL_HOME }, tab: "calendar" },
};
export const ZonesKnownEmpty: Story = {
  args: { state: { kind: "ready", home: EMPTY_HOME }, tab: "calendar" },
};
export const Loading: Story = {
  args: { state: { kind: "loading" }, tab: "calendar" },
};
export const Failed: Story = {
  args: { state: { kind: "failed", code: "timed_out" }, tab: "calendar" },
};
