import type { Meta, StoryObj } from "@storybook/react-vite";
import { useEffect, useMemo, useState } from "react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { aeatSyncFixture, type AeatSyncMode } from "@/dev/aeatSyncFixture";
import {
  aeatSyncPrepareFixture,
  type AeatSyncPrepareMode,
} from "@/dev/aeatSyncPrepareFixture";
import {
  aeatSyncResultsFixture,
  type AeatSyncResultsMode,
} from "@/dev/aeatSyncResultsFixture";
import {
  aeatSyncRunFixture,
  type AeatSyncRunMode,
} from "@/dev/aeatSyncRunFixture";
import { inHomeTab } from "@/dev/catalogue/HomeFrame";
import { ProvisioningStage } from "@/dev/ProvisioningStage";
import type { SetupShape } from "@/dev/setupFixture";
import type { AeatSyncPort } from "../../shell/aeatSync";
import type { AeatSyncPreselect } from "../../shell/useAeatSyncAsk";
import { useProvisioning } from "../../shell/provisioning";
import { translator } from "../../shell/strings";
import { AeatSyncTab } from "./AeatSyncTab";

// The AEAT sync tab of Home over synthetic ports: the overview, its panel
// and the checks that block (the browser, AEAT access) or
// straight on, the update as it goes, and its results. Nothing is read from
// AEAT; each story names where the update ends. Each is drawn in Home, in
// the tab's place, so its notices land in Home's status pane as they do in
// the application.

type Args = {
  /** What the status read serves. */
  status: AeatSyncMode;
  /** What the check before the update finds. */
  before: AeatSyncPrepareMode;
  /** Where the update ends. */
  run: AeatSyncRunMode;
  results: AeatSyncResultsMode;
  shape: SetupShape;
  /** What the panel offers: as served, or a long history of years and
   * modelos. */
  choices: "served" | "many";
  /** Data another page asked for, which opens the panel with it chosen. */
  asked?: AeatSyncPreselect;
};

// Modelo forms enough to fill the panel's bounded columns.
const MANY_FORMS = [
  "100",
  "111",
  "115",
  "123",
  "130",
  "131",
  "180",
  "190",
  "193",
  "200",
  "202",
  "303",
  "347",
  "349",
  "390",
];

/** The served choices stretched to a long history: fifteen years back from
 * the newest served year, and many modelos. */
function manyChoices(port: AeatSyncPort): AeatSyncPort {
  return {
    ...port,
    scope: (profile) =>
      port.scope(profile).then((scope) => {
        const newest = Math.max(...scope.filed.years.map((y) => y.year));
        const years = Array.from({ length: 15 }, (_, back) => newest - back);
        return {
          ...scope,
          filed: {
            years: years.map((year) => ({ key: String(year), year })),
            forms: MANY_FORMS.map((form) => ({ key: form, form })),
          },
        };
      }),
  };
}

const noop = () => undefined;

/** Tells the synthetic check when the staged setup has made the browser
 * ready, as the host's own check reads it. */
function Reader({ ready }: { ready: { current: boolean } }) {
  const store = useProvisioning();
  const state = store.rows.find((row) => row.kind === "browser")?.state;
  useEffect(() => {
    ready.current = state === "ready";
  }, [ready, state]);
  return null;
}

function Screen({
  status,
  before,
  run,
  results,
  shape,
  choices,
  asked: askedFirst,
  language,
}: Args & { language: string }) {
  const [asked, setAsked] = useState(askedFirst ?? null);
  const ready = useMemo(() => ({ current: false }), []);
  const ports = useMemo(() => {
    const running = aeatSyncRunFixture("idle", noop);
    const served = aeatSyncFixture(
      status,
      noop,
      () => running.begin(run),
      () => running.begin("whole_history_partial"),
    );
    return {
      status: choices === "many" ? manyChoices(served) : served,
      running,
      results: aeatSyncResultsFixture(results, noop),
      prepare: aeatSyncPrepareFixture(before, {
        browserReady: () => ready.current,
      }),
    };
  }, [status, before, run, results, ready, choices]);
  const starts = useMemo(() => [{ item: "browser", approve: true }], []);
  return (
    <ProvisioningStage
      shape={shape}
      latencyMs={1500}
      starts={before === "browser_missing" ? starts : []}
    >
      <Reader ready={ready} />
      <AeatSyncTab
        port={ports.status}
        results={ports.results}
        run={ports.running}
        prepare={ports.prepare}
        reader="synthetic"
        language={language}
        shown
        onOpenAccess={noop}
        onOpenExternal={noop}
        onReviewCensus={noop}
        asked={asked}
        onAskedHandled={() => setAsked(null)}
      />
    </ProvisioningStage>
  );
}

const meta: Meta<Args> = {
  title: "Pages/Home/AEAT sync",
  id: "aeat-data-sync-tab",
  decorators: [inHomeTab("aeat-sync")],
  args: {
    status: "mixed",
    before: "ready",
    run: "done",
    results: "mixed",
    shape: "ready",
    choices: "served",
  },
  render: (args, { globals }) => (
    <Screen
      key={`${args.status}${args.before}${args.run}${args.results}${args.shape}${args.choices}`}
      {...args}
      language={String(globals.locale ?? "en")}
    />
  ),
  parameters: { fill: true, layout: "fullscreen" },
};
export default meta;
type Story = StoryObj<Args>;

/** Opens the AEAT sync panel with its own button. */
const choose: NonNullable<Story["play"]> = async ({
  canvasElement,
  globals,
}) => {
  const words = translator(String(globals.locale ?? "en"));
  const canvas = within(canvasElement);
  const button = await canvas.findByRole("button", {
    name: words("desktop.aeat_sync.get"),
  });
  await waitFor(() => expect(button).toBeEnabled());
  await userEvent.click(button);
};

/** The panel, once it is open. */
const panel = async (canvasElement: HTMLElement) =>
  within(await within(canvasElement.ownerDocument.body).findByRole("dialog"));

const update: NonNullable<Story["play"]> = async (context) => {
  await choose(context);
  const words = translator(String(context.globals.locale ?? "en"));
  // The update signs in to the AEAT, so it starts on the person's word.
  const confirm = await (
    await panel(context.canvasElement)
  ).findByRole("button", { name: words("desktop.aeat_sync.get") });
  await waitFor(() => expect(confirm).toBeEnabled());
  await userEvent.click(confirm);
};

/** Everything in one step, switched on in the panel beside its line that
 * it cannot be stopped. */
const wholeHistory: NonNullable<Story["play"]> = async (context) => {
  await choose(context);
  const words = translator(String(context.globals.locale ?? "en"));
  const body = await panel(context.canvasElement);
  await userEvent.click(
    await body.findByRole("switch", {
      name: new RegExp(words("desktop.aeat_sync.whole.action")),
    }),
  );
  const confirm = await body.findByRole("button", {
    name: words("desktop.aeat_sync.get"),
  });
  await waitFor(() => expect(confirm).toBeEnabled());
  await userEvent.click(confirm);
};

/** What was brought and when, with the AEAT sync button. The captured
 * notifications are listed first, unread above read, as the rail's Messages
 * button opens them. */
export const Overview: Story = {};
/** One read notification's stored document, opened in its row. */
export const MessageDocument: Story = {
  play: async ({ canvasElement, globals }) => {
    const words = translator(String(globals.locale ?? "en"));
    const area = await waitFor(() => {
      const found = canvasElement.querySelector<HTMLElement>(
        '[data-area="notifications"]',
      );
      expect(found).not.toBeNull();
      return found!;
    });
    const open = await within(area).findAllByRole("button", {
      name: words("desktop.aeat_sync.results.notifications.document.open"),
    });
    await userEvent.click(open[0]!);
    await within(area).findByText(
      words("desktop.aeat_sync.results.notifications.document.kind_sancion"),
    );
  },
};
/** Notifications were captured and AEAT listed none. */
export const MessagesEmpty: Story = {
  args: { status: "inside_horizon", results: "empty" },
};
/** The captured notifications cannot be read: the failure is in the notices
 * pane, the area keeps its standing. */
export const MessagesUnreadable: Story = { args: { results: "unavailable" } };
/** Nothing was ever brought, notifications included: no list, only the
 * standing. */
export const NeverBrought: Story = { args: { status: "never" } };
/** The saved Borrador cannot be used: its standing and the count of what
 * the host refused. */
export const BorradorCaptureRefused: Story = {
  args: { status: "capture_refused" },
};
/** The saved census cannot be read: its standing asks to download it again. */
export const CensusCaptureUnreadable: Story = {
  args: { status: "capture_unreadable" },
};
/** The status cannot be read: the failure is in the notices pane and the
 * tab's content does not move. */
export const Unavailable: Story = { args: { status: "unavailable" } };
/** The choice before the update: areas, then the years and modelos of filed
 * declarations, everything chosen to begin with. */
export const Choose: Story = { play: choose };
/** The whole history in one step: it has no stop and ends partly. */
export const WholeHistory: Story = { play: wholeHistory };
/** Getting data from AEAT: nothing blocks, the update goes on in view and ends in
 * its results. */
export const UpdateToResults: Story = { play: update };
/** The update goes on until it is stopped. */
export const Running: Story = { args: { run: "running" }, play: update };
/** the browser is missing: it is installed and the update goes on. */
export const BrowserMissing: Story = {
  args: { before: "browser_missing", shape: "fresh" },
  play: update,
};
/** AEAT access is not set up in the profile. */
export const AccessNotSetUp: Story = {
  args: { before: "access_missing" },
  play: update,
};
/** AEAT ends the session part-way: sign in again to carry on. */
export const SessionTimedOut: Story = {
  args: { run: "paused" },
  play: update,
};
/** Some parts could not be updated. */
export const PartialFailure: Story = {
  args: { run: "partial_failure", results: "failed" },
  play: update,
};
/** A part whose outcome could not be confirmed. */
export const UnknownOutcome: Story = {
  args: { run: "unknown", results: "unknown" },
  play: update,
};
/** AEAT had nothing new. */
export const NothingNew: Story = {
  args: { run: "nothing_found", results: "quiet" },
  play: update,
};
/** The panel over a long history: the years are one From–to range and the
 * modelos one menu, so the panel keeps its size and rows. */
export const ManyYears: Story = { args: { choices: "many" }, play: choose };
/** Nothing chosen: the panel says so in its footer and cannot start. */
export const NoneSelected: Story = {
  play: async (context) => {
    await choose(context);
    const words = translator(String(context.globals.locale ?? "en"));
    const body = await panel(context.canvasElement);
    const clear = await body.findAllByRole("button", {
      name: words("desktop.aeat_sync.choose.clear"),
    });
    const areas = clear[0];
    if (areas) await userEvent.click(areas);
    await body.findByText(words("desktop.aeat_sync.choose.none"));
  },
};
/** Asked from the profile: the panel opens with only the census chosen. */
export const CensusPreselected: Story = {
  args: { asked: { areas: ["census"] } },
};
/** The sign-in waits for approval on the phone, inside the panel. */
export const SigningIn: Story = { args: { before: "phone" }, play: update };
