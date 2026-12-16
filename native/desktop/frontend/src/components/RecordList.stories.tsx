import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { userEvent, waitFor } from "storybook/test";
import {
  AVAILABLE,
  FIXTURE_RECORDS,
  MISSING,
  UNREADABLE,
  generatedBatches,
} from "@/dev/fixtures/logs";
import type { LogRecord, LogSourceStates } from "../ipc/contract";
import { useStrings } from "../shell/strings";
import { ContextMenu } from "./ContextMenu";
import { DEFAULT_FILTERS, type RecordFilters } from "../shell/records";
import { RecordList } from "./RecordList";

// The log view over fixed records, in every state its source can be in.
type Args = {
  records: LogRecord[] | null;
  sourceStates: LogSourceStates | "unavailable" | null;
  dropped: number;
  filters: RecordFilters;
};

function View({ records, sourceStates, dropped, filters: initial }: Args) {
  const [filters, setFilters] = useState(initial);
  return (
    <div className="flex h-dvh flex-col">
      <RecordList
        records={records}
        sourceStates={sourceStates}
        dropped={dropped}
        counts={{
          errors: (records ?? []).filter(
            (record) => record.level === "ERROR" || record.level === "CRITICAL",
          ).length,
          warnings: (records ?? []).filter(
            (record) => record.level === "WARNING",
          ).length,
        }}
        filters={filters}
        setFilters={setFilters}
        onLevelChange={(minLevel) =>
          setFilters((current) => ({ ...current, minLevel }))
        }
        onMenu={() => undefined}
        shown
      />
    </div>
  );
}

const meta = {
  title: "Components/Shell/Log view",
  id: "shell-log-view",
  parameters: { fill: true },
  args: {
    records: [...FIXTURE_RECORDS],
    sourceStates: AVAILABLE,
    dropped: 0,
    filters: { ...DEFAULT_FILTERS, minLevel: 0 },
  },
  render: (args: Args) => <View {...args} />,
} satisfies Meta<Args>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Records: Story = {};

export const RecordsLost: Story = {
  name: "Records lost to overflow",
  args: { dropped: 3 },
};

export const Filtered: Story = {
  args: {
    filters: {
      text: "",
      minLevel: 2,
      hiddenSources: ["host"],
      logger: FIXTURE_RECORDS.find((record) => record.logger)?.logger ?? null,
    },
  },
};

export const NothingMatches: Story = {
  args: { filters: { ...DEFAULT_FILTERS, text: "no such record" } },
};

export const Empty: Story = { args: { records: [] } };

export const Waiting: Story = {
  name: "Before the host answers",
  args: { records: null, sourceStates: null },
};

export const FileMissing: Story = {
  args: { records: [], sourceStates: MISSING },
};

/** The toolbar's status chip opened: what each source's state is. */
export const FileUnreadable: Story = {
  args: { records: [], sourceStates: UNREADABLE },
  play: async ({ canvasElement }) => {
    const chip = await waitFor(() => {
      const found =
        canvasElement.querySelector<HTMLElement>(".log-source-chip");
      if (!found) throw new Error("no status chip yet");
      return found;
    });
    await userEvent.click(chip);
  },
};

export const HostUnavailable: Story = {
  args: { records: [], sourceStates: "unavailable" },
};

export const TenThousand: Story = {
  name: "Ten thousand records",
  args: {
    records: generatedBatches(10_000).flatMap((batch) => batch.records),
  },
};

function WithMenu(args: Args) {
  const t = useStrings();
  return (
    <>
      <View {...args} />
      <ContextMenu
        label={t("desktop.palette.actions")}
        at={{ x: 320, y: 120 }}
        choose={() => undefined}
        items={[
          {
            id: "copy",
            label: t("desktop.menu.copy_line"),
            icon: "copy",
            enabled: true,
          },
          {
            id: "visible",
            label: t("desktop.menu.copy_visible"),
            icon: "copyAll",
            enabled: true,
          },
          { separator: true },
          {
            id: "level",
            label: t("desktop.menu.only_level", { level: "WARNING" }),
            icon: "filter",
            enabled: true,
          },
          {
            id: "logger",
            label: t("desktop.menu.only_logger", { logger: "tui.app" }),
            icon: "filter",
            enabled: false,
          },
        ]}
      />
    </>
  );
}

export const Menu: Story = {
  name: "Record menu",
  render: (args) => <WithMenu {...args} />,
};
