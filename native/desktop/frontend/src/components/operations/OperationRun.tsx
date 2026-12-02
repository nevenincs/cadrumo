import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { formatTime } from "../../shared/dateFormats";
import { NAVIGATION } from "../../shell/navigation/projection";
import { elementOf } from "../../shell/navigation/register";
import type {
  OperationEffect,
  OperationHistoryRowV1,
  OperationLifecycle,
  OperationTerminalCondition,
} from "../../shell/operationsContract";
import { useStrings, type Translate } from "../../shell/strings";

type Tone = "neutral" | "success" | "warning" | "danger";

/** SETTLING and UNKNOWN are said as themselves and flagged apart from the
 * runs that finished cleanly: neither is drawn as a success or a failure. */
const LIFECYCLE_TONE: Record<OperationLifecycle, Tone> = {
  created: "neutral",
  queued: "neutral",
  running: "neutral",
  waiting_for_interaction: "neutral",
  waiting_for_external: "neutral",
  cancellation_requested: "warning",
  settling: "warning",
  terminal: "neutral",
};

const EFFECT_TONE: Record<OperationEffect, Tone> = {
  none: "neutral",
  updated: "neutral",
  partial: "warning",
  unknown: "warning",
};

const OUTCOME_TONE: Record<OperationTerminalCondition, Tone> = {
  succeeded: "success",
  refused: "neutral",
  failed: "danger",
  cancelled: "neutral",
  timed_out: "warning",
  interrupted: "warning",
};

/** The words for a page a run shows on: the register's own label, or, for a
 * page the register no longer declares, that it is gone, never its id. */
export function pageLabel(t: Translate, page: string): string {
  const element = elementOf(NAVIGATION, page);
  return element ? t(element.label) : t("desktop.operations.page_retired");
}

/** The way to hand a run's reference on to whoever helps the person: put on
 * the clipboard, never drawn on the page. */
function CopyReference({
  reference,
  onCopy,
}: {
  reference: string;
  onCopy: (text: string) => Promise<void>;
}) {
  const t = useStrings();
  const [copy, setCopy] = useState<"idle" | "copied" | "failed">("idle");
  return (
    <span className="flex flex-wrap items-center gap-2">
      <Button
        variant="ghost"
        size="xs"
        data-operation-copy=""
        onClick={() =>
          onCopy(reference).then(
            () => setCopy("copied"),
            () => setCopy("failed"),
          )
        }
      >
        {copy === "copied"
          ? t("desktop.operations.reference_copied")
          : t("desktop.operations.copy_reference")}
      </Button>
      {copy === "failed" && (
        <span role="alert" data-operation-copy-failed="">
          {t("desktop.operations.copy_failed")}
        </span>
      )}
    </span>
  );
}

/** The page a run's records show on: the register's own label, as a link that
 * opens the page the way any link to it does. A page the window does not draw
 * is named by its label alone, with no way to open it, and a page the register
 * no longer declares is said to be gone rather than shown by its id. */
function PageLink({
  page,
  onOpen,
}: {
  page: string;
  onOpen: (destination: string) => void;
}) {
  const t = useStrings();
  const element = elementOf(NAVIGATION, page);
  if (!element)
    return (
      <span data-operation-page-retired="">
        {t("desktop.operations.page_retired")}
      </span>
    );
  const label = t(element.label);
  if (!element.surfaces.includes("gui"))
    return <span data-operation-page-label={page}>{label}</span>;
  return (
    <Button
      variant="link"
      size="xs"
      data-operation-page={page}
      onClick={() => onOpen(page)}
    >
      {label}
    </Button>
  );
}

/** One run as the journal recorded it, named by the words the product
 * served. Its identity is never drawn: it can only be copied, for support. */
export function OperationRun({
  run,
  locale,
  onOpen,
  onCopy,
}: {
  run: OperationHistoryRowV1;
  locale: string;
  onOpen: (destination: string) => void;
  /** Puts text on the clipboard; without it there is no way to copy. */
  onCopy?: (text: string) => Promise<void>;
}) {
  const t = useStrings();
  const { receipt } = run;
  return (
    <li
      data-operation-run={run.operation_id}
      data-lifecycle={run.lifecycle}
      data-effect={run.effect}
      className="flex flex-col gap-1.5 rounded-lg border bg-card p-3 text-sm"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span
          data-operation-name=""
          data-unnamed={run.name === null ? "" : undefined}
          className="font-medium text-foreground [overflow-wrap:anywhere]"
        >
          {run.name ?? t("desktop.operations.unnamed")}
        </span>
        <Badge
          variant={LIFECYCLE_TONE[run.lifecycle]}
          data-operation-lifecycle=""
        >
          {t(`desktop.operations.lifecycle.${run.lifecycle}`)}
        </Badge>
        {run.cancellation_requested && (
          <Badge variant="warning" data-operation-cancellation="">
            {t("desktop.operations.cancellation_requested")}
          </Badge>
        )}
        <Badge variant={EFFECT_TONE[run.effect]} data-operation-effect="">
          {t("desktop.operations.field_effect")}:{" "}
          {t(`desktop.operations.effect.${run.effect}`)}
        </Badge>
      </div>
      {run.description !== null && (
        <p data-operation-description="" className="text-muted-foreground">
          {run.description}
        </p>
      )}
      <p className="flex flex-wrap items-center gap-x-3 text-muted-foreground">
        <span>
          {t("desktop.operations.started", {
            time: formatTime(locale, run.started_at),
          })}
        </span>
        <span>
          {t("desktop.operations.updated", {
            time: formatTime(locale, run.updated_at),
          })}
        </span>
        {onCopy && (
          <CopyReference reference={run.operation_id} onCopy={onCopy} />
        )}
      </p>
      {run.register_page !== null && (
        <p className="flex flex-wrap items-center gap-1 text-muted-foreground">
          {t("desktop.operations.shown_on")}
          <PageLink page={run.register_page} onOpen={onOpen} />
        </p>
      )}
      {receipt !== null && (
        <div
          data-operation-receipt={receipt.condition}
          className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t pt-1.5 text-muted-foreground"
        >
          <Badge variant={OUTCOME_TONE[receipt.condition]}>
            {t("desktop.operations.field_outcome")}:{" "}
            {t(`desktop.operations.outcome.${receipt.condition}`)}
          </Badge>
          <span>
            {t("desktop.operations.settled", {
              time: formatTime(locale, receipt.settled_at),
            })}
          </span>
          <span>
            {receipt.result_stored
              ? t("desktop.operations.result_stored")
              : t("desktop.operations.result_not_stored")}
          </span>
          {receipt.refusal_ref !== null && (
            <span data-operation-refusal="">
              {t("desktop.operations.refusal_ref", {
                ref: receipt.refusal_ref,
              })}
            </span>
          )}
          {receipt.failure_error_code !== null && (
            <span data-operation-error="">
              {t("desktop.operations.error_code", {
                code: receipt.failure_error_code,
              })}
            </span>
          )}
        </div>
      )}
    </li>
  );
}
