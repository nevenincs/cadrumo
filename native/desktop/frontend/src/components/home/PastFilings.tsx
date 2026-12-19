import {
  useCallback,
  useMemo,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { DataGrid } from "@/components/ui/data-grid";
import { DataGridText } from "@/components/ui/data-grid-text";
import type { GridColumn, GridRow } from "@/components/ui/dataGridTypes";
import { EmptyState } from "@/components/ui/empty";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import type { FiledRow } from "../../shell/aeatSyncResults";
import type { ModeloPort } from "../../shell/modelo";
import type { OutputLanguage } from "../../shell/modeloContract/modelo";
import type { ModeloDeclarationListRowV1 as Row } from "../../shell/modeloContract/modeloDeclarations";
import { useStrings, type Translate } from "../../shell/strings";
import { AeatFilingDialog } from "../modelo/declarations/AeatFilingDialog";
import { ModeloMark } from "../modelo/declarations/ModeloMark";
import { aeatWords, rowMark } from "../modelo/declarations/declarationsWords";
import { RelatedFilingsDialog } from "../modelo/declarations/RelatedFilingsDialog";
import {
  useDeclarationsList,
  type ListMemory,
} from "../modelo/declarations/useDeclarationsList";
import { SidePaneNotices } from "../panes/SidePaneNotices";
import { PastFilingsFilters } from "./pastFilings/PastFilingsFilters";
import {
  MATCH_MARK,
  NO_FILTER,
  byYear,
  filedMatch,
  isPastFiling,
  matchesFilter,
  tally,
  type PastFilingsFilter,
} from "./pastFilings/pastFilingsRows";

/** What the browser keeps of itself while it is put away: the list as read,
 * the filters and the years folded. Held in memory only. */
export type PastFilingsMemory = ListMemory & {
  filter?: PastFilingsFilter;
  collapsed?: ReadonlySet<string>;
};

/** What opening a row does, as the read model says: its related filings,
 * its local declaration, or the AEAT's return; null where it opens none. */
function rowAction(row: Row): "related" | "open" | "aeat" | null {
  if (row.related_filings.length > 1) return "related";
  if (row.opens_local_work && row.work_unit_id !== null) return "open";
  return row.opens_aeat_filing ? "aeat" : null;
}

/** The AEAT side of a row: what was seen there, and where the AEAT sync
 * results hold it, how it stands against the profile's record and whether
 * its receipt was confirmed. Kept apart from the local record. */
function AeatCell({
  row,
  filed,
  t,
}: {
  row: Row;
  filed: FiledRow | null;
  t: Translate;
}) {
  const seen =
    aeatWords(t, row) ?? t("workspace.declarations.calendar.aeat.not_observed");
  const mark = filed ? MATCH_MARK[filed.match] : null;
  return (
    <span className="flex min-w-0 flex-col py-2">
      <DataGridText className="text-sm text-foreground">{seen}</DataGridText>
      {filed && mark && (
        <span
          data-match={filed.match}
          className="past-filings-match flex min-w-0 items-center gap-1 text-xs text-muted-foreground"
        >
          <Icon
            name={mark.icon}
            size="xs"
            className={cn("shrink-0", mark.tone)}
          />
          <DataGridText>
            {[
              t(`desktop.past_filings.match.${filed.match}`),
              filed.receipt === "confirmed"
                ? t("desktop.aeat_sync.results.filed.receipt.confirmed")
                : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </DataGridText>
        </span>
      )}
    </span>
  );
}

function columns(
  t: Translate,
  filed: readonly FiledRow[] | null | undefined,
  onAct: (row: Row) => void,
): GridColumn<Row>[] {
  return [
    {
      id: "modelo",
      header: t("workspace.declarations.list.column.modelo"),
      width: 5,
      cell: (row) => <ModeloMark modelo={row.modelo} />,
    },
    {
      id: "declaration",
      header: t("workspace.declarations.list.column.declaration"),
      width: 13,
      grow: 1,
      cell: (row) => (
        <span className="flex min-w-0 flex-col py-2">
          <DataGridText className="text-base font-medium">
            {row.modelo_title}
          </DataGridText>
          {row.period_words && (
            <DataGridText className="text-sm text-muted-foreground">
              {row.period_words}
            </DataGridText>
          )}
        </span>
      ),
    },
    {
      id: "record",
      header: t("desktop.aeat_sync.results.filed.column.record"),
      width: 12,
      grow: 1,
      // The local record and what its calculation came to, apart from the
      // AEAT side.
      cell: (row) => {
        const mark = rowMark(row);
        return (
          <span className="flex min-w-0 flex-col py-2">
            <span className="flex min-w-0 items-center gap-1 text-sm">
              {mark && (
                <Icon
                  name={mark.icon}
                  size="xs"
                  className={cn("shrink-0", mark.tone)}
                />
              )}
              <DataGridText>{row.state_words}</DataGridText>
            </span>
            {row.result_words && (
              <DataGridText className="text-xs text-muted-foreground">
                {row.result_words}
              </DataGridText>
            )}
          </span>
        );
      },
    },
    {
      id: "aeat",
      header: t("desktop.aeat_sync.results.filed.column.aeat"),
      width: 13,
      grow: 1,
      cell: (row) => (
        <AeatCell row={row} filed={filedMatch(row, filed)} t={t} />
      ),
    },
    {
      id: "open",
      header: "",
      label: t("workspace.declarations.calendar.action.open"),
      width: 3,
      resizable: false,
      emptyName: () => t("workspace.declarations.calendar.action.open"),
      cell: (row) => {
        const action = rowAction(row);
        if (action === null) return null;
        return (
          <IconButton
            className="past-filings-open"
            label={t(
              action === "related"
                ? "workspace.declarations.related_filings.open"
                : "workspace.declarations.calendar.action.open",
            )}
            tabIndex={-1}
            onClick={() => onAct(row)}
          >
            <Icon name="forward" size="xs" />
          </IconButton>
        );
      },
    },
  ];
}

/**
 * Past filings: the declarations the read model says were filed, here or at
 * the AEAT, by filing year, latest first. Each row keeps the profile's own
 * record apart from what the AEAT showed, and where the AEAT sync results
 * hold the return, how the two match and whether its receipt was confirmed;
 * a matching record is never read as a confirmed receipt. Opening a row
 * opens its declaration, the AEAT's return or its related filings. It
 * renders its content only: the page around it gives it its width and
 * panes.
 */
export function PastFilings({
  port,
  reader,
  withheld,
  language,
  shown,
  memory,
  filed,
  filtersPlace,
  onOpen,
}: {
  port: ModeloPort;
  /** Whose declarations, or null while the account withholds them. */
  reader: string | null;
  /** What stands in the content while the account withholds them. */
  withheld: ReactNode;
  language: OutputLanguage;
  shown: boolean;
  memory: RefObject<PastFilingsMemory>;
  /** What the AEAT sync results hold as filed; absent or null while they were
   * never read, when no match is said. */
  filed?: readonly FiledRow[] | null;
  /** Where the filters are drawn: the page's start pane, null while that pane
   * is hidden; absent where the page has none, when they stand above the
   * list. */
  filtersPlace?: HTMLElement | null;
  /** Opens one declaration's workspace. */
  onOpen(workUnitId: string): void;
}) {
  const t = useStrings();
  const { read, reread } = useDeclarationsList(
    port,
    reader,
    language,
    shown,
    memory,
  );
  const [filter, setFilterState] = useState<PastFilingsFilter>(
    () => memory.current.filter ?? NO_FILTER,
  );
  const setFilter = (next: PastFilingsFilter) => {
    memory.current.filter = next;
    setFilterState(next);
  };
  const [collapsed, setCollapsedState] = useState<ReadonlySet<string>>(
    () => memory.current.collapsed ?? new Set(),
  );
  const toggleSection = (key: string) =>
    setCollapsedState((held) => {
      const next = new Set(held);
      if (!next.delete(key)) next.add(key);
      memory.current.collapsed = next;
      return next;
    });
  const [aeatRow, setAeatRow] = useState<Row | null>(null);
  const [relatedRow, setRelatedRow] = useState<Row | null>(null);

  const list = read.list;
  const filedRows = useMemo(
    () => (list?.rows ?? []).filter(isPastFiling),
    [list],
  );
  const shownRows = useMemo(
    () => filedRows.filter((row) => matchesFilter(row, filter)),
    [filedRows, filter],
  );
  const choices = useMemo(() => {
    const ofModelo = filedRows.filter((row) =>
      matchesFilter(row, { ...filter, year: null }),
    );
    const ofYear = filedRows.filter((row) =>
      matchesFilter(row, { ...filter, modelo: null }),
    );
    return {
      years: {
        every: ofModelo.length,
        choices: tally(
          ofModelo,
          (row) => row.filing_year,
          (a, b) => b - a,
        ),
      },
      modelos: {
        every: ofYear.length,
        choices: tally(
          ofYear,
          (row) => row.modelo,
          (a, b) => a.localeCompare(b, undefined, { numeric: true }),
        ),
      },
    };
  }, [filedRows, filter]);

  const act = useCallback(
    (row: Row) => {
      const action = rowAction(row);
      if (action === "related") setRelatedRow(row);
      else if (action === "open" && row.work_unit_id) onOpen(row.work_unit_id);
      else if (action === "aeat") setAeatRow(row);
    },
    [onOpen],
  );
  const cols = useMemo(() => columns(t, filed, act), [t, filed, act]);

  const gridRows = useMemo(
    () =>
      byYear(shownRows).flatMap(([year, members]) => {
        const key = `year:${year ?? "none"}`;
        const closed = collapsed.has(key);
        return [
          {
            kind: "section",
            key,
            label: year === null ? t("desktop.past_filings.no_year") : year,
            collapsed: closed,
            summary: <span className="tabular-nums">{members.length}</span>,
          } satisfies GridRow<Row>,
          ...(closed
            ? []
            : members.map((row): GridRow<Row> => ({
                kind: "data",
                key: row.key,
                data: row,
              }))),
        ];
      }),
    [shownRows, collapsed, t],
  );
  const byKey = useMemo(
    () => new Map(filedRows.map((row) => [row.key, row])),
    [filedRows],
  );

  // What could not be read leaves the list partial; the read model words
  // each part, and its notices, which go to the page's status pane.
  const unread =
    list === null
      ? []
      : [...list.zones, ...list.sources].filter(
          (part) => part.availability !== "available",
        );
  const notices =
    list !== null && (list.notices.length > 0 || unread.length > 0) ? (
      <SidePaneNotices>
        <div className="past-filings-notices flex flex-col gap-2">
          {list.notices.map((notice) => (
            <Alert
              key={notice}
              tone="warning"
              className="past-filings-notice"
              icon={<Icon name="alert" />}
            >
              {notice}
            </Alert>
          ))}
          {unread.map((part) => (
            <Alert
              key={part.words}
              tone="warning"
              className="past-filings-unread"
              icon={<Icon name="alert" />}
            >
              {part.words}
            </Alert>
          ))}
        </div>
      </SidePaneNotices>
    ) : null;

  const filters =
    list !== null && filedRows.length > 0 ? (
      <PastFilingsFilters
        years={choices.years}
        modelos={choices.modelos}
        filter={filter}
        onFilter={setFilter}
      />
    ) : null;

  let body: ReactNode;
  if (reader === null) body = withheld;
  else if (read.phase === "failed")
    // A failure stands in the list's place, with what the backend said of it
    // when it said anything, and a way to read again.
    body = (
      <EmptyState
        className="past-filings-failed"
        icon="alert"
        description={
          <span role="alert">
            {read.failure.refusal_words ??
              t("desktop.declarations.read_failed")}
          </span>
        }
      >
        <Button variant="outline" onClick={reread}>
          {t("desktop.declarations.retry")}
        </Button>
      </EmptyState>
    );
  else if (list === null)
    body = (
      <EmptyState
        className="past-filings-loading"
        role="status"
        busy
        description={t("desktop.declarations.loading")}
      />
    );
  else
    body = (
      <DataGrid
        className="past-filings-grid rounded-md"
        label={t("desktop.past_filings.label")}
        columns={cols}
        rows={gridRows}
        density="comfortable"
        rowHeight={(row) => (row.kind === "data" ? 3.75 : undefined)}
        positionLabel={(row, count) =>
          t("desktop.declarations.position", { row, count })
        }
        onActivate={(key) => {
          const row = byKey.get(key);
          if (row) act(row);
        }}
        onToggleSection={toggleSection}
        empty={
          <EmptyState
            className="past-filings-empty"
            icon="page"
            description={t(
              filedRows.length > 0
                ? "desktop.past_filings.empty_filtered"
                : "desktop.past_filings.empty",
            )}
          />
        }
      />
    );

  return (
    <section
      aria-label={t("desktop.past_filings.label")}
      aria-busy={read.phase === "reading" || undefined}
      // Standing alone, its notices take a column at the end; in a page they
      // are drawn in its status pane.
      className="past-filings flex min-h-0 flex-1 gap-3 p-3 [&>.past-filings-notices]:w-72 [&>.past-filings-notices]:shrink-0"
    >
      {filtersPlace === undefined
        ? // Without a start pane the filters keep a column of their own beside
          // the list, so choosing one moves nothing.
          filters && (
            <div className="w-48 shrink-0 overflow-y-auto">{filters}</div>
          )
        : filtersPlace && filters
          ? createPortal(filters, filtersPlace)
          : null}
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">{body}</div>
      {notices}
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
          onClose={() => setRelatedRow(null)}
          onOpenWork={
            relatedRow.opens_local_work && relatedRow.work_unit_id
              ? () => {
                  const work = relatedRow.work_unit_id;
                  setRelatedRow(null);
                  if (work) onOpen(work);
                }
              : undefined
          }
        />
      )}
    </section>
  );
}
