import type { ComponentProps } from "react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import { formatInstantDay } from "../shared/dateFormats";
import { useAeatSync, type AeatSyncPort } from "../shell/aeatSync";
import {
  useAeatSyncResults,
  type AeatSyncResultsPort,
} from "../shell/aeatSyncResults";
import { useStrings } from "../shell/strings";
import { PastFilings } from "./home/PastFilings";
import { SidePaneNotices } from "./panes/SidePaneNotices";

/**
 * Home's Past filings tab: the profile's filed returns, each set against
 * what the AEAT sync results hold of it, read through the one results read
 * the AEAT sync tab shows. A return the results do not hold wears no match:
 * nothing captured is not nothing at the AEAT. Where the AEAT side is not
 * read yet, could not be read or may be out of date, the list stays and the
 * status pane says so.
 */
export function PastFilingsTab({
  aeat,
  results,
  onUpdate,
  ...list
}: Omit<ComponentProps<typeof PastFilings>, "filed"> & {
  /** What was brought from the AEAT and when; absent where the host has no
   * AEAT sync. */
  aeat?: AeatSyncPort;
  /** The AEAT sync results; absent where the host serves none. */
  results?: AeatSyncResultsPort;
  /** Asks the AEAT sync for an update of the filed declarations. */
  onUpdate?: () => void;
}) {
  const t = useStrings();
  const { reader, language, shown } = list;
  const status = useAeatSync(
    results ? aeat : undefined,
    reader,
    language,
    shown,
  );
  const profile = status.data?.profile_id ?? null;
  const read = useAeatSyncResults(results, profile, language);
  const area = status.data?.areas.find((held) => held.area === "filed");
  const filed = read.data?.filed ?? null;

  let notice: { tone: "neutral" | "warning" | "danger"; words: string } | null =
    null;
  let retry = false;
  if (!results || !aeat || reader === null) notice = null;
  else if ((status.error && !status.data) || (read.failed && !read.data)) {
    notice = {
      tone: "danger",
      words: t("desktop.aeat_sync.results.unavailable"),
    };
    retry = true;
  } else if (area?.state === "never_brought")
    notice = {
      tone: "neutral",
      words: t("desktop.aeat_sync.state.never_brought"),
    };
  else if (area?.state === "unavailable")
    notice = {
      tone: "warning",
      words: t("desktop.aeat_sync.state.unavailable"),
    };
  else if (area?.state === "possibly_stale")
    notice = {
      tone: "warning",
      words: area.captured_at
        ? t("desktop.aeat_sync.state.possibly_stale", {
            date: formatInstantDay(language, area.captured_at),
          })
        : t("desktop.aeat_sync.state.possibly_stale_undated"),
    };
  const reading =
    results && aeat && reader !== null && notice === null && !read.data;

  return (
    <>
      <PastFilings {...list} filed={filed} />
      {notice && (
        <SidePaneNotices>
          <Alert
            className="past-filings-aeat"
            data-state={retry ? "failed" : area?.state}
            role={retry ? "alert" : "status"}
            tone={notice.tone}
            icon={
              <Icon name={notice.tone === "neutral" ? "pending" : "alert"} />
            }
          >
            <AlertTitle>{t("desktop.aeat_sync.area.filed.name")}</AlertTitle>
            <AlertDescription>{notice.words}</AlertDescription>
            {retry ? (
              <span>
                <Button
                  size="xs"
                  variant="outline"
                  pending={read.loading || status.loading}
                  onClick={() => {
                    status.refresh();
                    read.refresh();
                  }}
                >
                  {t("desktop.aeat_sync.results.reload")}
                </Button>
              </span>
            ) : (
              onUpdate && (
                <span>
                  <Button size="xs" variant="outline" onClick={onUpdate}>
                    {t("desktop.aeat_sync.update")}
                  </Button>
                </span>
              )
            )}
          </Alert>
        </SidePaneNotices>
      )}
      {reading && (
        <SidePaneNotices>
          <Alert
            className="past-filings-aeat"
            data-state="reading"
            icon={<Spinner />}
          >
            <AlertTitle>{t("desktop.aeat_sync.area.filed.name")}</AlertTitle>
            <AlertDescription>
              {t("desktop.aeat_sync.results.loading")}
            </AlertDescription>
          </Alert>
        </SidePaneNotices>
      )}
    </>
  );
}
