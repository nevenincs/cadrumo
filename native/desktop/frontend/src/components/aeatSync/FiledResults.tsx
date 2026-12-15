import { useState } from "react";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { formatInstantDay } from "../../shared/dateFormats";
import {
  rowActionFailure,
  type FiledMatch,
  type FiledRow,
} from "../../shell/aeatSyncResults";
import { SidePaneNotices } from "../panes/SidePaneNotices";
import { useStrings, type Translate } from "../../shell/strings";
import { OUTCOME_ICONS } from "./outcomeIcons";
import { UnknownWarning } from "./UnknownWarning";
import type {
  FiledRowAction,
  FiledRowActionView,
} from "../../shell/aeatSyncContract";

/** Starts one read of AEAT for a row, named by the key the host served. It
 * rejects with the host's `{ code }` when the read could not start. */
export type FiledRowActionHandler = (
  row: string,
  action: FiledRowAction,
  acknowledgedUnknown: boolean,
) => Promise<void>;

const GROUPS: readonly FiledMatch[] = [
  "aeat_only",
  "differing",
  "local_only",
  "matched",
];

function title(t: Translate, row: FiledRow): string {
  return row.period
    ? t("desktop.aeat_sync.results.filed.title_period", {
        form: row.form,
        period: row.period,
        year: row.year,
      })
    : t("desktop.aeat_sync.results.filed.title_year", {
        form: row.form,
        year: row.year,
      });
}

/** Where one served action stands, in a sentence; nothing while idle. */
function standing(t: Translate, view: FiledRowActionView): string | null {
  switch (view.state) {
    case "idle":
      return null;
    case "running":
      return t("desktop.aeat_sync.results.filed.action.running");
    case "failed":
      return view.reason
        ? `${t("desktop.aeat_sync.results.filed.action.failed")} ${t(`desktop.aeat_sync.results.reason.${view.reason}`)}`
        : t("desktop.aeat_sync.results.filed.action.failed");
    default:
      return t(`desktop.aeat_sync.results.filed.action.${view.state}`);
  }
}

/**
 * The reads of AEAT the backend offered for one declaration, each with where
 * it stands. Only what the host served is shown and only the row's key is
 * sent back. An action whose last outcome is unknown asks first, since it may
 * already have been brought.
 */
function RowActions({
  rowKey,
  actions,
  name,
  blocked,
  onAction,
}: {
  rowKey: string;
  actions: readonly FiledRowActionView[];
  name: string;
  blocked: boolean;
  onAction: FiledRowActionHandler;
}) {
  const t = useStrings();
  const [starting, setStarting] = useState<FiledRowAction | null>(null);
  const [confirming, setConfirming] = useState<FiledRowAction | null>(null);
  const [trouble, setTrouble] = useState<"busy" | "failed" | "unknown" | null>(
    null,
  );
  const start = async (action: FiledRowAction, acknowledged: boolean) => {
    setConfirming(null);
    setTrouble(null);
    setStarting(action);
    try {
      await onAction(rowKey, action, acknowledged);
    } catch (error) {
      const code = rowActionFailure(error);
      setTrouble(code === "busy" || code === "unknown" ? code : "failed");
    } finally {
      setStarting(null);
    }
  };
  return (
    <div className="flex flex-col gap-1">
      <ul className="flex flex-wrap gap-x-4 gap-y-2">
        {actions.map((view) => {
          const running = starting === view.action || view.state === "running";
          const shown: FiledRowActionView = running
            ? { ...view, state: "running", reason: null }
            : view;
          const sentence = standing(t, shown);
          const label = t(
            `desktop.aeat_sync.results.filed.action.${view.action}`,
          );
          return (
            <li
              key={view.action}
              data-action={view.action}
              data-state={shown.state}
              className="flex flex-wrap items-center gap-2"
            >
              {/* Its warning goes to the notices; the button stays where
                  it is meanwhile. */}
              {confirming === view.action && (
                <UnknownWarning
                  subject={`${name}: ${label}`}
                  busy={blocked || starting !== null}
                  onProceed={() => void start(view.action, true)}
                  onCancel={() => setConfirming(null)}
                />
              )}
              <Button
                size="xs"
                variant="outline"
                pending={running}
                disabled={
                  blocked || starting !== null || confirming === view.action
                }
                aria-label={t("desktop.aeat_sync.results.filed.action.label", {
                  action: label,
                  name,
                })}
                onClick={() =>
                  view.state === "unknown"
                    ? setConfirming(view.action)
                    : void start(view.action, false)
                }
              >
                {label}
              </Button>
              {sentence && (
                <span
                  role={shown.state === "running" ? "status" : undefined}
                  className="flex items-center gap-1 text-sm text-muted-foreground"
                >
                  {shown.state !== "running" && shown.state !== "idle" && (
                    <Icon name={OUTCOME_ICONS[shown.state]} size="xs" />
                  )}
                  {sentence}
                </span>
              )}
            </li>
          );
        })}
      </ul>
      {trouble && (
        <SidePaneNotices>
          <Alert role="alert" tone="danger" icon={<Icon name="alert" />}>
            <AlertTitle>{name}</AlertTitle>
            {t(
              trouble === "busy"
                ? "desktop.aeat_sync.results.filed.action.busy"
                : trouble === "unknown"
                  ? "desktop.aeat_sync.results.filed.action.unknown"
                  : "desktop.aeat_sync.results.retry_failed",
            )}
          </Alert>
        </SidePaneNotices>
      )}
    </div>
  );
}

/** One declaration with its three separate facts: the profile's own record,
 * what AEAT shows, and whether AEAT's receipt was confirmed; and the reads of
 * AEAT the backend offered for it. */
function Row({
  row,
  language,
  blocked,
  onAction,
}: {
  row: FiledRow;
  language: string;
  blocked: boolean;
  onAction?: FiledRowActionHandler;
}) {
  const t = useStrings();
  const day = (value: string) => formatInstantDay(language, value);
  const record = row.record
    ? t(`desktop.aeat_sync.results.filed.record.${row.record.status}`, {
        date: day(row.record.on),
      })
    : t("desktop.aeat_sync.results.filed.record.none");
  const aeat = row.aeat
    ? t("desktop.aeat_sync.results.filed.aeat.shown", {
        date: day(row.aeat.seen_on),
      })
    : t("desktop.aeat_sync.results.filed.aeat.none");
  const confirmed = row.receipt === "confirmed";
  return (
    <li
      data-match={row.match}
      className="flex flex-col gap-1 border-t py-2 first:border-t-0"
    >
      <span className="flex flex-wrap items-center gap-2">
        <span className="text-base font-medium text-foreground">
          {title(t, row)}
        </span>
        {row.differences.map((difference) => (
          <Badge key={difference} variant="warning">
            {t(`desktop.aeat_sync.results.filed.differs.${difference}`)}
          </Badge>
        ))}
      </span>
      <dl className="grid gap-x-4 gap-y-1 text-sm @lg/aeat:grid-cols-3">
        <div>
          <dt className="text-muted-foreground">
            {t("desktop.aeat_sync.results.filed.column.record")}
          </dt>
          <dd className="text-foreground">{record}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">
            {t("desktop.aeat_sync.results.filed.column.aeat")}
          </dt>
          <dd className="text-foreground">{aeat}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">
            {t("desktop.aeat_sync.results.filed.column.receipt")}
          </dt>
          <dd className="flex items-center gap-1 text-foreground">
            <Icon name={confirmed ? "check" : "pending"} size="xs" />
            {t(
              confirmed
                ? "desktop.aeat_sync.results.filed.receipt.confirmed"
                : "desktop.aeat_sync.results.filed.receipt.not_confirmed",
            )}
          </dd>
        </div>
      </dl>
      {onAction && row.key !== null && row.actions.length > 0 && (
        <RowActions
          rowKey={row.key}
          actions={row.actions}
          name={title(t, row)}
          blocked={blocked}
          onAction={onAction}
        />
      )}
    </li>
  );
}

/**
 * Filed declarations as AEAT shows them, set against the profile's own
 * records: the ones only AEAT shows, the ones that differ, the ones only the
 * profile has, and the ones that match. The three facts of a declaration are
 * kept apart, so a matching record is never read as a confirmed receipt.
 * Each row offers the reads of AEAT the backend served for it; nothing here
 * sends anything to AEAT.
 */
export function FiledResults({
  rows,
  language,
  onAction,
  blocked = false,
}: {
  rows: readonly FiledRow[];
  language: string;
  /** Starts a read the backend offered on a row; without it no action shows. */
  onAction?: FiledRowActionHandler;
  /** True while an update goes on: no row action starts then. */
  blocked?: boolean;
}) {
  const t = useStrings();
  // One read of AEAT at a time: an action running anywhere holds the rest.
  const running = rows.some((row) =>
    row.actions.some((view) => view.state === "running"),
  );
  if (rows.length === 0)
    return (
      <p className="text-sm text-muted-foreground">
        {t("desktop.aeat_sync.results.filed.empty")}
      </p>
    );
  return (
    <div className="flex flex-col gap-3">
      {GROUPS.map((match) => {
        const group = rows.filter((row) => row.match === match);
        if (group.length === 0) return null;
        const heading = t(`desktop.aeat_sync.results.filed.group.${match}`, {
          count: group.length,
        });
        const list = (
          <ul>
            {group.map((row) => (
              <Row
                key={`${row.form}:${row.year}:${row.period ?? ""}`}
                row={row}
                language={language}
                blocked={blocked || running}
                onAction={onAction}
              />
            ))}
          </ul>
        );
        return match === "matched" ? (
          <details key={match} data-group={match} className="group">
            <summary className="cursor-pointer text-base font-medium text-foreground">
              {heading}
            </summary>
            {list}
          </details>
        ) : (
          <section key={match} data-group={match} aria-label={heading}>
            <h4 className="text-base font-medium text-foreground">{heading}</h4>
            {list}
          </section>
        );
      })}
    </div>
  );
}
