import {
  memo,
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Icon, type IconName } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import { useScrolls } from "@/components/ui/useScrolls";
import { PaneHeader, type PaneControl } from "../PaneHeader";
import {
  AEAT_SYNC_AREAS,
  aeatSyncFailure,
  useAeatSync,
  type AeatSyncArea,
  type AeatSyncAreaId,
  type AeatSyncCountKind,
  type AeatSyncPort,
  type AeatSyncState,
} from "../../shell/aeatSync";
import type { AeatSyncPreparePort } from "../../shell/aeatSyncPrepare";
import type { AeatSyncResultsPort } from "../../shell/aeatSyncResults";
import {
  aeatSyncRunProblems,
  useAeatSyncRun,
  type AeatSyncRunPort,
} from "../../shell/aeatSyncRun";
import { formatInstantDay } from "../../shared/dateFormats";
import { listOf } from "../../shared/lists";
import { useStrings, type Translate } from "../../shell/strings";
import { AeatSyncFlow } from "./AeatSyncFlow";
import { AeatSyncRunView } from "./AeatSyncProgress";
import { BorradorGuide } from "./BorradorGuide";
import { Results } from "./Results";
import { UpdateChoice, type AeatSyncChoice } from "./UpdateChoice";
import type { AeatSyncBringArea } from "../../shell/aeatSyncContract";

// An icon and a token colour for each standing, so the state reads at a glance.
const STATE_LOOK: Record<AeatSyncState, { icon: IconName; tone: string }> = {
  never_brought: { icon: "pending", tone: "text-muted-foreground" },
  current: { icon: "check", tone: "text-success" },
  possibly_stale: { icon: "alert", tone: "text-warning" },
  unavailable: { icon: "unknown", tone: "text-destructive" },
  capture_refused: { icon: "alert", tone: "text-destructive" },
};

// Only the counts that ask for something, and the register's size, which is
// that area's whole summary: the rest are in the results.
const COUNT_KEYS: Partial<Record<AeatSyncCountKind, string>> = {
  unread_notifications: "desktop.aeat_sync.count.unread_notifications",
  expediente_declarations: "desktop.aeat_sync.count.expediente_declarations",
  filed_aeat_only: "desktop.aeat_sync.count.filed_aeat_only",
  filed_differing: "desktop.aeat_sync.count.filed_differing",
  borrador_refused: "desktop.aeat_sync.count.borrador_refused",
};

/** The area's standing in words: only what the host served, with its date. */
function standing(t: Translate, locale: string, area: AeatSyncArea): string {
  const day = area.captured_at
    ? formatInstantDay(locale, area.captured_at)
    : null;
  switch (area.state) {
    case "current":
      return day
        ? t("desktop.aeat_sync.state.current", { date: day })
        : t("desktop.aeat_sync.state.current_undated");
    case "possibly_stale":
      return day
        ? t("desktop.aeat_sync.state.possibly_stale", { date: day })
        : t("desktop.aeat_sync.state.possibly_stale_undated");
    case "never_brought":
      return t("desktop.aeat_sync.state.never_brought");
    case "unavailable":
      return t("desktop.aeat_sync.state.unavailable");
    case "capture_refused":
      return t("desktop.aeat_sync.state.capture_refused");
  }
}

/** The page's body, which scrolls under its header. It is a Tab stop while
 * it scrolls, so the Page and End keys move it without the pointer. */
function SyncBody({ label, children }: { label: string; children: ReactNode }) {
  const [body, setBody] = useState<HTMLElement | null>(null);
  const scrolls = useScrolls(body);
  return (
    <div
      ref={setBody}
      tabIndex={scrolls ? 0 : undefined}
      role={scrolls ? "group" : undefined}
      aria-label={scrolls ? label : undefined}
      className={cn(
        "flex min-h-0 flex-1 flex-col overflow-y-auto",
        scrolls &&
          "outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
      )}
    >
      {children}
    </div>
  );
}

/** How the last try ended, only where it failed or could not be confirmed. */
function lastTry(t: Translate, locale: string, area: AeatSyncArea) {
  const attempt = area.last_attempt;
  if (!attempt) return null;
  if (attempt.outcome !== "failed" && attempt.outcome !== "unknown")
    return null;
  const date = formatInstantDay(locale, attempt.at);
  return t(`desktop.aeat_sync.attempt.${attempt.outcome}`, { date });
}

// Where the page stands: the overview of what was brought, the checks before
// an update, or the update itself and then its results.
type Stage = { kind: "overview" } | { kind: "before" } | { kind: "update" };

/**
 * What the person has from AEAT, area by area: whether it was ever brought,
 * how current it is and the counts the host serves, with a way to bring it
 * again. An update checks what it needs (saying so only when something
 * blocks), runs in view and ends in its results; an update still going is
 * shown again when the page is. It draws served values only; the host owns
 * what is current. `results` carries the Borrador import and the results;
 * without `prepare` and `run` an update is only asked of the host.
 */
export const AeatSyncPage = memo(function AeatSyncPage({
  port,
  reader,
  language,
  shown,
  page,
  pane,
  results,
  run: runPort,
  prepare,
  onOpenAccess,
  onOpenAeat,
  onOpenExternal,
  onReviewCensus,
  asked = null,
  onAskedHandled,
}: {
  port: AeatSyncPort;
  reader: string;
  language: string;
  shown: boolean;
  /** The page's own element, for whoever sends focus to it. */
  page: RefObject<HTMLElement | null>;
  /** The pane's title and controls, which the page's header carries. */
  pane: {
    controls: PaneControl[];
    onToggleMaximize: () => void;
  };
  results?: AeatSyncResultsPort;
  run?: AeatSyncRunPort;
  prepare?: AeatSyncPreparePort;
  /** Opens the existing AEAT access editor in the profile. */
  onOpenAccess(): void;
  /** Opens the in-app AEAT browser. */
  onOpenAeat(): void;
  /** Opens an address the host served in the person's own browser. */
  onOpenExternal(url: string): void;
  /** Goes to the one review of the census against the profile. */
  onReviewCensus(): void;
  /** Areas another page asked to update; the page asks the person first,
   * as its own Update does, then runs its checks and the update. */
  asked?: readonly AeatSyncBringArea[] | null;
  /** Told once the asked update is taken over or cannot be offered. */
  onAskedHandled?: () => void;
}) {
  const t = useStrings();
  const status = useAeatSync(port, reader, language, shown);
  const [starting, setStarting] = useState(false);
  const [failure, setFailure] = useState<"failed" | "unknown" | null>(null);
  const [stage, setStage] = useState<Stage>({ kind: "overview" });
  // A paused update the person chose to leave for now.
  const [parked, setParked] = useState(false);
  // An update asked for and waiting for the person's word, since starting
  // it signs in to the AEAT and reads from it. "Update from AEAT" first lets
  // the person choose what to bring.
  const [asking, setAsking] = useState<{
    areas: AeatSyncAreaId[];
    title: string;
    choose: boolean;
  } | null>(null);
  const wanted = useRef<AeatSyncChoice>({
    kind: "queue",
    request: { areas: [] },
  });
  const preparing = useRef(false);
  const { refresh } = status;
  const profile = status.data?.profile_id;
  const connected = prepare !== undefined && runPort !== undefined;
  const run = useAeatSyncRun(
    connected ? runPort : undefined,
    profile ?? null,
    shown,
  );
  const snapshot = run.snapshot;
  const refreshRun = run.refresh;
  const runUncertain =
    connected && profile !== undefined && (run.loading || run.error);
  const going =
    snapshot !== null &&
    (snapshot.state === "running" ||
      snapshot.state === "stopping" ||
      snapshot.state === "paused");
  // An update going on is followed to its results, also when the page came
  // upon it already going.
  if (connected && going && !parked && stage.kind === "overview")
    setStage({ kind: "update" });
  const request = useCallback(
    async (choice: AeatSyncChoice) => {
      if (profile === undefined) return;
      if (choice.kind === "whole") await port.startWholeHistory(profile);
      else await port.start(profile, choice.request);
    },
    [port, profile],
  );
  const start = useCallback(
    async (choice: AeatSyncChoice) => {
      if (profile === undefined || runUncertain || going) return;
      setFailure(null);
      if (connected) {
        wanted.current = choice;
        preparing.current = true;
        setParked(false);
        setStage({ kind: "before" });
        return;
      }
      setStarting(true);
      try {
        await request(choice);
      } catch (error) {
        setFailure(aeatSyncFailure(error) === "unknown" ? "unknown" : "failed");
      } finally {
        setStarting(false);
        refresh();
      }
    },
    [connected, profile, refresh, request, runUncertain, going],
  );
  // The checks passed and the person is signed in: the update is asked of
  // the host, and the page follows it.
  const checked = useCallback(async () => {
    if (!preparing.current) return;
    preparing.current = false;
    if (runUncertain || going) {
      setStage({ kind: "overview" });
      refreshRun();
      return;
    }
    try {
      await request(wanted.current);
      setStage({ kind: "update" });
    } catch (error) {
      setFailure(aeatSyncFailure(error) === "unknown" ? "unknown" : "failed");
      setStage({ kind: "overview" });
    } finally {
      refresh();
      refreshRun();
    }
  }, [request, refresh, refreshRun, runUncertain, going]);
  const leave = useCallback(() => {
    preparing.current = false;
    setStage({ kind: "overview" });
  }, []);
  const park = useCallback(() => {
    setParked(true);
    setStage({ kind: "overview" });
  }, []);
  const finish = useCallback(() => {
    setStage({ kind: "overview" });
    refresh();
  }, [refresh]);
  const { resume } = run;
  const signedBackIn = useCallback(() => void resume(), [resume]);

  const served = new Map(status.data?.areas.map((a) => [a.area, a]));
  const rows = AEAT_SYNC_AREAS.map((id) => ({ id, area: served.get(id) }));
  const bringable = (status.data?.areas ?? [])
    .filter((area) => area.update === "bring")
    .map((area) => area.area)
    .filter((area): area is AeatSyncBringArea => area !== "borrador");

  // An update asked from another page waits for the served areas and the
  // run's standing; an update already going is followed instead. Only the
  // asked areas the host serves as brought from AEAT are offered.
  const servedAreas = status.data?.areas;
  useEffect(() => {
    if (asked === null || !servedAreas || runUncertain) return;
    const areas = asked.filter((area) =>
      servedAreas.some((held) => held.area === area && held.update === "bring"),
    );
    if (!going && areas.length > 0)
      setAsking({
        areas,
        title: t("desktop.aeat_sync.update_area", {
          area: listOf(
            language,
            areas.map((area) => t(`desktop.aeat_sync.area.${area}.name`)),
          ),
        }),
        choose: false,
      });
    onAskedHandled?.();
  }, [asked, servedAreas, runUncertain, going, t, language, onAskedHandled]);
  const title = t("desktop.aeat_sync.title");
  // The page's one action sits in the header, so it stays in view while the
  // body scrolls.
  const header = (action?: ReactNode) => (
    <PaneHeader
      title={title}
      controls={pane.controls}
      onToggleMaximize={pane.onToggleMaximize}
    >
      {action && (
        <>
          <span className="flex-1" />
          {action}
        </>
      )}
    </PaneHeader>
  );
  const shell =
    "aeat-sync-page @container/aeat relative flex min-h-0 flex-1 flex-col outline-none";
  const hasResults =
    snapshot?.state === "done" || snapshot?.state === "stopped";
  const ended = !runUncertain && hasResults;
  if (prepare && connected && stage.kind === "before")
    return (
      <section
        ref={page}
        tabIndex={-1}
        aria-label={t("desktop.aeat_sync.title")}
        className={shell}
      >
        {header()}
        <SyncBody label={t("desktop.aeat_sync.title")}>
          <div className="mx-auto flex w-full max-w-page flex-col gap-4 p-4">
            <AeatSyncFlow
              port={prepare}
              locale={language}
              onReady={checked}
              onClose={leave}
              onOpenAccess={onOpenAccess}
            />
          </div>
        </SyncBody>
      </section>
    );
  if (
    prepare &&
    connected &&
    stage.kind === "update" &&
    (runUncertain || snapshot !== null)
  )
    return (
      <section
        ref={page}
        tabIndex={-1}
        aria-label={t("desktop.aeat_sync.title")}
        className={shell}
      >
        {header(
          ended && (
            <Button onClick={finish}>
              {t("desktop.aeat_sync.progress.done_all")}
            </Button>
          ),
        )}
        <SyncBody label={t("desktop.aeat_sync.title")}>
          <div className="mx-auto flex w-full max-w-page flex-col gap-4 p-4">
            {/* A finished update with every part in order is told by its
                results alone. */}
            {(!ended ||
              snapshot?.state === "stopped" ||
              (snapshot !== null && aeatSyncRunProblems(snapshot) > 0)) && (
              <AeatSyncRunView
                run={run}
                paused={
                  <AeatSyncFlow
                    port={prepare}
                    locale={language}
                    reason="session_ended"
                    onReady={signedBackIn}
                    onClose={park}
                    onOpenAccess={onOpenAccess}
                  />
                }
              />
            )}
            {hasResults && results && profile !== undefined && (
              <Results
                port={results}
                retryBlocked={runUncertain || run.busy}
                profile={profile}
                language={language}
                onOpenAeat={onOpenAeat}
                onOpenExternal={onOpenExternal}
                onReviewCensus={onReviewCensus}
              />
            )}
          </div>
        </SyncBody>
      </section>
    );

  return (
    <section
      ref={page}
      tabIndex={-1}
      aria-label={t("desktop.aeat_sync.title")}
      className={shell}
    >
      {header(
        <Button
          disabled={starting || going || runUncertain || bringable.length === 0}
          onClick={() =>
            setAsking({
              areas: bringable,
              title: t("desktop.aeat_sync.bring_all"),
              choose: true,
            })
          }
        >
          {starting ? <Spinner /> : <Icon name="sync" size="sm" />}
          {t("desktop.aeat_sync.bring_all")}
        </Button>,
      )}
      <SyncBody label={t("desktop.aeat_sync.title")}>
        <div className="mx-auto flex w-full max-w-page flex-col gap-4 p-4">
          {runUncertain && <AeatSyncRunView run={run} />}
          {failure && (
            <Alert role="alert" tone="danger" icon={<Icon name="alert" />}>
              {t(
                failure === "unknown"
                  ? "desktop.aeat_sync.start_unknown"
                  : "desktop.aeat_sync.start_failed",
              )}
            </Alert>
          )}
          {status.error && (
            <Alert
              role="alert"
              tone="danger"
              icon={<Icon name="alert" />}
              data-testid="aeat-sync-error"
            >
              {t("desktop.aeat_sync.unavailable")}
              <span>
                <Button size="xs" variant="outline" onClick={refresh}>
                  {t("desktop.aeat_sync.retry")}
                </Button>
              </span>
            </Alert>
          )}
          {status.loading && !status.data && (
            <div
              role="status"
              className="flex items-center gap-2 text-muted-foreground"
            >
              <Spinner />
              {t("desktop.aeat_sync.loading")}
            </div>
          )}
          {status.data && (
            <ul
              aria-label={t("desktop.aeat_sync.areas")}
              className="grid gap-3 @2xl/aeat:grid-cols-2"
            >
              {rows.map(({ id, area }) => {
                const state = area?.state ?? "unavailable";
                const name = t(`desktop.aeat_sync.area.${id}.name`);
                const attempt = area ? lastTry(t, language, area) : null;
                const importing = area?.update === "import";
                const look = STATE_LOOK[state];
                const counts = (area?.counts ?? []).filter(
                  (count) => COUNT_KEYS[count.kind] && count.value > 0,
                );
                return (
                  <li
                    key={id}
                    data-area={id}
                    data-state={state}
                    className="flex flex-col gap-1.5 rounded-lg border bg-card p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
                      <h3 className="max-w-full min-w-0 text-base font-semibold [overflow-wrap:anywhere] text-foreground">
                        {name}
                      </h3>
                      {!importing && (
                        <Button
                          size="xs"
                          variant="outline"
                          className="shrink-0"
                          aria-label={t("desktop.aeat_sync.update_area", {
                            area: name,
                          })}
                          disabled={starting || going || runUncertain || !area}
                          onClick={() =>
                            setAsking({
                              areas: [id],
                              title: t("desktop.aeat_sync.update_area", {
                                area: name,
                              }),
                              choose: false,
                            })
                          }
                        >
                          {t("desktop.aeat_sync.update")}
                        </Button>
                      )}
                    </div>
                    <p className="flex items-center gap-2 text-sm text-foreground">
                      <Icon
                        name={look.icon}
                        size="sm"
                        className={`shrink-0 ${look.tone}`}
                      />
                      <span className="min-w-0">
                        {area
                          ? standing(t, language, area)
                          : t("desktop.aeat_sync.state.unavailable")}
                      </span>
                    </p>
                    {attempt && (
                      <p className="text-sm text-muted-foreground">{attempt}</p>
                    )}
                    {counts.length > 0 && (
                      <ul className="flex flex-wrap gap-1.5">
                        {counts.map((count) => (
                          <li key={count.kind}>
                            <Badge>
                              {t(COUNT_KEYS[count.kind] ?? "", {
                                count: count.value,
                              })}
                            </Badge>
                          </li>
                        ))}
                      </ul>
                    )}
                    {importing &&
                      (results && profile !== undefined ? (
                        <BorradorGuide
                          port={results}
                          profile={profile}
                          page={status.data?.borrador_page ?? null}
                          years={status.data?.borrador_years ?? []}
                          locale={language}
                          onOpenPage={onOpenExternal}
                          onImported={refresh}
                        />
                      ) : (
                        <div>
                          <Button size="xs" variant="outline" disabled>
                            <Icon name="upload" size="xs" />
                            {t("desktop.aeat_sync.results.borrador.import")}
                          </Button>
                        </div>
                      ))}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </SyncBody>
      <Dialog
        open={asking !== null}
        onOpenChange={(value) => {
          if (!value) setAsking(null);
        }}
      >
        <DialogContent
          windowName="aeat-sync-choice"
          closeLabel={t("desktop.aeat_sync.before.cancel")}
        >
          {asking?.choose && profile !== undefined ? (
            <UpdateChoice
              port={port}
              profile={profile}
              offered={bringable}
              title={asking.title}
              onCancel={() => setAsking(null)}
              onChoose={(choice) => {
                setAsking(null);
                void start(choice);
              }}
            />
          ) : (
            <>
              <DialogHeader>
                <DialogTitle>{asking?.title}</DialogTitle>
                <DialogDescription>
                  {t("desktop.aeat_sync.confirm")}
                </DialogDescription>
              </DialogHeader>
              <DialogFooter>
                <Button variant="outline" onClick={() => setAsking(null)}>
                  {t("desktop.aeat_sync.before.cancel")}
                </Button>
                <Button
                  className="aeat-sync-confirm"
                  onClick={() => {
                    const areas = (asking?.areas ?? []).filter(
                      (area): area is AeatSyncBringArea => area !== "borrador",
                    );
                    setAsking(null);
                    void start({ kind: "queue", request: { areas } });
                  }}
                >
                  <Icon name="sync" size="xs" />
                  {t("desktop.aeat_sync.update")}
                </Button>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>
    </section>
  );
});
