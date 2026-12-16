import type { Meta, StoryObj } from "@storybook/react-vite";
import { useEffect, useMemo } from "react";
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
};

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
  language,
}: Args & { language: string }) {
  const ready = useMemo(() => ({ current: false }), []);
  const ports = useMemo(() => {
    const running = aeatSyncRunFixture("idle", noop);
    return {
      status: aeatSyncFixture(
        status,
        noop,
        () => running.begin(run),
        () => running.begin("whole_history_partial"),
      ),
      running,
      results: aeatSyncResultsFixture(results, noop),
      prepare: aeatSyncPrepareFixture(before, {
        browserReady: () => ready.current,
      }),
    };
  }, [status, before, run, results, ready]);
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
        onOpenAeat={noop}
        onOpenExternal={noop}
        onReviewCensus={noop}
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
  },
  render: (args, { globals }) => (
    <Screen
      key={`${args.status}${args.before}${args.run}${args.results}${args.shape}`}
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

/** The whole history in one step, chosen in the panel beside its warning
 * that it cannot be stopped. */
const wholeHistory: NonNullable<Story["play"]> = async (context) => {
  await choose(context);
  const words = translator(String(context.globals.locale ?? "en"));
  const body = await panel(context.canvasElement);
  await userEvent.click(
    await body.findByRole("checkbox", {
      name: new RegExp(words("desktop.aeat_sync.whole.action")),
    }),
  );
  const confirm = await body.findByRole("button", {
    name: words("desktop.aeat_sync.get"),
  });
  await waitFor(() => expect(confirm).toBeEnabled());
  await userEvent.click(confirm);
};

/** What was brought and when, with the AEAT sync button. */
export const Overview: Story = {};
/** Nothing was ever brought. */
export const NeverBrought: Story = { args: { status: "never" } };
/** The saved Borrador cannot be used: its standing and the count of what
 * the host refused. */
export const BorradorCaptureRefused: Story = {
  args: { status: "capture_refused" },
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
