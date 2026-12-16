import { useId, useRef, useState, type ReactNode, type RefObject } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { EmptyState } from "@/components/ui/empty";
import { Icon } from "@/components/ui/icon";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { Spinner } from "@/components/ui/spinner";
import { useScrolls } from "@/components/ui/useScrolls";
import {
  filtering,
  type OperationsFilter,
  type OperationsListing,
  type OperationsMore,
  type OperationsState,
} from "../../shell/operations";
import type { OperationTerminalCondition } from "../../shell/operationsContract";
import { tokensOf, useStrings } from "../../shell/strings";
import { PaneHeader, type PaneControl } from "../PaneHeader";
import {
  PageSidePaneFrame,
  SidePaneToggles,
  usePageSidePanes,
} from "../panes/PageSidePanes";
import { SidePaneNotices } from "../panes/SidePaneNotices";
import { OperationRun, pageLabel } from "./OperationRun";

/** The calendar day an instant falls on in the window's own time, as a date
 * field writes it; empty when there is none. */
function dayOf(instant: string | null | undefined): string {
  if (!instant) return "";
  const date = new Date(instant);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** The instant a calendar day begins in the window's own time, `days` after
 * the one a date field holds; null when the field is empty. */
function startOf(day: string, days = 0): string | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  if (!match) return null;
  const [, year, month, date] = match.map(Number);
  return new Date(
    year ?? 0,
    (month ?? 1) - 1,
    (date ?? 1) + days,
  ).toISOString();
}

/** The runs the person asks to see: by the page they show on, by how they
 * settled and by when they started, each passed to the product as chosen.
 * The pages to choose from are the ones the product served; the outcomes are
 * the product's own vocabulary. */
function FilterBar({
  filter,
  pages,
  onFilter,
}: {
  filter: OperationsFilter;
  pages: string[];
  onFilter: (filter: OperationsFilter) => void;
}) {
  const t = useStrings();
  const id = useId();
  const outcomes = tokensOf("desktop.operations.outcome.");
  const from = dayOf(filter.started_from);
  // The end bound is the start of the day after the last one asked for.
  const to = filter.started_before
    ? dayOf(new Date(Date.parse(filter.started_before) - 1).toISOString())
    : "";
  const shown = filter.page ? [...new Set([...pages, filter.page])] : pages;
  return (
    <div
      role="group"
      aria-label={t("desktop.operations.filter.label")}
      data-operations-filter=""
      className="flex flex-wrap items-end gap-3"
    >
      <label className="flex flex-col gap-1 text-xs text-muted-foreground">
        {t("desktop.operations.shown_on")}
        <NativeSelect
          controlSize="sm"
          data-operations-filter-page=""
          value={filter.page ?? ""}
          onChange={(event) =>
            onFilter({ ...filter, page: event.target.value || null })
          }
        >
          <option value="">{t("desktop.operations.filter.page_any")}</option>
          {shown.map((page) => (
            <option key={page} value={page}>
              {pageLabel(t, page)}
            </option>
          ))}
        </NativeSelect>
      </label>
      <label className="flex flex-col gap-1 text-xs text-muted-foreground">
        {t("desktop.operations.field_outcome")}
        <NativeSelect
          controlSize="sm"
          data-operations-filter-outcome=""
          value={filter.outcome ?? ""}
          onChange={(event) =>
            onFilter({
              ...filter,
              outcome:
                (event.target.value as OperationTerminalCondition) || null,
            })
          }
        >
          <option value="">{t("desktop.operations.filter.outcome_any")}</option>
          {outcomes.map((outcome) => (
            <option key={outcome} value={outcome}>
              {t(`desktop.operations.outcome.${outcome}`)}
            </option>
          ))}
        </NativeSelect>
      </label>
      <label
        htmlFor={`${id}-from`}
        className="flex flex-col gap-1 text-xs text-muted-foreground"
      >
        {t("desktop.operations.filter.from")}
        <Input
          id={`${id}-from`}
          type="date"
          controlSize="sm"
          data-operations-filter-from=""
          value={from}
          max={to || undefined}
          onChange={(event) =>
            onFilter({ ...filter, started_from: startOf(event.target.value) })
          }
        />
      </label>
      <label
        htmlFor={`${id}-to`}
        className="flex flex-col gap-1 text-xs text-muted-foreground"
      >
        {t("desktop.operations.filter.to")}
        <Input
          id={`${id}-to`}
          type="date"
          controlSize="sm"
          data-operations-filter-to=""
          value={to}
          min={from || undefined}
          onChange={(event) =>
            onFilter({
              ...filter,
              started_before: startOf(event.target.value, 1),
            })
          }
        />
      </label>
      {filtering(filter) && (
        <Button
          variant="ghost"
          size="sm"
          data-operations-filter-clear=""
          onClick={() => onFilter({})}
        >
          {t("desktop.operations.filter.clear")}
        </Button>
      )}
    </div>
  );
}

// The status pane's default, least and most in rem, and the most of the page's
// width it takes; the runs keep at least `RUNS_LEAST` rem beside it. It starts
// shown from a page 64 rem wide, until the person chooses.
const STATUS_PANE = { size: 20, min: 14, max: 30, share: 0.35, opens: 64 };
const RUNS_LEAST = 24;

/** What the journal could not account for, told whenever it is not zero and
 * never folded into the list: a damaged journal does not read as a shorter
 * history. */
function Unaccounted({ listing }: { listing: OperationsListing }) {
  const t = useStrings();
  if (listing.unreadable <= 0 && listing.unverifiable <= 0) return null;
  return (
    <SidePaneNotices>
      {listing.unreadable > 0 && (
        <Alert
          role="status"
          tone="warning"
          icon={<Icon name="alert" />}
          data-operations-unreadable={listing.unreadable}
        >
          {t("desktop.operations.unreadable", { count: listing.unreadable })}
        </Alert>
      )}
      {listing.unverifiable > 0 && (
        <Alert
          role="status"
          tone="warning"
          icon={<Icon name="alert" />}
          data-operations-unverifiable={listing.unverifiable}
        >
          {t("desktop.operations.unverifiable", {
            count: listing.unverifiable,
          })}
        </Alert>
      )}
    </SidePaneNotices>
  );
}

/** The way to more runs: only when the last page served a continuation, and
 * only read when the person asks. A failed request says so by its code and
 * leaves what is listed standing. */
function More({
  more,
  attempt,
  onMore,
}: {
  more: OperationsMore;
  attempt: number;
  onMore: () => void;
}) {
  const t = useStrings();
  return (
    <div className="flex flex-col items-start gap-2">
      {more.kind === "failed" && (
        <SidePaneNotices>
          <Alert role="alert" tone="danger" icon={<Icon name="refused" />}>
            <span key={attempt} data-operations-more-failed={more.code}>
              {t("desktop.operations.more_failed", { code: more.code })}
            </span>
          </Alert>
        </SidePaneNotices>
      )}
      <Button
        variant="outline"
        size="sm"
        className="operations-more"
        disabled={more.kind === "loading"}
        onClick={onMore}
      >
        {more.kind === "loading" ? <Spinner /> : null}
        {more.kind === "loading"
          ? t("desktop.operations.loading_more")
          : more.kind === "failed"
            ? t("desktop.operations.read_again")
            : t("desktop.operations.show_more")}
      </Button>
    </div>
  );
}

function Listed({
  listing,
  more,
  attempt,
  locale,
  filter,
  onFilter,
  onMore,
  onOpen,
  onCopy,
}: {
  listing: OperationsListing;
  more: OperationsMore;
  attempt: number;
  locale: string;
  filter: OperationsFilter;
  onFilter: (filter: OperationsFilter) => void;
  onMore: () => void;
  onOpen: (destination: string) => void;
  onCopy?: (text: string) => Promise<void>;
}) {
  const t = useStrings();
  return (
    <div className="mx-auto flex w-full max-w-page flex-col gap-3 p-4">
      <p
        data-operations-orientation=""
        className="text-sm text-muted-foreground"
      >
        {t("desktop.operations.orientation")}
      </p>
      <Unaccounted listing={listing} />
      {(listing.pages.length > 0 ||
        listing.runs.length > 0 ||
        filtering(filter)) && (
        <FilterBar filter={filter} pages={listing.pages} onFilter={onFilter} />
      )}
      {listing.runs.length === 0 ? (
        filtering(filter) ? (
          <p
            data-operations-filter-empty=""
            className="text-sm text-muted-foreground"
          >
            {t("desktop.operations.filter.empty")}
          </p>
        ) : (
          <p data-operations-empty="" className="text-sm text-muted-foreground">
            {t("desktop.operations.empty")}
          </p>
        )
      ) : (
        <>
          <p data-operations-count="" className="text-xs text-muted-foreground">
            {t("desktop.operations.count", {
              shown: listing.runs.length,
              total: listing.total,
            })}
          </p>
          <ul
            className="flex flex-col gap-2"
            aria-label={t("desktop.operations.title")}
          >
            {listing.runs.map((run) => (
              <OperationRun
                key={run.operation_id}
                run={run}
                locale={locale}
                onOpen={onOpen}
                onCopy={onCopy}
              />
            ))}
          </ul>
        </>
      )}
      {listing.next !== null && (
        <More more={more} attempt={attempt} onMore={onMore} />
      )}
    </div>
  );
}

function Body({
  state,
  attempt,
  locale,
  refreshing,
  withheld,
  filter,
  onFilter,
  onRefresh,
  onMore,
  onOpen,
  onCopy,
}: {
  state: OperationsState;
  attempt: number;
  locale: string;
  refreshing: boolean;
  withheld?: ReactNode;
  filter: OperationsFilter;
  onFilter: (filter: OperationsFilter) => void;
  onRefresh: () => void;
  onMore: () => void;
  onOpen: (destination: string) => void;
  onCopy?: (text: string) => Promise<void>;
}) {
  const t = useStrings();
  switch (state.kind) {
    case "loading":
      return (
        <EmptyState
          role="status"
          busy
          description={t("desktop.operations.loading")}
        />
      );
    case "withheld":
      return (
        withheld ?? (
          <EmptyState
            icon="lock"
            heading={t("desktop.account.signed_out")}
            description={t("desktop.operations.signed_out")}
          />
        )
      );
    case "failed":
      return (
        <EmptyState
          icon="alert"
          description={
            <span
              key={attempt}
              role="alert"
              data-operations-failed={state.code}
            >
              {t("desktop.operations.failed", { code: state.code })}
            </span>
          }
        >
          <Button variant="outline" pending={refreshing} onClick={onRefresh}>
            {t("desktop.operations.read_again")}
          </Button>
          {filtering(filter) && (
            <Button
              variant="ghost"
              data-operations-filter-clear=""
              onClick={() => onFilter({})}
            >
              {t("desktop.operations.filter.clear")}
            </Button>
          )}
        </EmptyState>
      );
    case "ready":
      return (
        <Listed
          listing={state.listing}
          more={state.more}
          attempt={attempt}
          locale={locale}
          filter={filter}
          onFilter={onFilter}
          onMore={onMore}
          onOpen={onOpen}
          onCopy={onCopy}
        />
      );
  }
}

/**
 * Operations of the signed-in profile: the runs its operation journal holds,
 * newest first, drawn from what the product served and nothing else. It lists
 * and shows; it never runs, retries or cancels anything. Each standing is kept
 * apart: reading, unavailable with its code (read again only when the person
 * asks), no runs and a list, which says how many records the journal could
 * not read or attribute whenever there are any. A settling run and an unknown
 * effect are said as themselves. The runs can be narrowed by the page they
 * show on, their outcome and when they started: the product applies the
 * filter, and a filter that keeps nothing is not said to be an empty history.
 * No run's identity is drawn; it can only be copied.
 */
export function OperationsPage({
  state,
  attempt = 0,
  locale,
  refreshing = false,
  page,
  pane,
  withheld,
  filter = {},
  onFilter = () => undefined,
  onRefresh,
  onMore,
  onOpen,
  onCopy,
}: {
  state: OperationsState;
  /** Which read this is. A failure is announced again when a new read fails
   * the same way. */
  attempt?: number;
  /** The chrome language, for dates. */
  locale: string;
  /** A newer read is in flight over what is shown. */
  refreshing?: boolean;
  /** The page's own element, for whoever sends focus to it. */
  page?: RefObject<HTMLElement | null>;
  /** The pane's controls, which the page's header carries. */
  pane: { controls: PaneControl[]; onToggleMaximize: () => void };
  /** What stands in the page while the account withholds it: the account's
   * own account of why, and the ways on. */
  withheld?: ReactNode;
  /** The filter the runs shown were asked for. */
  filter?: OperationsFilter;
  /** Asks for the runs another filter keeps. */
  onFilter?: (filter: OperationsFilter) => void;
  onRefresh: () => void;
  onMore: () => void;
  /** Opens the view of the register that a run names. */
  onOpen: (destination: string) => void;
  /** Puts a run's reference on the clipboard. */
  onCopy?: (text: string) => Promise<void>;
}) {
  const t = useStrings();
  const own = useRef<HTMLElement>(null);
  const root = page ?? own;
  const [bodyEl, setBodyEl] = useState<HTMLElement | null>(null);
  const scrolls = useScrolls(bodyEl);
  const panes = usePageSidePanes({
    start: null,
    end: {
      ...STATUS_PANE,
      preference: "operations.status",
      label: t("desktop.operations.panes.status"),
      resizeLabel: t("desktop.operations.panes.status_resize"),
      offered: state.kind !== "withheld",
    },
    contentLeast: RUNS_LEAST,
  });
  return (
    <section
      ref={root}
      tabIndex={-1}
      aria-label={t("desktop.operations.title")}
      aria-busy={refreshing || undefined}
      className="operations-page @container/operations relative flex min-h-0 flex-1 flex-col bg-background outline-none"
    >
      <PaneHeader
        title={t("desktop.operations.title")}
        controls={pane.controls}
        onToggleMaximize={pane.onToggleMaximize}
      >
        <span className="flex-1" />
        <Button
          variant="outline"
          size="sm"
          className="operations-refresh"
          disabled={state.kind === "withheld" || state.kind === "loading"}
          onClick={onRefresh}
        >
          {refreshing ? <Spinner /> : <Icon name="sync" size="sm" />}
          {t("desktop.operations.refresh")}
        </Button>
        {state.kind !== "withheld" && (
          <SidePaneToggles
            panes={panes}
            label={t("desktop.operations.panes.label")}
            attentionHint={t("desktop.home.panes.attention")}
          />
        )}
      </PaneHeader>
      <PageSidePaneFrame panes={panes}>
        <div
          ref={setBodyEl}
          tabIndex={scrolls ? 0 : undefined}
          role={scrolls ? "group" : undefined}
          aria-label={scrolls ? t("desktop.operations.title") : undefined}
          className={cn(
            "flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto",
            scrolls &&
              "outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
          )}
        >
          <Body
            state={state}
            attempt={attempt}
            locale={locale}
            refreshing={refreshing}
            withheld={withheld}
            filter={filter}
            onFilter={onFilter}
            onRefresh={onRefresh}
            onMore={onMore}
            onOpen={onOpen}
            onCopy={onCopy}
          />
        </div>
      </PageSidePaneFrame>
    </section>
  );
}
