import type { Meta, StoryObj } from "@storybook/react-vite";
import { inHomeTab } from "@/dev/catalogue/HomeFrame";
import { DEMO_FILED_YEARS } from "@/dev/aeatSyncFixture";
import type { FiledRow } from "../../shell/aeatSyncResults";
import { FiledResults } from "./FiledResults";
import type { FiledRowActionView } from "../../shell/aeatSyncContract";

// The filed declarations with the reads of AEAT the backend offered on each
// row, in every state the host serves for them: not yet started, reading,
// brought, failed with its reason, and ended without a known answer. The
// rows are synthetic and an action changes nothing.

const DAY = 24 * 60 * 60 * 1000;
const ago = (days: number) => new Date(Date.now() - days * DAY).toISOString();
const year = DEMO_FILED_YEARS[0]!;

function row(
  key: string,
  period: string,
  actions: FiledRowActionView[],
): FiledRow {
  return {
    form: "303",
    year,
    period,
    match: "aeat_only",
    record: null,
    aeat: { seen_on: ago(1) },
    receipt: "not_confirmed",
    differences: [],
    key,
    actions,
  };
}

const view = (
  action: FiledRowActionView["action"],
  state: FiledRowActionView["state"],
  reason: FiledRowActionView["reason"] = null,
): FiledRowActionView => ({ action, state, reason });

const ROWS: FiledRow[] = [
  row("row-0", "1T", [
    view("recapture", "idle"),
    view("sources", "idle"),
    view("receipt", "idle"),
  ]),
  row("row-1", "2T", [
    view("recapture", "brought"),
    view("sources", "nothing_found"),
    view("receipt", "failed", "session_ended"),
  ]),
  row("row-2", "3T", [view("recapture", "idle"), view("receipt", "unknown")]),
];

const RUNNING: FiledRow[] = [
  row("row-0", "4T", [view("recapture", "idle"), view("receipt", "running")]),
];

const noAction = () => new Promise<void>(() => undefined);

const meta: Meta<typeof FiledResults> = {
  title: "Pages/Home/AEAT sync/Filed declarations",
  id: "aeat-data-filed-declarations",
  decorators: [inHomeTab("aeat-sync")],
  component: FiledResults,
  render: (args, { globals }) => (
    <div className="@container/aeat w-full p-4">
      <FiledResults {...args} language={String(globals.locale ?? "en")} />
    </div>
  ),
  args: { onAction: noAction },
  parameters: { fill: true, layout: "fullscreen" },
};
export default meta;
type Story = StoryObj<typeof FiledResults>;

/** Each row's reads: not started, brought, nothing found, failed with its
 * reason, and unknown, which asks before reading again. */
export const RowActions: Story = { args: { rows: ROWS } };
/** One read in progress holds every other row's reads. */
export const RowActionRunning: Story = {
  args: { rows: [...RUNNING, ...ROWS] },
};
/** An update goes on: no row read starts. */
export const RowActionsBlocked: Story = { args: { rows: ROWS, blocked: true } };
