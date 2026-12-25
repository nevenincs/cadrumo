import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import { useScrolls } from "@/components/ui/useScrolls";
import { SidePaneNotices } from "../panes/SidePaneNotices";
import {
  AEAT_SYNC_AREAS,
  aeatSyncFailure,
  useAeatSync,
  type AeatSyncArea,
  type AeatSyncCountKind,
  type AeatSyncPort,
} from "../../shell/aeatSync";
import type { AeatSyncPreparePort } from "../../shell/aeatSyncPrepare";
import type { LedgerPort } from "../../shell/ledger";
import type { CensoPort } from "../../shell/profileCenso";
import {
  useAeatSyncResults,
  type AeatSyncResultsPort,
} from "../../shell/aeatSyncResults";
import {
  aeatSyncRunProblems,
  useAeatSyncRun,
  type AeatSyncRunPort,
} from "../../shell/aeatSyncRun";
import { formatInstantDay } from "../../shared/dateFormats";
import { useStrings, type Translate } from "../../shell/strings";
import { AeatSyncRunView } from "./AeatSyncProgress";
import { BorradorGuide } from "./BorradorGuide";
import { MessageResults } from "./MessageResults";
import type { MessageDoors } from "./messageDoors";
import { Results } from "./Results";
import { AeatSyncButton } from "./AeatSyncButton";
import { AeatSyncPanel, type AeatSyncChoice } from "./AeatSyncPanel";
import type { AeatSyncBringArea } from "../../shell/aeatSyncContract";
import type { AeatSyncPreselect } from "../../shell/useAeatSyncAsk";

// Only the counts that ask for something, and the register's size, which is
// that area's whole summary: the rest are in the results.
const COUNT_KEYS: Partial<Record<AeatSyncCountKind, string>> = {
  unread_notifications: "desktop.aeat_sync.count.unread_notifications",
  expediente_declarations: "desktop.aeat_sync.count.expediente_declarations",
  filed_aeat_only: "desktop.aeat_sync.count.filed_aeat_only",
  filed_differing: "desktop.aeat_sync.count.filed_differing",
  borrador_refused: "desktop.aeat_sync.count.borrador_refused",
};

/** The card's one quiet line: the day the area was last downloaded, or that
 * it never was. Anything to act on is a notice in the status pane. */
function dated(
  t: Translate,
  locale: string,
  area: AeatSyncArea | undefined,
): string {
  if (area?.state === "never_brought")
    return t("desktop.aeat_sync.state.never_brought");
  if (area?.captured_at)
    return t("desktop.aeat_sync.state.current", {
      date: formatInstantDay(locale, area.captured_at),
    });
  if (area?.state === "current")
    return t("desktop.aeat_sync.state.current_undated");
  return t("desktop.aeat_sync.state.unavailable");
}

/** The tab's body, which scrolls under its action row. It is a Tab stop while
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

/** The status pane's quiet word for an area, only where there is something
 * to do: its last download did not finish, or its saved copy has to be
 * brought again. */
function attention(
  t: Translate,
  locale: string,
  area: AeatSyncArea,
  name: string,
): string | null {
  if (area.state === "capture_refused")
    return t("desktop.aeat_sync.state.capture_refused");
  if (area.state === "capture_unreadable")
    return t("desktop.aeat_sync.state.capture_unreadable");
  const attempt = area.last_attempt;
  if (attempt?.outcome !== "failed" && attempt?.outcome !== "unknown")
    return null;
  return t("desktop.aeat_sync.attempt_unfinished", {
    area: name,
    date: formatInstantDay(locale, attempt.at),
  });
}

/**
 * The messages the profile holds from its last capture, listed in their area
 * so the Messages button reaches them. It reads only what is stored; a stored
 * PDF opens here, and only the person's own choice asks anything of AEAT.
 */
function CapturedMessages({
  doors,
  language,
}: {
  doors: MessageDoors;
  language: string;
}) {
  const t = useStrings();
  const results = useAeatSyncResults(doors.port, doors.profile, language);
  if (results.failed && !results.data)
    return (
      <SidePaneNotices>
        <Alert role="alert" tone="danger" icon={<Icon name="alert" />}>
          {t("desktop.aeat_sync.results.unavailable")}
          <span>
            <Button
              size="xs"
              variant="outline"
              onClick={results.refresh}
              pending={results.loading}
            >
              {t("desktop.aeat_sync.results.reload")}
            </Button>
          </span>
        </Alert>
      </SidePaneNotices>
    );
  if (!results.data)
    return (
      <p
        role="status"
        className="flex items-center gap-2 text-sm text-muted-foreground"
      >
        <Spinner />
        {t("desktop.aeat_sync.results.loading")}
      </p>
    );
  return (
    <MessageResults
      served={results.data.messages}
      language={language}
      doors={doors}
      onChanged={results.refresh}
    />
  );
}

// Messages from AEAT ask something of the person, so their area comes first
// and spans the width, with its list in it.
const OVERVIEW_ORDER = [
  "notifications" as const,
  ...AEAT_SYNC_AREAS.filter((id) => id !== "notifications"),
];

// Where the tab stands: the overview of what was brought, or the update
// itself and then its results.
type Stage = { kind: "overview" } | { kind: "update" };

/**
 * What the person has from AEAT, area by area: whether it was ever brought,
 * how current it is and the counts the host serves, with a way to bring it
 * again. An update checks what it needs (saying so only when something
 * blocks), runs in view and ends in its results; an update still going is
 * shown again when the tab is. It draws served values only; the host owns
 * what is current. `results` carries the Borrador import and the results;
 * without `prepare` and `run` an update is only asked of the host.
 *
 * It is the Home page's AEAT sync tab and draws only its content: no title
 * and no page width. Its one action sits in a row above the body, so it stays
 * in view while the body scrolls; failures and passing statuses go to the
 * page's notices pane through `SidePaneNotices`.
 */
export const AeatSyncTab = memo(function AeatSyncTab({
  port,
  reader,
  language,
  shown,
  results,
  ledger,
  run: runPort,
  prepare,
  censo,
  onOpenAccess,
  onOpenExternal,
  onReviewCensus,
  asked = null,
  onAskedHandled,
}: {
  port: AeatSyncPort;
  reader: string;
  language: string;
  shown: boolean;
  results?: AeatSyncResultsPort;
  /** The profile's ledger port, which reads the pages of a stored PDF. */
  ledger?: LedgerPort;
  run?: AeatSyncRunPort;
  prepare?: AeatSyncPreparePort;
  /** The census's readiness check, which the panel asks before the census
   * can be chosen. */
  censo?: CensoPort;
  /** Opens the existing AEAT access editor in the profile. */
  onOpenAccess(): void;
  /** Opens an address the host served in the person's own browser. */
  onOpenExternal(url: string): void;
  /** Goes to the one review of the census against the profile. */
  onReviewCensus(): void;
  /** Data another page asked for: the tab opens its panel with that choice
   * made, as its own button does, then runs its checks and the update. */
  asked?: AeatSyncPreselect | null;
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
  // Signing in again to go on with a paused update, in the panel.
  const [signingIn, setSigningIn] = useState(false);
  // The panel that asks what to get, open with what was chosen for it.
  const [panel, setPanel] = useState<{ preselect?: AeatSyncPreselect } | null>(
    null,
  );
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
  // The panel's checks passed and the person is signed in (or there is no
  // check to make): the update is asked of the host, and the page follows it.
  const start = useCallback(
    async (choice: AeatSyncChoice) => {
      setPanel(null);
      if (profile === undefined) return;
      if (runUncertain || going) {
        refreshRun();
        return;
      }
      setFailure(null);
      setStarting(true);
      try {
        if (choice.kind === "whole") await port.startWholeHistory(profile);
        else await port.start(profile, choice.request);
        if (connected) {
          setParked(false);
          setStage({ kind: "update" });
        }
      } catch (error) {
        setFailure(aeatSyncFailure(error) === "unknown" ? "unknown" : "failed");
      } finally {
        setStarting(false);
        refresh();
        if (connected) refreshRun();
      }
    },
    [port, connected, profile, refresh, refreshRun, runUncertain, going],
  );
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

  // Reading the messages again, asked from one of them.
  const downloadMessages = useCallback(() => {
    finish();
    setPanel({ preselect: { areas: ["notifications"] } });
  }, [finish]);
  const blocked = going || runUncertain;
  const doors = useMemo<MessageDoors | null>(
    () =>
      results && profile !== undefined
        ? {
            port: results,
            profile,
            reader,
            ledger,
            prepare,
            blocked,
            onOpenAccess,
            onOpenExternal,
            onDownload: downloadMessages,
          }
        : null,
    [
      results,
      profile,
      reader,
      ledger,
      prepare,
      blocked,
      onOpenAccess,
      onOpenExternal,
      downloadMessages,
    ],
  );

  const served = new Map(status.data?.areas.map((a) => [a.area, a]));
  const rows = OVERVIEW_ORDER.map((id) => ({ id, area: served.get(id) }));
  const bringable = (status.data?.areas ?? [])
    .filter((area) => area.update === "bring")
    .map((area) => area.area)
    .filter((area): area is AeatSyncBringArea => area !== "borrador");

  // Data asked for from another page waits for the served areas and the
  // run's standing; an update already going is followed instead. Only the
  // asked areas the host serves as brought from AEAT are chosen.
  const servedAreas = status.data?.areas;
  useEffect(() => {
    if (asked === null || !servedAreas || runUncertain) return;
    const areas = asked.areas.filter((area) =>
      servedAreas.some((held) => held.area === area && held.update === "bring"),
    );
    if (!going && areas.length > 0)
      setPanel({ preselect: { ...asked, areas } });
    onAskedHandled?.();
  }, [asked, servedAreas, runUncertain, going, onAskedHandled]);
  const title = t("desktop.aeat_sync.title");
  const hasResults =
    snapshot?.state === "done" || snapshot?.state === "stopped";
  const ended = !runUncertain && hasResults;
  const updating =
    prepare !== undefined &&
    connected &&
    stage.kind === "update" &&
    (runUncertain || snapshot !== null);
  const overview = !updating;

  let action: ReactNode = null;
  if (updating && ended)
    action = (
      <Button onClick={finish}>
        {t("desktop.aeat_sync.progress.done_all")}
      </Button>
    );
  else if (overview)
    action = (
      <AeatSyncButton
        short
        pending={starting}
        disabled={going || runUncertain || bringable.length === 0}
        onAsk={() => setPanel({})}
      />
    );

  let content: ReactNode;
  if (updating && prepare)
    content = (
      <>
        {/* A finished update with every part in order is told by its
            results alone. */}
        {(!ended ||
          snapshot?.state === "stopped" ||
          (snapshot !== null && aeatSyncRunProblems(snapshot) > 0)) && (
          <AeatSyncRunView run={run} onSignIn={() => setSigningIn(true)} />
        )}
        {hasResults && results && profile !== undefined && doors && (
          <Results
            port={results}
            retryBlocked={runUncertain || run.busy}
            profile={profile}
            language={language}
            onOpenExternal={onOpenExternal}
            onReviewCensus={onReviewCensus}
            messages={doors}
          />
        )}
      </>
    );
  else
    content = (
      <>
        {runUncertain && <AeatSyncRunView run={run} />}
        {(failure || status.error) && (
          <SidePaneNotices>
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
          </SidePaneNotices>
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
              const notice = area ? attention(t, language, area, name) : null;
              const importing = area?.update === "import";
              // The messages listed once captured; their groups carry
              // the unread count, so the badge is not said twice.
              const listed =
                id === "notifications" &&
                doors !== null &&
                area !== undefined &&
                area.captured_at !== null &&
                area.state !== "never_brought";
              const counts = (area?.counts ?? []).filter(
                (count) =>
                  COUNT_KEYS[count.kind] &&
                  count.value > 0 &&
                  !(listed && count.kind === "unread_notifications"),
              );
              return (
                <li
                  key={id}
                  data-area={id}
                  data-state={state}
                  className={cn(
                    "flex flex-col gap-1.5 rounded-lg border bg-card p-3",
                    id === "notifications" && "@2xl/aeat:col-span-2",
                  )}
                >
                  <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
                    <h3 className="max-w-full min-w-0 text-base font-semibold [overflow-wrap:anywhere] text-foreground">
                      {name}
                    </h3>
                    {!importing && id !== "borrador" && (
                      <AeatSyncButton
                        className="shrink-0"
                        name={name}
                        iconOnly
                        preselect={{ areas: [id] }}
                        disabled={starting || going || runUncertain || !area}
                        onAsk={(preselect) => setPanel({ preselect })}
                      />
                    )}
                  </div>
                  {/* One line, always drawn, so the card never grows; what
                      needs doing is a notice in the status pane. */}
                  <p className="flex h-control-xs items-center text-sm text-muted-foreground">
                    <span className="min-w-0 truncate">
                      {dated(t, language, area)}
                    </span>
                  </p>
                  {notice && (
                    <SidePaneNotices>
                      <Alert tone="neutral" icon={<Icon name="info" />}>
                        <AlertTitle>{name}</AlertTitle>
                        {notice}
                      </Alert>
                    </SidePaneNotices>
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
                  {listed && doors && (
                    <CapturedMessages doors={doors} language={language} />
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
      </>
    );

  return (
    <section
      aria-label={title}
      className="aeat-sync-page @container/aeat relative flex min-h-0 flex-1 flex-col"
    >
      <div className="flex h-12 shrink-0 items-center justify-end gap-2 px-4">
        {action}
      </div>
      <SyncBody label={title}>
        <div className="flex w-full flex-col gap-4 px-4 pb-4">{content}</div>
      </SyncBody>
      {updating && signingIn && profile !== undefined && (
        <AeatSyncPanel
          port={port}
          prepare={prepare}
          profile={profile}
          offered={bringable}
          locale={language}
          resume
          onOpenAccess={onOpenAccess}
          onChoose={() => {
            setSigningIn(false);
            signedBackIn();
          }}
          onClose={() => {
            setSigningIn(false);
            park();
          }}
        />
      )}
      {overview && panel && profile !== undefined && (
        <AeatSyncPanel
          port={port}
          prepare={connected ? prepare : undefined}
          censo={censo}
          profile={profile}
          offered={bringable}
          preselect={panel.preselect}
          locale={language}
          onOpenAccess={onOpenAccess}
          onChoose={(choice) => void start(choice)}
          onClose={() => setPanel(null)}
        />
      )}
    </section>
  );
});
