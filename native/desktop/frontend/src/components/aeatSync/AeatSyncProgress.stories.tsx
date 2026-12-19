import type { Meta, StoryObj } from "@storybook/react-vite";
import { useRef } from "react";
import {
  aeatSyncRunFixture,
  type AeatSyncRunMode,
} from "@/dev/aeatSyncRunFixture";
import { inHomeTab } from "@/dev/catalogue/HomeFrame";
import { useAeatSyncRun, type AeatSyncRunPort } from "../../shell/aeatSyncRun";
import { AeatSyncRunView } from "./AeatSyncProgress";

// The update from AEAT as it goes, over the scenario port's demo run: under
// way, partly failed, an outcome that could not be confirmed, nothing new,
// stopping, stopped, the AEAT session timing out, all done, and the whole
// history in one step, which has no stop, under way and ended partly. Stop, a
// retry and the sign-in resume move the demo along so each can be followed.
// Drawn in Home's AEAT sync tab, as the tab draws it while an update runs.

const noop = () => undefined;

function Progress({ mode }: { mode: AeatSyncRunMode }) {
  const port = useRef<AeatSyncRunPort | null>(null);
  port.current ??= aeatSyncRunFixture(mode, noop);
  return (
    <AeatSyncRunView run={useAeatSyncRun(port.current, "synthetic", true)} />
  );
}

const meta: Meta<typeof Progress> = {
  title: "Pages/Home/AEAT sync/Update under way",
  id: "aeat-data-bringing",
  component: Progress,
  decorators: [inHomeTab("aeat-sync")],
  render: (args) => <Progress key={args.mode} {...args} />,
  parameters: { fill: true, layout: "fullscreen" },
};
export default meta;
type Story = StoryObj<typeof Progress>;

export const Running: Story = { args: { mode: "running" } };
export const PartialFailure: Story = { args: { mode: "partial_failure" } };
export const UnknownOutcome: Story = { args: { mode: "unknown" } };
export const NothingFound: Story = { args: { mode: "nothing_found" } };
export const Stopping: Story = { args: { mode: "stopping" } };
export const Stopped: Story = { args: { mode: "stopped" } };
export const SessionEndedPaused: Story = { args: { mode: "paused" } };
export const AllDone: Story = { args: { mode: "done" } };
export const DocumentsAndSkippedReads: Story = {
  args: { mode: "documents_and_skipped" },
};
export const WholeHistoryRunning: Story = { args: { mode: "whole_history" } };
export const WholeHistoryPartial: Story = {
  args: { mode: "whole_history_partial" },
};
