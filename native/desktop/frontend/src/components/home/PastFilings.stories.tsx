import type { Meta, StoryObj } from "@storybook/react-vite";
import { useEffect, useRef, useState } from "react";
import { modeloFixture, type ModeloShape } from "@/dev/modeloFixture";
import type { FiledRow } from "../../shell/aeatSyncResults";
import type { ModeloPort } from "../../shell/modelo";
import type { OutputLanguage } from "../../shell/modeloContract/modelo";
import type {
  ModeloDeclarationListRowV1 as Row,
  ModeloDeclarationsListProjectionV1 as List,
} from "../../shell/modeloContract/modeloDeclarations";
import { translator } from "../../shell/strings";
import { SidePaneNoticesProvider } from "../panes/SidePaneNotices";
import { PastFilings, type PastFilingsMemory } from "./PastFilings";
import { isPastFiling } from "./pastFilings/pastFilingsRows";

// The past filings browser over the declarations list the application read
// for a synthetic taxpayer. That taxpayer filed little, so the stories that
// show a history lay synthetic filing states over rows the list already
// holds, and synthetic AEAT sync matches beside them; they are design
// evidence only.

const noop = () => undefined;
const DAY = 24 * 60 * 60 * 1000;
const ago = (days: number) => new Date(Date.now() - days * DAY).toISOString();

/** The rows of the list given a filing state of their own. */
type Lay = (row: Row, index: number) => Row;

const recorded = (row: Row, aeat: Row["aeat_submission_state"]): Row => ({
  ...row,
  group: "recorded",
  group_words: "Recorded as filed",
  state: "recorded",
  state_words: "Recorded as filed",
  local_filing_state: "ready_to_file",
  aeat_submission_state: aeat,
  next_step: null,
  next_step_words: null,
  due_words: null,
  due_tone: null,
  blocking_count: 0,
});

/** A history over three filing years: every dated row of the list recorded
 * as filed, the AEAT side said in each state it can be. */
const history: Lay = (row, index) =>
  row.filing_year === null
    ? row
    : recorded(
        row,
        (
          [
            "justificante_verified",
            "accepted",
            "submitted_observed",
            "not_observed",
          ] as const
        )[index % 4]!,
      );

/** Filed here, the AEAT side not seen yet. */
const pending: Lay = (row) =>
  row.filing_year === null ? row : recorded(row, "not_observed");

/** Filed here and at the AEAT, where the two disagree on some. */
const mismatch: Lay = (row, index) =>
  row.filing_year === null
    ? row
    : {
        ...recorded(row, "accepted"),
        evidence_conflicted: index % 3 === 0,
        aeat_needs_check: index % 3 === 0,
      };

/** Nothing filed: the list's filed rows taken out. */
const nothingFiled = (list: List): List => ({
  ...list,
  rows: list.rows.filter((row) => !isPastFiling(row)),
});

function laid(port: ModeloPort, lay: Lay | null, limit: number): ModeloPort {
  return {
    ...port,
    async declarations(language) {
      const list = await port.declarations(language);
      if (lay === null) return nothingFiled(list);
      return {
        ...list,
        rows: list.rows.map((row, index) =>
          index < limit ? lay(row, index) : row,
        ),
      };
    },
  };
}

/** What the AEAT sync results would say of the filed rows, in turn. */
function filedFor(
  rows: readonly Row[],
  matches: readonly FiledRow["match"][],
): FiledRow[] {
  return rows
    .filter((row) => row.filing_year !== null && isPastFiling(row))
    .map((row, index) => {
      // A row the AEAT was not seen to hold is only in the records; one it
      // holds with no local work only at the AEAT.
      const match: FiledRow["match"] =
        row.group === "aeat_unlinked"
          ? "aeat_only"
          : row.aeat_submission_state === null ||
              row.aeat_submission_state === "not_observed"
            ? "local_only"
            : matches[index % matches.length]!;
      return {
        form: row.modelo,
        year: row.filing_year!,
        period:
          row.period_code === null || row.period_code === "0A"
            ? null
            : row.period_code,
        match,
        record:
          match === "aeat_only"
            ? null
            : { status: "marked_filed", on: ago(30 + index) },
        aeat: match === "local_only" ? null : { seen_on: ago(2) },
        receipt:
          match === "matched" && index % 2 === 0
            ? "confirmed"
            : "not_confirmed",
        differences: match === "differing" ? ["status"] : [],
        key: null,
        actions: [],
      };
    });
}

type Scenario =
  | "fixture"
  | "history"
  | "pending"
  | "mismatch"
  | "empty"
  | "failed"
  | "reading";

const SHAPES: Partial<Record<Scenario, ModeloShape>> = {
  pending: "related-filings",
  failed: "unavailable",
  reading: "slow",
};
const LAYS: Partial<Record<Scenario, Lay | null>> = {
  history,
  pending,
  mismatch,
  empty: null,
};
const MATCHES: Partial<Record<Scenario, FiledRow["match"][]>> = {
  history: ["matched", "matched", "differing"],
  pending: ["local_only"],
  mismatch: ["differing", "matched", "matched"],
};

type Args = {
  scenario?: Scenario;
  /** Drawn on its own, with no page panes around it. */
  alone?: boolean;
  language?: OutputLanguage;
};

function Browser({ scenario = "fixture", alone, language = "en" }: Args) {
  const [filtersPlace, setFiltersPlace] = useState<HTMLElement | null>(null);
  const [noticesPlace, setNoticesPlace] = useState<HTMLElement | null>(null);
  const memory = useRef<PastFilingsMemory>({});
  const port = useRef<ModeloPort | null>(null);
  if (port.current === null) {
    const fixture = modeloFixture({
      say: noop,
      translate: translator,
      wait: async () => undefined,
      signedIn: () => true,
      shape: SHAPES[scenario] ?? "fixture",
    });
    const lay = LAYS[scenario];
    port.current = lay === undefined ? fixture : laid(fixture, lay, 24);
  }
  const source = port.current;
  // The synthetic AEAT sync results, laid over the list the browser reads.
  const [filed, setFiled] = useState<FiledRow[] | null>(null);
  useEffect(() => {
    const matches = MATCHES[scenario];
    if (!matches) return;
    let live = true;
    void source.declarations(language).then((list) => {
      if (live) setFiled(filedFor(list.rows, matches));
    });
    return () => {
      live = false;
    };
  }, [source, scenario, language]);
  const content = (
    <PastFilings
      port={source}
      reader="synthetic"
      withheld={null}
      language={language}
      shown
      memory={memory}
      filed={filed}
      filtersPlace={alone ? undefined : filtersPlace}
      onOpen={noop}
    />
  );
  if (alone)
    return (
      <div className="mx-auto flex h-full min-h-0 w-full max-w-page flex-col">
        {content}
      </div>
    );
  // As the Home page draws it: the filters in its start pane, its notices in
  // its status pane, the list at the page's width between them.
  return (
    <SidePaneNoticesProvider place={noticesPlace}>
      <div className="flex h-full min-h-0">
        <aside
          ref={setFiltersPlace}
          className="w-56 shrink-0 overflow-y-auto border-e border-border"
        />
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <div className="mx-auto flex min-h-0 w-full max-w-page flex-1 flex-col">
            {content}
          </div>
        </div>
        <aside
          ref={setNoticesPlace}
          className="flex w-72 shrink-0 flex-col gap-2 overflow-y-auto border-s border-border p-3"
        />
      </div>
    </SidePaneNoticesProvider>
  );
}

const meta: Meta<typeof Browser> = {
  title: "Shell/Home/Past filings",
  component: Browser,
  render: (args, { globals }) => (
    <Browser
      {...args}
      language={String(globals.locale ?? "en") as OutputLanguage}
    />
  ),
  parameters: { fill: true, layout: "fullscreen" },
};
export default meta;
type Story = StoryObj<typeof Browser>;

/** The fixture as read: one return the AEAT holds that no local work links
 * to. */
export const AsRead: Story = { args: { scenario: "fixture" } };
/** Several filing years, each row's own record beside what the AEAT showed
 * and how the two match. */
export const SeveralYears: Story = { args: { scenario: "history" } };
/** Recorded as filed here; the AEAT side not seen yet, nothing confirmed. */
export const FiledHereAeatPending: Story = { args: { scenario: "pending" } };
/** Filed here and at the AEAT, where some disagree. */
export const MismatchWithAeat: Story = { args: { scenario: "mismatch" } };
export const Empty: Story = { args: { scenario: "empty" } };
export const Failed: Story = { args: { scenario: "failed" } };
export const Reading: Story = { args: { scenario: "reading" } };
/** On its own, where no page gives it panes: the filters keep a column
 * beside the list and the notices one after it. */
export const WithoutPanes: Story = {
  args: { scenario: "history", alone: true },
};
