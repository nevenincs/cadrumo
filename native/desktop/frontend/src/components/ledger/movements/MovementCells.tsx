import { memo, useEffect, useRef, type MouseEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { cn } from "@/components/ui/cn";
import { DataGridText } from "@/components/ui/data-grid-text";
import { Icon, type IconName } from "@/components/ui/icon";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { useStrings } from "../../../shell/strings";
import type { RowJobState } from "../../../shell/backgroundTasks";
import { rowJobWords } from "../../shell/backgroundTaskWords";
import {
  directionLabel,
  lifecycleLabel,
  statusLabel,
  statusWord,
  withholdingTitle,
  type StatusWord,
} from "./movementWords";
import { formatAmount } from "../../../shared/numbers";
import type {
  LedgerMovementWithholdingProjection,
  LedgerTransactionReviewProjection,
} from "../../../shell/ledgerReadContract";

/** The glyph each review status draws. */
export const STATUS_ICONS: Record<StatusWord, IconName> = {
  pending: "pending",
  needs_fixing: "alert",
  done: "check",
  unmeasured: "unknown",
  skipped: "forward",
  excluded: "eyeOff",
};

/** The glyph a movement's state other than active draws where the row
 * has no room for its word. */
export const LIFECYCLE_ICONS: Readonly<Record<string, IconName>> = {
  ARCHIVED: "archive",
  STASHED: "pause",
  SPLIT: "split",
};

/** The stored review status: a glyph and the count of what readiness
 * found, with the word shown only where the rows have room for it. A
 * movement that is not active carries its state as a badge, or in compact
 * rows as its glyph, named. */
export const StatusCell = memo(function StatusCell({
  row,
  issues,
  wordy,
  duplicate = false,
  job = null,
  onOpen,
}: {
  row: LedgerTransactionReviewProjection;
  /** Null while readiness is not measured. */
  issues: number | null;
  wordy: boolean;
  /** An import flagged it as a likely duplicate of a stored movement. */
  duplicate?: boolean;
  /** Where a background classification job stands on it. */
  job?: RowJobState | null;
  /** Opens the movement's Classify section, where what is missing is listed
   * with its fixes, the IVA worked out from a category among them. */
  onOpen?: () => void;
}) {
  const t = useStrings();
  const word = statusWord(row.review_status, issues);
  const label = statusLabel(t, word, issues);
  const state = row.transaction.lifecycle_state;
  // Only a movement with something to fix is a door; the rest only say.
  const door = word === "needs_fixing" && onOpen !== undefined;
  const Mark = door ? "button" : "span";
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <Mark
        data-status={word}
        {...(door
          ? {
              type: "button" as const,
              // The cell is the grid's focus stop: the press is the
              // pointer's way in, Enter on the cell the keyboard's.
              tabIndex: -1,
              // A press that adds to or extends the selection stays the
              // grid's: only a plain press opens the movement.
              onClick: (event: MouseEvent) => {
                if (
                  !event.shiftKey &&
                  !event.ctrlKey &&
                  !event.metaKey &&
                  !event.altKey
                )
                  onOpen?.();
              },
            }
          : {})}
        className={cn(
          "inline-flex min-w-0 items-center gap-1",
          word === "needs_fixing" ? "text-foreground" : "text-muted-foreground",
          door && "ledger-status-door cursor-pointer hover:underline",
        )}
      >
        <Icon
          name={STATUS_ICONS[word]}
          size="xs"
          className={cn(
            word === "needs_fixing" && "text-warning",
            word === "done" && "text-success",
          )}
        />
        {word === "needs_fixing" && (
          <span aria-hidden="true" className="tabular-nums">
            {issues}
          </span>
        )}
        {wordy ? (
          <span className="min-w-0 truncate">
            {word === "needs_fixing"
              ? t("desktop.ledger.status.needs_fixing")
              : label}
          </span>
        ) : (
          <span className="sr-only">{label}</span>
        )}
      </Mark>
      {duplicate && <DuplicateMark />}
      {job && <JobMark state={job} />}
      {state !== "ACTIVE" &&
        (!wordy && LIFECYCLE_ICONS[state] ? (
          <LifecycleMark state={state} />
        ) : (
          <Badge>{lifecycleLabel(t, state)}</Badge>
        ))}
    </span>
  );
});

/** A state other than active as its glyph, named. */
function LifecycleMark({ state }: { state: string }) {
  const t = useStrings();
  const name = lifecycleLabel(t, state);
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          data-lifecycle={state}
          className="inline-flex items-center text-muted-foreground"
        >
          <Icon name={LIFECYCLE_ICONS[state]!} size="xs" />
          <span className="sr-only">{name}</span>
        </span>
      </TooltipTrigger>
      <TooltipContent>{name}</TooltipContent>
    </Tooltip>
  );
}

/** Where a background classification job stands on the movement: being
 * classified, a proposal ready to review, or failed with its cause. */
function JobMark({ state }: { state: RowJobState }) {
  const t = useStrings();
  const name = rowJobWords(t, state);
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          data-job-state={state.kind}
          data-job-cause={state.kind === "failed" ? state.cause : undefined}
          className={cn(
            "inline-flex items-center",
            state.kind === "failed" ? "text-warning" : "text-muted-foreground",
            state.kind === "proposed" && "text-foreground",
          )}
        >
          <Icon
            name={
              state.kind === "classifying"
                ? "loader"
                : state.kind === "proposed"
                  ? "agent"
                  : "alert"
            }
            size="xs"
            className={cn(state.kind === "classifying" && "animate-spin")}
          />
          <span className="sr-only">{name}</span>
        </span>
      </TooltipTrigger>
      <TooltipContent>{name}</TooltipContent>
    </Tooltip>
  );
}

/** An import flagged the movement as a likely duplicate: a glyph, named. */
function DuplicateMark() {
  const t = useStrings();
  const name = t("desktop.ledger.import_issue.duplicate");
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          data-duplicate=""
          className="inline-flex items-center text-warning"
        >
          <Icon name="copy" size="xs" />
          <span className="sr-only">{name}</span>
        </span>
      </TooltipTrigger>
      <TooltipContent>{name}</TooltipContent>
    </Tooltip>
  );
}

/** The direction, as an arrow and a word: never a sign on the amount. A
 * transfer, whose word does not fit the column, is its glyph alone, with
 * the word in its tooltip and its name. */
export const DirectionCell = memo(function DirectionCell({
  direction,
}: {
  direction: string;
}) {
  const t = useStrings();
  const word = directionLabel(t, direction);
  if (direction === "INTERNAL_TRANSFER")
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <span className="inline-flex items-center">
            <Icon name="swap" size="xs" className="text-muted-foreground" />
            <span className="sr-only">{word}</span>
          </span>
        </TooltipTrigger>
        <TooltipContent>{word}</TooltipContent>
      </Tooltip>
    );
  const icon: IconName =
    direction === "INCOMING" ? "directionIn" : "directionOut";
  return (
    <span className="inline-flex min-w-0 items-center gap-1">
      <Icon name={icon} size="xs" className="text-muted-foreground" />
      <span className="truncate">{word}</span>
    </span>
  );
});

/** A magnitude in the chrome language's grouping, with its currency where
 * it is not the euro. Where the column holds another currency, every cell
 * keeps the same trailing slot for the code, empty for the euro, so the
 * decimals line up down the column. */
export const AmountCell = memo(function AmountCell({
  amount,
  currency,
  locale,
  currencySlot = false,
}: {
  amount: string;
  currency: string;
  locale: string;
  currencySlot?: boolean;
}) {
  const code = currency !== "EUR" ? currency : null;
  return (
    <span className="inline-flex items-baseline gap-1 tabular-nums">
      {formatAmount(locale, amount)}
      {currencySlot ? (
        <span className="w-7 shrink-0 text-start text-xs text-muted-foreground">
          {code}
        </span>
      ) : (
        code && <span className="text-xs text-muted-foreground">{code}</span>
      )}
    </span>
  );
});

/** The euro value of a foreign movement. Without a rate it is a refusal
 * that says so, never a zero. */
export const EuroCell = memo(function EuroCell({
  row,
  locale,
}: {
  row: LedgerTransactionReviewProjection;
  locale: string;
}) {
  const t = useStrings();
  const { currency, value_in_eur: euros } = row.transaction;
  if (currency === "EUR") return null;
  if (euros !== null)
    return <span className="tabular-nums">{formatAmount(locale, euros)}</span>;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          data-no-rate=""
          className="inline-flex items-center gap-1 text-foreground"
        >
          <Icon name="noRate" size="xs" className="text-warning" />
          {t("desktop.ledger.no_rate")}
        </span>
      </TooltipTrigger>
      <TooltipContent>{t("desktop.ledger.no_rate_detail")}</TooltipContent>
    </Tooltip>
  );
});

/** Text that may not fit: the full text shows when it is cut short. Empty
 * text draws nothing. */
export const TextCell = memo(function TextCell({
  text,
  quiet = false,
}: {
  text: string | null;
  quiet?: boolean;
}) {
  if (!text) return null;
  return (
    <DataGridText className={quiet ? "text-muted-foreground" : undefined}>
      {text}
    </DataGridText>
  );
});

/**
 * The retención the invoices a movement pays leave on it, as served: the
 * euro amount recognised on this payment, or, where the invoice is held back
 * from the declarations, that it is, with the reason as the tooltip. A
 * movement paying no such invoice draws nothing: its retención is absent.
 */
export const RetencionCell = memo(function RetencionCell({
  entries,
  locale,
}: {
  entries: readonly LedgerMovementWithholdingProjection[];
  locale: string;
}) {
  const t = useStrings();
  if (entries.length === 0) return null;
  const held = entries.every((entry) => entry.held_back !== null);
  return (
    <span
      data-retencion={held ? "held-back" : "practised"}
      title={entries.map((entry) => withholdingTitle(t, entry)).join(" ")}
      className={cn(
        "min-w-0 truncate tabular-nums",
        held && "text-muted-foreground",
      )}
    >
      {entries
        .map((entry) =>
          entry.retencion !== null
            ? formatAmount(locale, entry.retencion)
            : t("desktop.ledger.retencion.held_back"),
        )
        .join(" · ")}
    </span>
  );
});

/**
 * A movement's invoice, as one glyph beside its amount: linked, or still
 * waiting for one. Its words are the tooltip and what a screen reader hears.
 * A press opens the movement's Invoice section, where the link is made or
 * shown. A movement that needs no invoice draws nothing.
 */
export const MatchCell = memo(function MatchCell({
  linked,
  waiting,
  onOpen,
}: {
  linked: boolean;
  waiting: boolean;
  /** Opens the movement's Invoice section. */
  onOpen?: () => void;
}) {
  const t = useStrings();
  if (!linked && !waiting) return null;
  const words = linked
    ? t("desktop.ledger.invoice.linked")
    : t("desktop.ledger.filters.to_match");
  const glyph = (
    <>
      <Icon name={linked ? "link" : "unlinked"} size="xs" />
      <span className="sr-only">{words}</span>
    </>
  );
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        {onOpen ? (
          // The cell is the grid's focus stop: the press is the pointer's
          // way in, Enter on the cell the keyboard's.
          <button
            type="button"
            tabIndex={-1}
            className="ledger-match inline-flex size-full min-h-6 min-w-6 cursor-pointer items-center justify-center text-muted-foreground hover:text-foreground"
            onClick={onOpen}
          >
            {glyph}
          </button>
        ) : (
          <span className="ledger-match inline-flex items-center justify-center text-muted-foreground">
            {glyph}
          </span>
        )}
      </TooltipTrigger>
      <TooltipContent>{words}</TooltipContent>
    </Tooltip>
  );
});

/** A count beside its icon, with what it counts in its name. */
export const CountCell = memo(function CountCell({
  icon,
  count,
  label,
}: {
  icon: IconName;
  count: number;
  label: string;
}) {
  if (count === 0) return null;
  return (
    <span className="inline-flex items-center gap-1 tabular-nums">
      <Icon name={icon} size="xs" className="text-muted-foreground" />
      <span aria-hidden="true">{count}</span>
      <span className="sr-only">{label}</span>
    </span>
  );
});

/**
 * The header's selection box. A click makes the shown movements the
 * selection; with Ctrl or Command it adds them to it. When every shown
 * movement is selected a plain click takes them out.
 */
export function SelectShownBox({
  label,
  extent,
  onSelect,
}: {
  label: string;
  /** How many of the shown movements are selected. */
  extent: "none" | "some" | "all";
  onSelect: (how: "replace" | "add" | "remove") => void;
}) {
  const box = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (box.current) box.current.indeterminate = extent === "some";
  }, [extent]);
  return (
    <Checkbox
      ref={box}
      tabIndex={-1}
      aria-label={label}
      checked={extent === "all"}
      onPointerDown={(event) => event.stopPropagation()}
      onClick={(event) => {
        event.stopPropagation();
        event.preventDefault();
        const adding = event.ctrlKey || event.metaKey;
        onSelect(adding ? "add" : extent === "all" ? "remove" : "replace");
      }}
      onChange={() => undefined}
    />
  );
}
