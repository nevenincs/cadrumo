import { useRef, useState, type ReactNode, type RefObject } from "react";
import { Button } from "@/components/ui/button";
import { Alert } from "@/components/ui/alert";
import { EmptyState } from "@/components/ui/empty";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import { Spinner } from "@/components/ui/spinner";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/components/ui/cn";
import { formatTime } from "../../shared/dateFormats";
import type { HomeState } from "../../shell/home";
import type { HomeServed } from "../../shell/homeContract";
import type { HomeTab } from "../../shell/layout";
import { useStrings } from "../../shell/strings";
import { PaneHeader, type PaneControl } from "../PaneHeader";
import {
  PageNoticeScope,
  PageSidePaneFrame,
  SidePaneToggles,
  usePageSidePanes,
} from "../panes/PageSidePanes";
import { HomeZones, type HomeDestination } from "./HomeZones";

/** The names Home's panes are kept under in the viewer's preferences. */
export const HOME_PANE_IDS = {
  filters: "home.filters",
  status: "home.status",
} as const;
// Each pane's default, least and most in rem, and the most of the page's
// width it takes; the tab keeps at least `TAB_LEAST` rem between them. The
// status pane starts shown from a page 64 rem wide, until the person chooses.
const FILTERS_PANE = { size: 14, min: 10, max: 22, share: 0.25, opens: true };
const STATUS_PANE = { size: 20, min: 14, max: 30, share: 0.35, opens: 64 };
const TAB_LEAST = 24;

const TAB_WORDS = {
  calendar: "desktop.home.tabs.calendar",
  "past-filings": "desktop.home.tabs.past_filings",
  "aeat-sync": "desktop.home.tabs.aeat_sync",
} as const satisfies Record<HomeTab, string>;

/** One tab of Home: its content, drawn only once the tab was first shown and
 * kept from then on, so what it holds (an update in flight, a scroll) is
 * there on return. */
export type HomeTabView = {
  id: HomeTab;
  /** Row driven content stands in the page width; a split view that is
   * column driven takes the whole width. */
  width: "page" | "full";
  /** The tab has filters for the start pane; its content is given the
   * element they go in, null while that pane is hidden. */
  filters?: boolean;
  render: (places: { filters: HTMLElement | null }) => ReactNode;
};

/** What stands in the status pane in place of the zones, where Home's own
 * read could not be drawn: it is never drawn as an empty Home. */
function Unavailable({ home, locale }: { home: HomeServed; locale: string }) {
  const t = useStrings();
  const standing = {
    locked: "desktop.home.availability_locked",
    stale: "desktop.home.availability_stale",
    never_captured: "desktop.home.availability_never_captured",
    unavailable: "desktop.home.availability_unavailable",
    available: "desktop.home.availability_unavailable",
  } as const;
  return (
    <Alert role="status" tone="warning" icon={<Icon name="alert" />}>
      <span data-home-unavailable={home.availability}>
        {t(standing[home.availability])}
        {home.refusal ? (
          <>
            {" "}
            <code>{home.refusal}</code>
          </>
        ) : null}
        {home.observed_at
          ? ` ${t("desktop.home.observed", { date: formatTime(locale, home.observed_at) })}`
          : null}
      </span>
    </Alert>
  );
}

/** Home's own read, in the status pane: what needs doing, declarations to
 * resume, the records' readiness and the messages. */
function Status({
  state,
  attempt,
  locale,
  refreshing,
  onRefresh,
  onOpen,
  onOpenDeclaration,
}: {
  state: HomeState;
  attempt: number;
  locale: string;
  refreshing: boolean;
  onRefresh: () => void;
  onOpen: (destination: HomeDestination) => void;
  onOpenDeclaration?: (workUnitId: string) => void;
}) {
  const t = useStrings();
  if (state.kind === "loading")
    return (
      <p role="status" className="flex items-center gap-2 p-3 text-sm">
        <Spinner />
        {t("desktop.home.loading")}
      </p>
    );
  if (state.kind === "withheld") return null;
  if (state.kind === "failed")
    return (
      <div className="grid content-start gap-2 p-3">
        <Alert tone="danger" icon={<Icon name="alert" />}>
          <span key={attempt} role="alert" data-home-failed={state.code}>
            {t("desktop.home.failed", { code: state.code })}
          </span>
        </Alert>
        <Button
          variant="outline"
          size="sm"
          className="justify-self-start"
          pending={refreshing}
          onClick={onRefresh}
        >
          {t("desktop.home.refresh")}
        </Button>
      </div>
    );
  const { home } = state;
  return (
    <div className="grid content-start gap-3 p-3">
      {home.availability !== "available" && (
        <Unavailable home={home} locale={locale} />
      )}
      {home.projection && (
        <HomeZones
          projection={home.projection}
          locale={locale}
          onOpen={onOpen}
          onOpenDeclaration={onOpenDeclaration}
        />
      )}
    </div>
  );
}

/**
 * Home of the signed-in profile: the window's overview, opened first. Its
 * tabs are the filing calendar with the obligations ahead, the returns
 * already filed, and what was brought from the AEAT; the tab shown is kept
 * with the window's layout. The start pane holds the shown tab's filters
 * where it has some; the status pane holds the page's notices and Home's own
 * read, drawn from what the product served and nothing else.
 */
export function HomePage({
  state,
  attempt = 0,
  locale,
  refreshing = false,
  page,
  pane,
  withheld,
  tab,
  tabs,
  onTab,
  onRefresh,
  onOpen,
  onOpenDeclaration,
}: {
  state: HomeState;
  /** Which read this is. A failure is announced again when a new read fails
   * the same way. */
  attempt?: number;
  /** The chrome language, for dates. */
  locale: string;
  /** A newer read is in flight over what is shown. */
  refreshing?: boolean;
  /** The page's own element, for whoever sends focus to it. */
  page?: RefObject<HTMLElement | null>;
  /** The pane's title and controls, which the page's header carries. */
  pane: { controls: PaneControl[]; onToggleMaximize: () => void };
  /** What stands in the page while the account withholds Home: the account's
   * own account of why, and the ways on. */
  withheld?: ReactNode;
  /** The tab shown; one Home does not offer shows its first. */
  tab: HomeTab;
  /** The tabs offered, in order: a tab whose port the window lacks is left
   * out. */
  tabs: readonly HomeTabView[];
  onTab: (tab: HomeTab) => void;
  onRefresh: () => void;
  onOpen: (destination: HomeDestination) => void;
  /** Opens one declaration, where a row names one with local work. */
  onOpenDeclaration?: (workUnitId: string) => void;
}) {
  const t = useStrings();
  const own = useRef<HTMLElement>(null);
  const root = page ?? own;
  const shown = tabs.find((view) => view.id === tab) ?? tabs[0];
  // A tab is drawn from its first showing on and kept, hidden, while
  // another is shown.
  const [visited, setVisited] = useState<ReadonlySet<HomeTab>>(
    () => new Set(shown ? [shown.id] : []),
  );
  if (shown && !visited.has(shown.id))
    setVisited(new Set([...visited, shown.id]));
  const [filtersPlace, setFiltersPlace] = useState<HTMLElement | null>(null);
  const panes = usePageSidePanes({
    start: {
      ...FILTERS_PANE,
      preference: HOME_PANE_IDS.filters,
      label: t("desktop.home.panes.filters"),
      resizeLabel: t("desktop.home.panes.filters_resize"),
      offered: !!shown?.filters,
    },
    end: {
      ...STATUS_PANE,
      preference: HOME_PANE_IDS.status,
      label: t("desktop.home.panes.status"),
      resizeLabel: t("desktop.home.panes.status_resize"),
    },
    contentLeast: TAB_LEAST,
  });
  const attention =
    state.kind === "failed" ||
    (state.kind === "ready" && state.home.availability !== "available");
  const filters = panes.start?.open ? filtersPlace : null;
  return (
    <section
      ref={root}
      tabIndex={-1}
      aria-label={t("desktop.home.title")}
      aria-busy={refreshing || undefined}
      className="home-page @container/home relative flex min-h-0 flex-1 flex-col bg-background outline-none"
    >
      <Tabs
        value={shown?.id ?? ""}
        onValueChange={(next) => onTab(next as HomeTab)}
        className="min-h-0 flex-1"
      >
        <PaneHeader
          title={t("desktop.home.title")}
          titleYields
          controls={pane.controls}
          onToggleMaximize={pane.onToggleMaximize}
        >
          {state.kind !== "withheld" && (
            <TabsList
              aria-label={t("desktop.home.tabs.label")}
              className="ml-2 h-full min-w-0 overflow-x-auto"
            >
              {tabs.map((view) => (
                // Each tab keeps its width: a narrow header scrolls the row,
                // as the ledger's sections do, rather than overlap labels.
                <TabsTrigger key={view.id} value={view.id} className="shrink-0">
                  {t(TAB_WORDS[view.id])}
                </TabsTrigger>
              ))}
            </TabsList>
          )}
          <span className="flex-1" />
          <IconButton
            label={t("desktop.home.refresh")}
            size="sm"
            disabled={state.kind === "withheld" || state.kind === "loading"}
            onClick={onRefresh}
          >
            {refreshing ? <Spinner /> : <Icon name="sync" />}
          </IconButton>
          {state.kind !== "withheld" && (
            <SidePaneToggles
              panes={panes}
              label={t("desktop.home.panes.label")}
              attention={attention}
              attentionHint={t("desktop.home.panes.attention")}
            />
          )}
        </PaneHeader>
        {state.kind === "withheld" ? (
          (withheld ?? (
            <EmptyState
              icon="lock"
              heading={t("desktop.account.signed_out")}
              description={t("desktop.home.signed_out")}
            />
          ))
        ) : (
          <PageSidePaneFrame
            panes={panes}
            start={
              <div ref={setFiltersPlace} className="flex flex-col gap-3 p-3" />
            }
            end={
              <Status
                state={state}
                attempt={attempt}
                locale={locale}
                refreshing={refreshing}
                onRefresh={onRefresh}
                onOpen={onOpen}
                onOpenDeclaration={onOpenDeclaration}
              />
            }
          >
            <div className="flex min-h-0 min-w-0 flex-1 flex-col">
              {tabs
                .filter((view) => visited.has(view.id))
                .map((view) => (
                  <TabsContent
                    key={view.id}
                    value={view.id}
                    forceMount
                    data-home-tab={view.id}
                    className="flex min-w-0 flex-col data-[state=inactive]:hidden"
                  >
                    <div
                      className={cn(
                        "flex min-h-0 w-full flex-1 flex-col",
                        view.width === "page" && "mx-auto max-w-page",
                      )}
                    >
                      <PageNoticeScope shown={view.id === shown?.id}>
                        {view.render({
                          filters: view.id === shown?.id ? filters : null,
                        })}
                      </PageNoticeScope>
                    </div>
                  </TabsContent>
                ))}
            </div>
          </PageSidePaneFrame>
        )}
      </Tabs>
    </section>
  );
}
