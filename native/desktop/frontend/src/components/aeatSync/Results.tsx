import { memo, useCallback, useRef, useState } from "react";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import {
  AEAT_SYNC_AREAS,
  aeatSyncFailure,
  type AeatSyncAreaId,
} from "../../shell/aeatSync";
import {
  useAeatSyncResults,
  type AeatSyncFailedPart,
  type AeatSyncResult,
  type AeatSyncResultsPort,
} from "../../shell/aeatSyncResults";
import { formatInstantDay } from "../../shared/dateFormats";
import { SidePaneNotices } from "../panes/SidePaneNotices";
import { useStrings, type Translate } from "../../shell/strings";
import { BorradorGuide } from "./BorradorGuide";
import { FiledResults } from "./FiledResults";
import { NotificationResults } from "./NotificationResults";
import { OUTCOME_ICONS } from "./outcomeIcons";
import { UnknownWarning } from "./UnknownWarning";
import type { FiledRowAction } from "../../shell/aeatSyncContract";

/** A count's sentence, in its singular or plural form. */
function counted(t: Translate, key: string, count: number): string {
  return t(`${key}.${count === 1 ? "one" : "other"}`, { count });
}

/** What was new and what differs, in the words of the area. */
function news(t: Translate, result: AeatSyncResult): string[] {
  const lines: string[] = [];
  const { area, new_count: added, changed_count: changed } = result;
  const kind = area === "filed" || area === "notifications" ? area : "other";
  const listed = result.register_count;
  if (area === "expedientes" && listed !== null)
    lines.push(
      t(
        `desktop.aeat_sync.results.register_count.${listed === 1 ? "one" : "other"}`,
        { count: listed },
      ),
    );
  if (area !== "census" && added > 0)
    lines.push(counted(t, `desktop.aeat_sync.results.new.${kind}`, added));
  if (changed > 0)
    lines.push(
      counted(
        t,
        `desktop.aeat_sync.results.changed.${area === "census" || area === "filed" ? area : "other"}`,
        changed,
      ),
    );
  return lines;
}

/** How the last update of the area ended, in a sentence. */
function ending(t: Translate, result: AeatSyncResult): string {
  switch (result.outcome) {
    case "partial":
      return t("desktop.aeat_sync.results.partly");
    case "failed":
      return t(
        result.failed.length > 0 && news(t, result).length > 0
          ? "desktop.aeat_sync.results.partly"
          : "desktop.aeat_sync.results.failed",
      );
    case "unknown":
      return t("desktop.aeat_sync.results.unknown");
    case "not_available":
      return "";
    case "nothing_found":
      return result.area === "borrador"
        ? ""
        : t("desktop.aeat_sync.results.nothing_found");
    case "brought":
      return news(t, result).length === 0
        ? t("desktop.aeat_sync.results.nothing_new")
        : "";
  }
}

function partName(t: Translate, part: AeatSyncFailedPart): string | null {
  if (part.year !== null)
    return t("desktop.aeat_sync.results.part.year", { year: part.year });
  if (part.kind !== null) return t(`desktop.aeat_sync.part.${part.kind}`);
  return null;
}

/**
 * What came back from AEAT, one summary for each kind of data: what is new,
 * what differs from the profile, and what could not be updated and why, with
 * a way to try again. Each summary carries the detail that belongs to it. It
 * only reads: nothing here files or sends anything.
 */
export const Results = memo(function Results({
  port,
  profile,
  language,
  onOpenAeat,
  onOpenExternal,
  onReviewCensus,
  retryBlocked = false,
}: {
  port: AeatSyncResultsPort;
  profile: string;
  language: string;
  retryBlocked?: boolean;
  /** Opens the in-app AEAT browser at its start page. */
  onOpenAeat(): void;
  /** Opens an address the host served in the person's own browser. */
  onOpenExternal(url: string): void;
  /** Goes to the profile's comparison of its details with AEAT's. */
  onReviewCensus(): void;
}) {
  const t = useStrings();
  const results = useAeatSyncResults(port, profile, language);
  const { refresh } = results;
  const [trying, setTrying] = useState<string | null>(null);
  const retrying = useRef(false);
  // The host owns run uncertainty; retain its acknowledgement requirement by scope.
  const uncertain = useRef(new Set<string>());
  // The area or part whose outcome is unknown, awaiting the person's word to
  // read it again.
  const [confirming, setConfirming] = useState<string | null>(null);
  const [trouble, setTrouble] = useState<
    Partial<Record<AeatSyncAreaId, "failed" | "unknown">>
  >({});
  const retry = useCallback(
    async (
      area: AeatSyncAreaId,
      part: number | null,
      acknowledgedUnknown: boolean,
    ) => {
      if (retryBlocked || retrying.current) return;
      const key = `${area}:${part ?? "all"}`;
      const hasUnknown = () =>
        [...uncertain.current].some((held) => held.startsWith(`${area}:`));
      const needsAcknowledgement =
        uncertain.current.has(key) ||
        uncertain.current.has(`${area}:all`) ||
        (part === null && hasUnknown());
      if (needsAcknowledgement && !acknowledgedUnknown) {
        setConfirming(key);
        return;
      }
      retrying.current = true;
      setConfirming(null);
      setTrying(key);
      setTrouble((now) => {
        const next = { ...now };
        if (!hasUnknown()) delete next[area];
        return next;
      });
      try {
        await port.retry(profile, area, part, acknowledgedUnknown);
        if (acknowledgedUnknown) {
          if (part === null) {
            for (const held of uncertain.current)
              if (held.startsWith(`${area}:`)) uncertain.current.delete(held);
          } else uncertain.current.delete(key);
        }
        setTrouble((now) => {
          const next = { ...now };
          if (hasUnknown()) next[area] = "unknown";
          else delete next[area];
          return next;
        });
      } catch (error) {
        if (aeatSyncFailure(error) === "unknown") uncertain.current.add(key);
        setTrouble((now) => ({
          ...now,
          [area]: hasUnknown() ? "unknown" : "failed",
        }));
      } finally {
        retrying.current = false;
        setTrying(null);
        refresh();
      }
    },
    [port, profile, refresh, retryBlocked],
  );
  // A row's read settles in the host, which serves where it stands on the
  // next read of the results.
  const rowAction = useCallback(
    async (row: string, action: FiledRowAction, acknowledged: boolean) => {
      try {
        await port.rowAction(profile, row, action, acknowledged);
      } finally {
        refresh();
      }
    },
    [port, profile, refresh],
  );

  if (results.failed && !results.data)
    return (
      <SidePaneNotices>
        <Alert role="alert" tone="danger" icon={<Icon name="alert" />}>
          {t("desktop.aeat_sync.results.unavailable")}
          <span>
            <Button
              size="xs"
              variant="outline"
              onClick={refresh}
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
      <div
        role="status"
        className="flex items-center gap-2 text-muted-foreground"
      >
        <Spinner />
        {t("desktop.aeat_sync.results.loading")}
      </div>
    );

  const { data } = results;
  const served = new Map(data.areas.map((result) => [result.area, result]));
  return (
    <div
      className="@container/aeat flex flex-col gap-3"
      data-testid="aeat-sync-results"
    >
      {results.failed && (
        <SidePaneNotices>
          <Alert role="alert" tone="warning" icon={<Icon name="alert" />}>
            {t("desktop.aeat_sync.results.refresh_failed")}
            <span>
              <Button
                size="xs"
                variant="outline"
                onClick={refresh}
                pending={results.loading}
              >
                {t("desktop.aeat_sync.results.reload")}
              </Button>
            </span>
          </Alert>
        </SidePaneNotices>
      )}
      <ul
        aria-label={t("desktop.aeat_sync.results.title")}
        aria-busy={results.loading || undefined}
        className="flex flex-col gap-3"
      >
        {AEAT_SYNC_AREAS.flatMap((id) => {
          const result = served.get(id);
          return result ? [result] : [];
        }).map((result) => {
          const name = t(`desktop.aeat_sync.area.${result.area}.name`);
          const lines = news(t, result);
          const sentence = ending(t, result);
          const day =
            result.at && (result.outcome !== "failed" || lines.length > 0)
              ? formatInstantDay(language, result.at)
              : null;
          const busy = trying?.startsWith(`${result.area}:`) ?? false;
          const problem = trouble[result.area];
          const confirmed =
            result.outcome !== "failed" && result.outcome !== "unknown";
          return (
            <li
              key={result.area}
              data-area={result.area}
              data-outcome={result.outcome}
              className="flex flex-col gap-3 rounded-lg border bg-card p-3"
            >
              <div className="flex items-start gap-2">
                <Icon
                  name={OUTCOME_ICONS[result.outcome]}
                  size="sm"
                  className="mt-1 shrink-0 text-muted-foreground"
                />
                <span className="min-w-0 flex-1">
                  <h3 className="text-base font-semibold text-foreground">
                    {name}
                  </h3>
                  {day && (
                    <p className="text-sm text-muted-foreground">
                      {t("desktop.aeat_sync.results.updated", { date: day })}
                    </p>
                  )}
                </span>
                {result.area === "census" && result.review_pending && (
                  <Button size="xs" onClick={onReviewCensus}>
                    {t("desktop.aeat_sync.results.census_review")}
                  </Button>
                )}
                {result.outcome === "failed" && result.failed.length > 1 && (
                  <Button
                    size="xs"
                    variant="outline"
                    pending={busy}
                    disabled={retryBlocked || trying !== null}
                    aria-label={t("desktop.aeat_sync.results.retry_named", {
                      name,
                    })}
                    onClick={() => void retry(result.area, null, false)}
                  >
                    {t("desktop.aeat_sync.results.retry")}
                  </Button>
                )}
              </div>
              {(lines.length > 0 || sentence) && (
                <ul className="flex flex-col gap-0.5 text-base text-foreground">
                  {lines.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                  {sentence && <li>{sentence}</li>}
                </ul>
              )}
              {result.failed.length > 0 && (
                <ul
                  aria-label={t("desktop.aeat_sync.results.problems", { name })}
                  className="flex flex-col gap-2"
                >
                  {result.failed.map((part) => {
                    const label = partName(t, part);
                    return (
                      <li
                        key={part.part}
                        className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md bg-accent px-3 py-2"
                      >
                        <span className="min-w-0 flex-1 basis-56">
                          {label && (
                            <span className="block text-sm font-medium text-foreground">
                              {label}
                            </span>
                          )}
                          <span
                            className={
                              label
                                ? "block text-sm text-muted-foreground"
                                : "block text-sm text-foreground"
                            }
                          >
                            {t(
                              `desktop.aeat_sync.results.reason.${part.reason}`,
                            )}
                          </span>
                        </span>
                        {/* Its warning goes to the notices; the button
                            stays where it is meanwhile. */}
                        {confirming === `${result.area}:${part.part}` && (
                          <UnknownWarning
                            subject={label ?? name}
                            busy={retryBlocked || trying !== null}
                            onProceed={() =>
                              void retry(result.area, part.part, true)
                            }
                            onCancel={() => setConfirming(null)}
                          />
                        )}
                        <Button
                          size="xs"
                          variant="outline"
                          pending={trying === `${result.area}:${part.part}`}
                          disabled={
                            retryBlocked ||
                            trying !== null ||
                            confirming === `${result.area}:${part.part}`
                          }
                          aria-label={t(
                            "desktop.aeat_sync.results.retry_named",
                            {
                              name: label ?? name,
                            },
                          )}
                          onClick={() =>
                            void retry(result.area, part.part, false)
                          }
                        >
                          {t("desktop.aeat_sync.results.retry")}
                        </Button>
                      </li>
                    );
                  })}
                </ul>
              )}
              {result.not_available.length > 0 && (
                <ul className="flex flex-col gap-1">
                  {result.not_available.map((part) => {
                    const label = partName(t, part);
                    return (
                      <li
                        key={part.part}
                        data-state="not_available"
                        className="text-sm text-muted-foreground"
                      >
                        {label
                          ? t("desktop.aeat_sync.results.not_available_named", {
                              name: label,
                              reason: t(
                                `desktop.aeat_sync.results.reason.${part.reason}`,
                              ),
                            })
                          : t(
                              `desktop.aeat_sync.results.reason.${part.reason}`,
                            )}
                      </li>
                    );
                  })}
                </ul>
              )}
              {confirming === `${result.area}:all` && (
                <UnknownWarning
                  subject={name}
                  busy={retryBlocked || trying !== null}
                  onProceed={() => void retry(result.area, null, true)}
                  onCancel={() => setConfirming(null)}
                />
              )}
              {(result.outcome === "unknown" ||
                confirming === `${result.area}:all`) && (
                <div>
                  <Button
                    size="xs"
                    variant="outline"
                    pending={busy}
                    disabled={
                      retryBlocked ||
                      trying !== null ||
                      confirming === `${result.area}:all`
                    }
                    onClick={() => setConfirming(`${result.area}:all`)}
                  >
                    {t("desktop.aeat_sync.results.retry")}
                  </Button>
                </div>
              )}
              {problem && (
                <SidePaneNotices>
                  <Alert
                    role="alert"
                    tone="danger"
                    icon={<Icon name="alert" />}
                  >
                    <AlertTitle>{name}</AlertTitle>
                    {t(
                      problem === "unknown"
                        ? "desktop.aeat_sync.results.retry_unknown"
                        : "desktop.aeat_sync.results.retry_failed",
                    )}
                  </Alert>
                </SidePaneNotices>
              )}
              {result.area === "filed" &&
                (confirmed || data.filed.length > 0) && (
                  <FiledResults
                    rows={data.filed}
                    language={language}
                    blocked={retryBlocked}
                    onAction={rowAction}
                  />
                )}
              {result.area === "notifications" &&
                (confirmed || data.notifications.length > 0) && (
                  <NotificationResults
                    rows={data.notifications}
                    language={language}
                    onOpenAeat={onOpenAeat}
                    documents={{ port, profile, blocked: retryBlocked }}
                  />
                )}
              {result.area === "borrador" && (
                <BorradorGuide
                  port={port}
                  profile={profile}
                  page={data.borrador_page}
                  years={data.borrador_years}
                  locale={language}
                  onOpenPage={onOpenExternal}
                  onImported={refresh}
                />
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
});
