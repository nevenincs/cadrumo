import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DataGrid } from "@/components/ui/data-grid";
import { DataGridText } from "@/components/ui/data-grid-text";
import {
  type DataGridHandle,
  type GridColumn,
  type GridRow,
} from "@/components/ui/dataGridTypes";
import { EmptyState } from "@/components/ui/empty";
import { Icon } from "@/components/ui/icon";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@/components/ui/segmented-control";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/components/ui/cn";
import { AeatSyncButton } from "../../aeatSync/AeatSyncButton";
import { PaneHeader, type PaneControl } from "../../PaneHeader";
import {
  PageSidePaneFrame,
  SidePaneToggles,
  usePageSidePanes,
} from "../../panes/PageSidePanes";
import { SidePaneNotices } from "../../panes/SidePaneNotices";
import { isProfileStep, type LedgerProfileStep } from "../../../shell/ledger";
import type { ModeloPort } from "../../../shell/modelo";
import { modeloWritesFor } from "../../../shell/modeloWriteHolds";
import type { OutputLanguage } from "../../../shell/modeloContract/modelo";
import type {
  DeclarationListGroup,
  ModeloDeclarationListRowV1 as Row,
} from "../../../shell/modeloContract/modeloDeclarations";
import { useStrings, type Translate } from "../../../shell/strings";
import { aeatWords, rowMark } from "./declarationsWords";
import {
  NewDeclarationDialog,
  type DeclarationReturn,
  type NewDeclarationStart,
} from "./NewDeclarationDialog";
import { DEADLINE_TONE } from "../workspace/Marks";
import { AeatFilingDialog } from "./AeatFilingDialog";
import { ModeloMark } from "./ModeloMark";
import { RelatedFilingsDialog } from "./RelatedFilingsDialog";
import { useDeclarationsList, type ListMemory } from "./useDeclarationsList";
import type { KeptWorkspaceRead } from "../workspace/keptRead";

/** What the page keeps of itself while it is put away for a declaration:
 * the list as read, and how it was looked at. Held in memory only. */
export type DeclarationsMemory = ListMemory &
  KeptWorkspaceRead & {
    view?: View;
    sort?: SortState;
    query?: string;
    collapsed?: ReadonlySet<string>;
    /** The row a declaration was opened from, which takes the keyboard when
     * the list comes back. */
    returnTo?: string;
    /** The declaration being made when a profile step took the person away,
     * reopened when they come back for it. */
    reopen?: NewDeclarationStart;
  };

/** A piece of the page's state that outlives the page in its memory. */
function useKept<K extends "view" | "sort" | "query" | "collapsed">(
  memory: RefObject<DeclarationsMemory>,
  key: K,
  initial: NonNullable<DeclarationsMemory[K]>,
) {
  const [value, setValue] = useState<NonNullable<DeclarationsMemory[K]>>(
    () => memory.current[key] ?? initial,
  );
  const set = (
    next:
      | NonNullable<DeclarationsMemory[K]>
      | ((
          held: NonNullable<DeclarationsMemory[K]>,
        ) => NonNullable<DeclarationsMemory[K]>),
  ) =>
    setValue((held) => {
      const value = typeof next === "function" ? next(held) : next;
      memory.current[key] = value;
      return value;
    });
  return [value, set] as const;
}

// The status pane's default, least and most in rem, and the most of the page's
// width it takes; the list keeps at least `TAB_LEAST` rem beside it. It starts
// shown from a page 64 rem wide, until the person chooses.
const STATUS_PANE = { size: 20, min: 14, max: 30, share: 0.35, opens: 64 };
const TAB_LEAST = 24;

type View = "todo" | "recorded" | "all";
/** Work order is the read model's own, in its groups; the others are flat
 * and are the page's columns. */
type Sort = "work_order" | (typeof SORT_COLUMNS)[number];
type SortState = { key: Sort; direction: "asc" | "desc" };
const VIEWS = ["todo", "recorded", "all"] as const;
const SORT_COLUMNS = [
  "modelo",
  "declaration",
  "deadline",
  "state",
  "result",
] as const;
const SORTS = ["work_order", ...SORT_COLUMNS] as const;
const isSortColumn = (id: string): id is (typeof SORT_COLUMNS)[number] =>
  (SORT_COLUMNS as readonly string[]).includes(id);

const collator = new Intl.Collator(undefined, { numeric: true });
/** What a row is ranked by under a column; a row without one goes last,
 * whichever way the column is sorted. */
const SORT_VALUES: Record<
  (typeof SORT_COLUMNS)[number],
  (row: Row) => string | null
> = {
  modelo: (row) => row.modelo,
  declaration: (row) => row.modelo_title,
  deadline: (row) => row.deadline,
  state: (row) => row.state_words,
  result: (row) => row.result_words,
};

const VIEW_KEYS: Record<View, string> = {
  todo: "workspace.declarations.list.filter.todo",
  recorded: "workspace.declarations.list.filter.recorded",
  all: "workspace.declarations.list.filter.all",
};

/** A text as its comparable words: case, accents and punctuation dropped, so
 * "3.er" and "3er" are one word. */
const foldWords = (text: string): string[] =>
  text
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .toLocaleLowerCase()
    .replace(/[^\p{L}\p{N}\s]/gu, "")
    .split(/\s+/)
    .filter(Boolean);

const inView = (view: View, row: Row) =>
  view === "all" || (view === "recorded") === (row.group === "recorded");

/** What choosing a row does, as the read model says: open its local
 * declaration, open the AEAT's return to read, start one, or say why it
 * has no step of its own. */
function rowAction(
  row: Row,
): "open" | "aeat" | "start" | "help" | "related" | null {
  if (row.related_filings.length > 1) return "related";
  if (row.opens_local_work && row.work_unit_id !== null) return "open";
  if (row.opens_aeat_filing) return "aeat";
  if (row.next_step === "start") return "start";
  return row.help_words ? "help" : null;
}

/** Under the title: the period, or for a row without one what the read
 * model advises. */
const subline = (row: Row) => row.period_words ?? row.advice_words;

function columns(t: Translate): GridColumn<Row>[] {
  return [
    {
      id: "modelo",
      header: t("workspace.declarations.list.column.modelo"),
      width: 5.5,
      sortable: true,
      cell: (row) => <ModeloMark modelo={row.modelo} />,
    },
    {
      id: "declaration",
      header: t("workspace.declarations.list.column.declaration"),
      width: 14,
      grow: 1,
      sortable: true,
      cell: (row) => (
        <span className="flex min-w-0 flex-col py-2">
          <DataGridText className="text-base font-medium">
            {row.modelo_title}
          </DataGridText>
          {subline(row) && (
            <DataGridText className="text-sm text-muted-foreground">
              {subline(row) ?? ""}
            </DataGridText>
          )}
          <RowNotes notes={row.calculation_notes} t={t} />
          {row.related_filings.length > 1 && (
            <DataGridText className="text-xs text-muted-foreground">
              {`${t("workspace.declarations.related_filings.title")} · ${row.related_filings.map((entry) => entry.kind_words).join(" · ")}`}
            </DataGridText>
          )}
        </span>
      ),
    },
    {
      id: "deadline",
      header: t("workspace.declarations.list.column.deadline"),
      width: 16,
      sortable: true,
      cell: (row) => (
        // The read model's deadline sentence already names the date; a row
        // it does not word keeps the bare deadline.
        <span className="flex min-w-0 flex-col">
          {row.due_words ? (
            <DataGridText
              className={cn(
                "text-sm",
                row.due_tone ? DEADLINE_TONE[row.due_tone] : undefined,
              )}
            >
              {row.due_words}
            </DataGridText>
          ) : row.deadline_text ? (
            <DataGridText className="text-sm text-muted-foreground">
              {row.deadline_text}
            </DataGridText>
          ) : null}
        </span>
      ),
    },
    {
      id: "state",
      header: t("workspace.declarations.list.column.state"),
      width: 12,
      grow: 1,
      sortable: true,
      cell: (row) => <StateCell row={row} t={t} />,
    },
    {
      id: "result",
      header: t("workspace.declarations.list.column.result"),
      width: 10,
      sticky: "end",
      align: "end",
      sortable: true,
      cell: (row) =>
        row.result_words ? (
          <DataGridText className="text-sm text-muted-foreground">
            {row.result_words}
          </DataGridText>
        ) : null,
    },
  ];
}

/** What the row's current calculation noted that withholds nothing, as the
 * read model words it: the first on the row, every one in its tooltip. */
function RowNotes({ notes, t }: { notes: readonly string[]; t: Translate }) {
  const first = notes[0];
  if (first === undefined) return null;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="declarations-row-notes flex min-w-0 items-center gap-1 text-xs text-muted-foreground">
          <span
            role="img"
            aria-label={t("desktop.declarations.notes.label")}
            className="inline-flex shrink-0"
          >
            <Icon name="info" size="xs" className="text-faint" />
          </span>
          <DataGridText>{first}</DataGridText>
          {notes.length > 1 && <Badge variant="count">{notes.length}</Badge>}
        </span>
      </TooltipTrigger>
      <TooltipContent className="flex-col items-start">
        {notes.map((note, index) => (
          <span key={index}>{note}</span>
        ))}
      </TooltipContent>
    </Tooltip>
  );
}

function StateCell({ row, t }: { row: Row; t: Translate }) {
  const mark = rowMark(row);
  const aeat = aeatWords(t, row);
  return (
    <span className="flex min-w-0 flex-col py-2">
      <span className="flex min-w-0 items-center gap-1 text-sm font-medium">
        {mark && (
          <Icon
            name={mark.icon}
            size="xs"
            className={cn("shrink-0", mark.tone)}
          />
        )}
        <DataGridText>{row.state_words}</DataGridText>
        {row.blocking_count > 0 && (
          <Tooltip>
            <TooltipTrigger asChild>
              <Badge variant="count" tabIndex={-1}>
                {row.blocking_count}
              </Badge>
            </TooltipTrigger>
            {row.next_step_words && (
              <TooltipContent>{row.next_step_words}</TooltipContent>
            )}
          </Tooltip>
        )}
      </span>
      {row.next_step_words && (
        <DataGridText className="text-sm text-muted-foreground">
          {row.next_step_words}
        </DataGridText>
      )}
      {aeat && (
        <DataGridText className="text-xs text-muted-foreground">
          {aeat}
        </DataGridText>
      )}
    </span>
  );
}

/**
 * The Declarations page: every declaration of the profile in the read
 * model's work order, and the dialog that starts a new one. Each row says
 * what the read model says of it; opening one hands its work unit to the
 * shell, which shows the workspace.
 */
export function DeclarationsPage({
  port,
  reader,
  withheld,
  language,
  shown,
  page,
  pane,
  memory,
  onOpen,
  onAeatSync,
  onProfileStep,
}: {
  port: ModeloPort;
  /** Whose declarations, or null while the account withholds them. */
  reader: string | null;
  /** What stands in the page while the account withholds them. */
  withheld: ReactNode;
  language: OutputLanguage;
  shown: boolean;
  page: RefObject<HTMLElement | null>;
  /** The pane's title and controls, which the page's header carries. */
  pane: {
    title: string;
    controls: PaneControl[];
    onToggleMaximize(): void;
  };
  /** What the page keeps of itself while a declaration is open, for one
   * profile. */
  memory: RefObject<DeclarationsMemory>;
  /** Opens one declaration's workspace. */
  onOpen(workUnitId: string): void;
  /** Asks the window's AEAT sync page to update what the AEAT has as filed;
   * absent where the window has no such page. */
  onAeatSync?: () => void;
  /** Takes the profile step a refusal served here to the profile page, with
   * the declaration being made when one was; absent where the window has no
   * profile page to take it to. */
  onProfileStep?: (step: LedgerProfileStep, back?: DeclarationReturn) => void;
}) {
  const t = useStrings();
  const panes = usePageSidePanes({
    start: null,
    end: {
      ...STATUS_PANE,
      preference: "declarations.status",
      label: t("desktop.declarations.panes.status"),
      resizeLabel: t("desktop.declarations.panes.status_resize"),
    },
    contentLeast: TAB_LEAST,
  });
  const { read, reread } = useDeclarationsList(
    port,
    reader,
    language,
    shown,
    memory,
  );
  const ownedMemory = memory.current;
  const activeOwner = useRef<{
    reader: string | null;
    memory: DeclarationsMemory;
  } | null>(null);
  useLayoutEffect(() => {
    activeOwner.current = { reader, memory: ownedMemory };
    return () => {
      activeOwner.current = null;
    };
  }, [reader, ownedMemory]);
  const [view, setView] = useKept(memory, "view", "todo" as View);
  const [sort, setSort] = useKept(memory, "sort", {
    key: "work_order",
    direction: "asc",
  } as SortState);
  const [query, setQuery] = useKept(memory, "query", "");
  const [collapsed, setCollapsed] = useKept(
    memory,
    "collapsed",
    new Set<string>() as ReadonlySet<string>,
  );
  const [aeatRow, setAeatRow] = useState<Row | null>(null);
  const [relatedSelection, setRelatedSelection] = useState<{
    reader: string | null;
    memory: DeclarationsMemory;
    row: Row;
  } | null>(null);
  const relatedRow =
    relatedSelection?.reader === reader &&
    relatedSelection.memory === ownedMemory
      ? relatedSelection.row
      : null;
  const [creating, setCreating] = useState<NewDeclarationStart | null | false>(
    false,
  );
  // Back from the profile for the declaration that was being made: its
  // choice opens again where it was left.
  useEffect(() => {
    const reopen = ownedMemory.reopen;
    if (reopen === undefined) return;
    delete ownedMemory.reopen;
    setCreating(reopen);
  }, [ownedMemory]);
  const list = read.list;
  const rows = useMemo(() => list?.rows ?? [], [list]);
  const cols = useMemo(() => columns(t), [t]);
  // The counts are the read model's: what is owed, and apart from it what
  // the profile cannot yet say is owed.
  const todo = list?.pending_count ?? 0;
  const undetermined = list?.undetermined_count_words ?? null;
  const [help, setHelp] = useState<Row | null>(null);
  // The list is whole only when every zone and source it reads was read.
  const complete =
    list !== null &&
    [...list.zones, ...list.sources].every(
      (part) => part.availability === "available",
    );

  const shownRows = useMemo(() => {
    // Every typed word must be found, in any order, in the modelo, its title
    // or its period words, ignoring case, accents and punctuation.
    const words = foldWords(query);
    const found = rows.filter((row) => {
      if (!inView(view, row)) return false;
      if (words.length === 0) return true;
      const haystack = foldWords(
        [row.modelo, row.modelo_title, row.period_words ?? ""].join(" "),
      ).join(" ");
      return words.every((word) => haystack.includes(word));
    });
    if (sort.key === "work_order") return found;
    const value = SORT_VALUES[sort.key];
    const sign = sort.direction === "asc" ? 1 : -1;
    // A row without a value goes last: a row without a deadline is not due
    // first.
    return [...found].sort((a, b) => {
      const [x, y] = [value(a), value(b)];
      return x === null || y === null
        ? Number(x === null) - Number(y === null)
        : sign * collator.compare(x, y);
    });
  }, [rows, view, sort, query]);

  const gridRows = useMemo(() => {
    const data = (row: Row): GridRow<Row> => ({
      kind: "data",
      key: row.key,
      data: row,
    });
    if (sort.key !== "work_order") return shownRows.map(data);
    // A view with no declarations has no group headers either: the grid then
    // says why it is empty, which a lone header would hide.
    if (shownRows.length === 0) return [];
    // Groups in the order the read model lists their first row.
    const groups = new Map<DeclarationListGroup, Row[]>();
    for (const row of shownRows)
      groups.set(row.group, [...(groups.get(row.group) ?? []), row]);
    return [...groups].flatMap(([group, members]) => {
      const key = `group:${group}`;
      const closed = collapsed.has(key);
      return [
        {
          kind: "section",
          key,
          label: members[0]?.group_words ?? "",
          collapsed: closed,
          summary: <span className="tabular-nums">{members.length}</span>,
        } satisfies GridRow<Row>,
        ...(closed ? [] : members.map(data)),
      ];
    });
  }, [shownRows, sort, collapsed]);

  const byKey = useMemo(
    () => new Map(rows.map((row) => [row.key, row])),
    [rows],
  );
  // Back from a declaration, the keyboard returns to the row it was opened
  // from, once that row is drawn; the list's place is not lost.
  const grid = useRef<DataGridHandle>(null);
  useEffect(() => {
    const key = ownedMemory.returnTo;
    if (key === undefined || !gridRows.some((row) => row.key === key)) return;
    delete ownedMemory.returnTo;
    grid.current?.scrollToKey(key, "center");
    grid.current?.focusCell(key);
  }, [gridRows, ownedMemory]);
  const activate = (key: string) => {
    const row = byKey.get(key);
    if (!row) return;
    const action = rowAction(row);
    setHelp(null);
    if (action === "related")
      setRelatedSelection({ reader, memory: ownedMemory, row });
    else if (action === "open" && row.work_unit_id) {
      ownedMemory.returnTo = key;
      onOpen(row.work_unit_id);
    } else if (action === "aeat") setAeatRow(row);
    else if (action === "help") {
      setHelp(row);
      if (panes.end && !panes.end.open)
        panes.end.control.setOpen(!panes.end.open);
    } else if (action === "start")
      setCreating({
        modelo: row.modelo,
        period:
          row.filing_year !== null && row.period_code !== null
            ? { filing_year: row.filing_year, code: row.period_code }
            : null,
      });
  };

  // Nothing to do is said only of a whole list; otherwise an empty list is
  // just what was listed.
  const emptyText =
    query.trim() !== ""
      ? t("workspace.declarations.list.no_match", { query: query.trim() })
      : complete && view === "todo"
        ? t("workspace.declarations.list.all_recorded")
        : t("workspace.declarations.list.none_listed");

  let body: ReactNode;
  if (reader === null) body = withheld;
  else if (read.phase === "failed") {
    // A refusal the backend worded is shown as served, with the profile step
    // it offers; only a failure with no words of its own reads generically.
    const { refusal_words: words, next_step: step } = read.failure;
    const profileStep =
      step && isProfileStep(step) && onProfileStep ? step : null;
    body = (
      <EmptyState
        className="declarations-failed"
        icon="alert"
        description={
          <span role="alert">
            {words ?? t("desktop.declarations.read_failed")}
          </span>
        }
      >
        {profileStep && (
          <Button onClick={() => onProfileStep?.(profileStep)}>
            {profileStep.words}
          </Button>
        )}
        <Button variant="outline" onClick={reread}>
          {t("desktop.declarations.retry")}
        </Button>
      </EmptyState>
    );
  } else if (list === null)
    body = (
      <EmptyState
        className="declarations-loading"
        role="status"
        busy
        description={t("desktop.declarations.loading")}
      />
    );
  else
    body = (
      <>
        <div className="declarations-toolbar flex flex-wrap items-center gap-3 px-5 pt-4 pb-3">
          <p className="min-w-0 flex-1 text-base text-faint">
            {list.deadline_note_words}
          </p>
          <div className="relative w-64 max-w-full">
            <Icon
              name="search"
              size="xs"
              className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-faint"
            />
            <Input
              type="search"
              className="declarations-search pl-7"
              maxLength={64}
              placeholder={t("workspace.declarations.list.search.modelo")}
              aria-label={t("desktop.declarations.search.label")}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          {onAeatSync && (
            <AeatSyncButton
              className="declarations-aeat-sync"
              onAsk={onAeatSync}
            />
          )}
          <Button
            className="declarations-new"
            onClick={() => setCreating(null)}
          >
            <Icon name="plus" size="xs" />
            {t("workspace.declarations.list.key.new")}
          </Button>
        </div>
        <div className="flex flex-wrap items-center gap-3 border-b border-border px-5 pb-3">
          <SegmentedControl
            aria-label={t("desktop.declarations.show.label")}
            value={view}
            onValueChange={(value) => setView(value as View)}
            className="declarations-view"
          >
            {VIEWS.map((v) => (
              <SegmentedControlItem key={v} value={v} className="flex-none">
                {t(VIEW_KEYS[v])}
                {v === "todo" && (
                  <span className="ml-1 text-muted-foreground tabular-nums">
                    {todo}
                  </span>
                )}
                {v === "todo" && undetermined && (
                  <span className="declarations-undetermined ml-1 text-xs text-muted-foreground">
                    · {undetermined}
                  </span>
                )}
              </SegmentedControlItem>
            ))}
          </SegmentedControl>
          <label className="ml-auto flex items-center gap-2 text-sm text-muted-foreground">
            {t("workspace.declarations.list.sort.by")}
            <NativeSelect
              controlSize="sm"
              className="declarations-sort w-36"
              value={sort.key}
              onChange={(event) =>
                setSort({ key: event.target.value as Sort, direction: "asc" })
              }
            >
              {SORTS.map((s) => (
                <option key={s} value={s}>
                  {t(`workspace.declarations.list.sort.${s}`)}
                </option>
              ))}
            </NativeSelect>
          </label>
        </div>
        {(list.notices.length > 0 || help) && (
          <SidePaneNotices>
            {list.notices.map((notice) => (
              <Alert
                key={notice}
                tone="warning"
                className="declarations-notice"
                icon={<Icon name="alert" />}
              >
                {notice}
              </Alert>
            ))}
            {help && (
              <Alert className="declarations-help" icon={<Icon name="info" />}>
                {help.profile_questions.length > 0
                  ? help.advice_words
                  : help.help_words}
                {/* The profile fields the read model says decide whether
                    this obligation is owed, each a door to its own field. */}
                {help.profile_questions.length > 0 && (
                  <ul className="mt-1 flex flex-col">
                    {help.profile_questions.map((question) =>
                      onProfileStep ? (
                        <li key={question.next_step.path}>
                          <Button
                            variant="link"
                            className="declarations-help-field h-auto px-0"
                            data-profile-field={question.next_step.path}
                            onClick={() => onProfileStep(question.next_step)}
                          >
                            {question.next_step.words}
                          </Button>
                        </li>
                      ) : (
                        <li key={question.next_step.path}>{question.label}</li>
                      ),
                    )}
                  </ul>
                )}
              </Alert>
            )}
          </SidePaneNotices>
        )}
        <div className="flex min-h-0 flex-1 flex-col p-3">
          <DataGrid
            ref={grid}
            className="declarations-grid rounded-md"
            label={t("workspace.declarations.destination.overview")}
            columns={cols}
            rows={gridRows}
            sort={
              sort.key === "work_order"
                ? null
                : { column: sort.key, direction: sort.direction }
            }
            onSort={(column) => {
              if (!isSortColumn(column)) return;
              setSort((held) => ({
                key: column,
                direction:
                  held.key === column && held.direction === "asc"
                    ? "desc"
                    : "asc",
              }));
            }}
            density="comfortable"
            // Fixed heights, so every cell spans its row: two lines, or three
            // where the AEAT side or the calculation's notes are said too.
            rowHeight={(row) =>
              row.kind !== "data"
                ? undefined
                : row.data.calculation_notes.length > 0 ||
                    row.data.related_filings.length > 1
                  ? 4.75
                  : row.data.aeat_submission_state !== null
                    ? 4.25
                    : 3.5
            }
            positionLabel={(row, count) =>
              t("desktop.declarations.position", { row, count })
            }
            onActivate={activate}
            onToggleSection={(key) =>
              setCollapsed((held) => {
                const next = new Set(held);
                if (!next.delete(key)) next.add(key);
                return next;
              })
            }
            describeRow={(key) => byKey.get(key)?.help_words ?? undefined}
            empty={
              <EmptyState
                className="declarations-empty"
                icon="page"
                description={emptyText}
              />
            }
          />
        </div>
      </>
    );

  return (
    <>
      <PaneHeader
        title={pane.title}
        controls={pane.controls}
        onToggleMaximize={pane.onToggleMaximize}
      >
        <span className="flex-1" />
        {reader !== null && (
          <SidePaneToggles
            panes={panes}
            label={t("desktop.declarations.panes.label")}
            attention={(list?.notices.length ?? 0) > 0}
            attentionHint={t("desktop.home.panes.attention")}
          />
        )}
      </PaneHeader>
      <section
        ref={page}
        tabIndex={-1}
        aria-label={pane.title}
        aria-busy={read.phase === "reading" || undefined}
        className="declarations-page flex min-h-0 flex-1 flex-col overflow-hidden bg-background focus-visible:-outline-offset-2"
      >
        {reader === null ? (
          body
        ) : (
          <PageSidePaneFrame panes={panes}>
            <div className="flex min-h-0 min-w-0 flex-1 flex-col">{body}</div>
          </PageSidePaneFrame>
        )}
      </section>
      {reader !== null && list !== null && (
        <NewDeclarationDialog
          open={creating !== false}
          onOpenChange={(open) => {
            if (!open) setCreating(false);
          }}
          port={port}
          targets={list.creation_targets}
          holds={modeloWritesFor(memory.current)}
          onReload={reread}
          refreshing={read.phase === "reading"}
          rows={rows}
          start={creating || null}
          onOpen={onOpen}
          onProfileStep={onProfileStep}
          onWritten={() => {
            // Stale even if the page goes before the read: the next one
            // reads again.
            ownedMemory.stale = true;
            if (
              activeOwner.current?.reader === reader &&
              activeOwner.current.memory === ownedMemory
            )
              reread();
          }}
        />
      )}
      {aeatRow && (
        <AeatFilingDialog row={aeatRow} onClose={() => setAeatRow(null)} />
      )}
      {reader !== null && relatedRow && relatedRow.related_filings[0] && (
        <RelatedFilingsDialog
          key={relatedRow.key}
          port={port}
          filingId={relatedRow.related_filings[0].filing_record_id}
          filings={relatedRow.related_filings}
          language={language}
          locale={language}
          title={[relatedRow.modelo_title, relatedRow.period_words]
            .filter(Boolean)
            .join(" · ")}
          onClose={() => setRelatedSelection(null)}
          onOpenWork={
            relatedRow.opens_local_work && relatedRow.work_unit_id
              ? () => {
                  const work = relatedRow.work_unit_id;
                  setRelatedSelection(null);
                  ownedMemory.returnTo = relatedRow.key;
                  if (work) onOpen(work);
                }
              : undefined
          }
        />
      )}
    </>
  );
}
