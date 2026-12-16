import type { Meta, StoryObj } from "@storybook/react-vite";
import { HomeFrame, type HomeFrameProps } from "@/dev/catalogue/HomeFrame";
import { UNKNOWN_YEAR_CALENDAR } from "@/dev/fixtures/calendar";
import {
  EMPTY_HOME,
  FIXTURE_HOME,
  PARTIAL_HOME,
  UNAVAILABLE_HOME,
} from "@/dev/fixtures/home";
import type { HomeState } from "../../shell/home";

// Home, the overview a profile opens on, with each of its tabs over the
// synthetic ports their own stories use: the filing calendar, the returns
// already filed and the AEAT sync. The status pane on the right holds Home's
// own read and every notice a tab has; the filters pane on the left is there
// for the tab that has filters. Stories set the panes as the person left
// them, so each opens the same way on any machine.

type Args = Omit<HomeFrameProps, "language" | "content">;

const meta: Meta<Args> = {
  title: "Pages/Home/Page",
  id: "home-page",
  render: (args, { globals }) => (
    <HomeFrame {...args} language={String(globals.locale ?? "en")} />
  ),
  parameters: { fill: true, layout: "fullscreen" },
};
export default meta;
type Story = StoryObj<Args>;

const ready: HomeState = { kind: "ready", home: FIXTURE_HOME };

/** The calendar tab, Home opened as a profile is unlocked. */
export const Calendar: Story = { args: { state: ready, tab: "calendar" } };
/** The returns already filed, their filters in the start pane, each set
 * against the AEAT sync results: matched, differing, only at the AEAT and
 * only here. */
export const PastFilingsTab: Story = {
  name: "Past filings",
  args: { state: ready, tab: "past-filings" },
};
/** The filed declarations never brought from the AEAT: the list stands
 * without marks and the status pane says so. */
export const PastFilingsNeverBrought: Story = {
  name: "Past filings: AEAT side never brought",
  args: {
    state: ready,
    tab: "past-filings",
    aeat: "never",
    results: "empty",
  },
};
/** The AEAT sync results could not be read: the list stands and the status
 * pane offers to read them again. */
export const PastFilingsResultsFailed: Story = {
  name: "Past filings: AEAT results failed",
  args: { state: ready, tab: "past-filings", results: "failed" },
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
