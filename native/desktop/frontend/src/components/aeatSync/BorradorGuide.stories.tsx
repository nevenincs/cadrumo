import type { Meta, StoryObj } from "@storybook/react-vite";
import { useRef } from "react";
import { userEvent } from "storybook/test";
import {
  borradorGuideFixture,
  type BorradorGuideMode,
} from "@/dev/borradorGuideFixture";
import {
  SERVED_BORRADOR_IMPORT_YEARS,
  SERVED_RENTA_PAGE,
} from "@/dev/servedBorradorGuide";
import { inHomeTab } from "@/dev/catalogue/HomeFrame";
import { useStrings } from "../../shell/strings";
import { BorradorComparison } from "../modelo/workspace/BorradorComparison";
import { InlineNotices } from "../panes/SidePaneNotices";
import { BorradorGuide } from "./BorradorGuide";
import type { BorradorGuidePort } from "../../shell/borradorGuideContract";

// The guided way to the Renta draft: open the official Renta page in the
// person's own browser, then import the PDF they saved. The port is
// synthetic; opening the page and importing are recorded and change nothing.
// The page's address, the years and the refusal's sentence are the ones the
// backend serves, as recorded for the fixtures.

type Args = {
  mode: BorradorGuideMode;
  /** The page's address is not served. */
  noPage?: boolean;
  /** No filing year is served for an import. */
  noYears?: boolean;
  /** Boxes the import read but did not keep. */
  unowned?: number;
  /** Where the guide is drawn. */
  surface?: "aeat_data" | "renta";
};

const noop = () => undefined;

function Guide({
  mode,
  noPage,
  noYears,
  unowned,
  surface = "aeat_data",
  language,
}: Args & { language: string }) {
  const t = useStrings();
  const port = useRef<BorradorGuidePort | null>(null);
  port.current ??= borradorGuideFixture({ mode, language, say: noop, unowned });
  const guide = (
    <BorradorGuide
      port={port.current}
      profile="synthetic"
      page={noPage ? null : SERVED_RENTA_PAGE}
      years={
        noYears
          ? []
          : surface === "renta"
            ? SERVED_BORRADOR_IMPORT_YEARS.slice(0, 1)
            : SERVED_BORRADOR_IMPORT_YEARS
      }
      locale={language}
      titled={surface === "renta"}
      onOpenPage={noop}
      onImported={noop}
    />
  );
  // In the Renta declaration, beside the draft comparison, as the
  // declaration draws it: no status pane there, so its notices stand in it.
  if (surface === "renta")
    return (
      <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4">
        <BorradorComparison
          read={{ phase: "idle" }}
          onAsk={noop}
          locale={language}
        />
        <section className="flex flex-col gap-3 rounded-xl border border-border bg-card p-5">
          <InlineNotices>{guide}</InlineNotices>
        </section>
      </div>
    );
  // In the AEAT sync tab, in the Renta draft's area.
  return (
    <ul className="grid gap-3 p-4">
      <li className="flex flex-col gap-1.5 rounded-lg border bg-card p-3">
        <h3 className="text-base font-semibold text-foreground">
          {t("desktop.aeat_sync.area.borrador.name")}
        </h3>
        <p className="text-sm text-foreground">
          {t("desktop.aeat_sync.state.never_brought")}
        </p>
        {guide}
      </li>
    </ul>
  );
}

const meta: Meta<Args> = {
  title: "Pages/Home/AEAT sync/Borrador guide",
  id: "aeat-data-borrador-guide",
  component: Guide as never,
  // In Home's AEAT sync tab, unless the story is of the Renta declaration.
  decorators: [
    (Story, context) =>
      context.args.surface === "renta"
        ? Story()
        : inHomeTab("aeat-sync")(Story, context),
  ],
  render: (args, { globals }) => (
    <Guide {...args} language={String(globals.locale ?? "en")} />
  ),
  parameters: { fill: true, layout: "fullscreen" },
};
export default meta;
type Story = StoryObj<Args>;

const press = (canvas: HTMLElement, action: "open" | "import") => {
  const button = canvas.querySelector<HTMLButtonElement>(
    `[data-guide-action="${action}"]`,
  );
  return button ? userEvent.click(button) : Promise.resolve();
};
const openPage: NonNullable<Story["play"]> = ({ canvasElement }) =>
  press(canvasElement, "open");
const openAndImport: NonNullable<Story["play"]> = async ({ canvasElement }) => {
  await press(canvasElement, "open");
  await press(canvasElement, "import");
};

/** No draft imported yet: both steps are on offer. */
export const NoBorradorYet: Story = { args: { mode: "captured" } };
/** The Renta page was opened in the person's browser; the import is next. */
export const PageOpened: Story = {
  args: { mode: "captured" },
  play: openPage,
};
/** The saved PDF is being imported. */
export const Importing: Story = {
  args: { mode: "pending" },
  play: openAndImport,
};
/** The draft was imported, with the snapshot the import served. */
export const Imported: Story = {
  args: { mode: "captured" },
  play: openAndImport,
};
/** Imported, with boxes the revision does not declare left out. */
export const ImportedSomeUnkept: Story = {
  args: { mode: "captured", unowned: 3 },
  play: openAndImport,
};
/** Stored, but a newer draft is already the one in use. */
export const ImportedSuperseded: Story = {
  args: { mode: "captured_superseded" },
  play: openAndImport,
};
/** The same file was imported before and is still the one in use. */
export const AlreadyImported: Story = {
  args: { mode: "already_active" },
  play: openAndImport,
};
/** The same file was imported before and was discarded. */
export const ResolvedDiscarded: Story = {
  args: { mode: "resolved_discarded" },
  play: openAndImport,
};
/** The chosen PDF held no draft. */
export const NothingFound: Story = {
  args: { mode: "nothing_found" },
  play: openAndImport,
};
/** The application refused the PDF and said why. */
export const Refused: Story = {
  args: { mode: "refused" },
  play: openAndImport,
};
/** The import failed without a served reason. */
export const RefusedWithoutReason: Story = {
  args: { mode: "refused_bare" },
  play: openAndImport,
};
/** The host could not tell whether the import happened. */
export const Unknown: Story = {
  args: { mode: "unknown" },
  play: openAndImport,
};
/** The system file dialog could not open. */
export const PickFailed: Story = {
  args: { mode: "pick_failed" },
  play: openAndImport,
};
/** The host serves no address for the Renta page. */
export const NoPage: Story = { args: { mode: "captured", noPage: true } };
/** The host serves no filing year for an import. */
export const NoYear: Story = { args: { mode: "captured", noYears: true } };
/** In the Renta declaration, beside the draft comparison, for its year. */
export const InRentaComparison: Story = {
  args: { mode: "captured", surface: "renta" },
};
/** In the Renta declaration, after the import. */
export const InRentaComparisonImported: Story = {
  args: { mode: "captured", surface: "renta" },
  play: openAndImport,
};
