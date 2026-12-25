import type { Meta, StoryObj } from "@storybook/react-vite";
import { inHomeTab } from "@/dev/catalogue/HomeFrame";
import { STORY_READER, useLedgerPort } from "@/dev/LedgerStage";
import { useRef } from "react";
import { userEvent } from "storybook/test";
import {
  aeatSyncResultsFixture,
  type AeatSyncResultsMode,
} from "@/dev/aeatSyncResultsFixture";
import type { BorradorGuideMode } from "@/dev/borradorGuideFixture";
import type { AeatSyncResultsPort } from "../../shell/aeatSyncResults";
import { Results } from "./Results";

// The results of reading from AEAT: one summary for each kind of data, with
// the filed declarations beside the profile's records, the notification list
// and the Borrador import. The port is synthetic; a retry or an import is
// recorded and changes nothing.

type Args = {
  mode: AeatSyncResultsMode | "loading";
  picked?: "file" | "cancelled";
  imported?: BorradorGuideMode;
  /** Boxes the import read but did not keep. */
  unowned?: number;
};

const noop = () => undefined;

function Page({
  mode,
  picked,
  imported,
  unowned,
  language,
}: Args & { language: string }) {
  const port = useRef<AeatSyncResultsPort | null>(null);
  const ledger = useLedgerPort();
  port.current ??=
    mode === "loading"
      ? {
          ...aeatSyncResultsFixture("mixed", noop),
          results: () => new Promise(noop),
        }
      : aeatSyncResultsFixture(mode, noop, picked, imported, unowned, language);
  return (
    <div className="flex h-full min-h-0 w-full flex-col p-4">
      <Results
        port={port.current}
        profile="synthetic"
        language={language}
        onOpenExternal={noop}
        onReviewCensus={noop}
        messages={{
          port: port.current,
          profile: "synthetic",
          reader: STORY_READER,
          ledger,
          blocked: false,
          onOpenAccess: noop,
          onOpenExternal: noop,
          onDownload: noop,
        }}
      />
    </div>
  );
}

const meta: Meta<Args> = {
  title: "Pages/Home/AEAT sync/Results",
  id: "aeat-data-results",
  decorators: [inHomeTab("aeat-sync")],
  component: Page as never,
  render: (args, { globals }) => (
    <Page {...args} language={String(globals.locale ?? "en")} />
  ),
  parameters: { fill: true, layout: "fullscreen" },
};
export default meta;
type Story = StoryObj<Args>;

/** News, differences, a part that failed, unread notifications. */
export const Mixed: Story = { args: { mode: "mixed" } };
/** Everything read and nothing new. */
export const NothingNew: Story = { args: { mode: "quiet" } };
/** AEAT has nothing to show for any of it. */
export const NothingFound: Story = { args: { mode: "empty" } };
/** Each read failed for a different reason, with a retry. */
export const Failed: Story = { args: { mode: "failed" } };
/** The last read ended without a known answer. */
export const Unknown: Story = { args: { mode: "unknown" } };
/** The results cannot be read. */
export const Unavailable: Story = { args: { mode: "unavailable" } };
/** The results are being read. */
export const Loading: Story = { args: { mode: "loading" } };

const importPdf: NonNullable<Story["play"]> = async ({ canvasElement }) => {
  const button = canvasElement.querySelector<HTMLElement>(
    '[data-guide-action="import"]',
  );
  if (button) await userEvent.click(button);
};

/** A Borrador PDF was imported. */
export const BorradorImported: Story = {
  args: { mode: "mixed", picked: "file", imported: "captured" },
  play: importPdf,
};
/** The chosen file held no Borrador. */
export const BorradorNothingFound: Story = {
  args: { mode: "mixed", picked: "file", imported: "nothing_found" },
  play: importPdf,
};
/** The application refused the import, with its own sentence. */
export const BorradorRefused: Story = {
  args: { mode: "mixed", picked: "file", imported: "refused" },
  play: importPdf,
};

/** The import was stored, but a newer Borrador is already the one in use. */
export const BorradorCapturedSuperseded: Story = {
  args: { mode: "mixed", picked: "file", imported: "captured_superseded" },
  play: importPdf,
};
/** The same file was imported before and is still the one in use. */
export const BorradorAlreadyActive: Story = {
  args: { mode: "mixed", picked: "file", imported: "already_active" },
  play: importPdf,
};
/** The same file was imported before and has since been replaced. */
export const BorradorResolvedSuperseded: Story = {
  args: { mode: "mixed", picked: "file", imported: "resolved_superseded" },
  play: importPdf,
};
/** The same file was imported before and was discarded. */
export const BorradorResolvedDiscarded: Story = {
  args: { mode: "mixed", picked: "file", imported: "resolved_discarded" },
  play: importPdf,
};
/** Some boxes were read but not kept: the singular wording. */
export const BorradorOneUnowned: Story = {
  args: { mode: "mixed", picked: "file", imported: "captured", unowned: 1 },
  play: importPdf,
};
/** Several boxes were read but not kept: the plural wording. */
export const BorradorManyUnowned: Story = {
  args: {
    mode: "mixed",
    picked: "file",
    imported: "captured_superseded",
    unowned: 7,
  },
  play: importPdf,
};
