import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { IconButton } from "@/components/ui/icon-button";
import { Icon } from "@/components/ui/icon";
import { Kbd } from "@/components/ui/kbd";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { chordAria, chordText } from "@/shared/chords";
import { REVIEW_CHORD, UNDO_CHORD } from "../ledgerChords";
import { described, facts } from "../../../shell/compose";
import { countWords, useStrings } from "../../../shell/strings";
import type { StageTally } from "./editingModel";

/** How long the tray says a change was undone. */
const UNDONE_NOTE_MS = 5000;

/** The tray's one height: a small control and the padding above and below
 * it. The page keeps this place at its foot whether or not anything is
 * staged. */
export const TRAY_HEIGHT =
  "h-[calc(var(--spacing-control-sm)+var(--spacing)*3)]";

/** Staged changes at which the tray suggests saving in parts. */
export const SAVE_IN_PARTS_AT = 50;

/** The staged changes in words: "15 edits on 9 movements · 1 new". */
export function tallyText(
  t: ReturnType<typeof useStrings>,
  tally: StageTally,
): string {
  return facts(t, [
    tally.movements
      ? t("desktop.ledger.tray.edits", {
          edits: tally.edits,
          movements: tally.movements,
        })
      : null,
    tally.drafts ? t("desktop.ledger.tray.new", { count: tally.drafts }) : null,
    tally.actions
      ? t("desktop.ledger.tray.actions", { count: tally.actions })
      : null,
  ]);
}

/**
 * The page-wide tray of what is staged, docked at the foot of every
 * section: "10 · Review" at rest, counted in the page's one unit. Opened,
 * it says what the count holds and offers undo and discard. An undo is said
 * in words, since the change it takes back may be in another section and
 * leave the count as it was. While a write's outcome is unknown, saving
 * waits for a re-read.
 */
export function ChangesTray({
  tally,
  paused,
  canUndo,
  onUndo,
  onDiscard,
  onReview,
}: {
  tally: StageTally;
  /** Why saving waits, while the page's writes are paused. */
  paused: string | null;
  canUndo: boolean;
  onUndo: () => void;
  onDiscard: () => void;
  onReview: () => void;
}) {
  const t = useStrings();
  const [open, setOpen] = useState(false);
  // Each undo from here, so a second one says so again.
  const [undone, setUndone] = useState(0);
  useEffect(() => {
    if (undone === 0) return;
    const timer = window.setTimeout(() => setUndone(0), UNDONE_NOTE_MS);
    return () => window.clearTimeout(timer);
  }, [undone]);
  const what = tallyText(t, tally);
  const name = t("desktop.ledger.tray.name", {
    count: tally.units,
    what,
  });
  return (
    <div
      role="region"
      aria-label={t("desktop.ledger.tray.region")}
      data-open={open || undefined}
      className={`ledger-tray flex ${TRAY_HEIGHT} shrink-0 items-center gap-2 bg-chrome px-3 py-1.5 shadow-docked`}
    >
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            variant="ghost"
            size="sm"
            className="ledger-tray-toggle relative ps-3 tabular-nums before:absolute before:inset-y-1 before:start-1 before:border-s-(length:--mark-edge) before:border-dashed before:border-foreground"
            aria-expanded={open}
            aria-label={name}
            onClick={() => setOpen(!open)}
          >
            <span aria-hidden="true">{tally.units}</span>
            {paused && (
              <Icon name="unknown" size="xs" className="text-warning" />
            )}
            <Icon name={open ? "chevronDown" : "chevronUp"} size="xs" />
          </Button>
        </TooltipTrigger>
        <TooltipContent>
          {facts(t, [what, t("desktop.ledger.tray.window_only")])}
        </TooltipContent>
      </Tooltip>
      {open ? (
        <span className="ledger-tray-detail flex min-w-0 flex-1 items-center gap-x-2 overflow-hidden text-sm whitespace-nowrap">
          <span className="min-w-0 truncate">{what}</span>
          {tally.units >= SAVE_IN_PARTS_AT && (
            <span className="min-w-0 truncate text-muted-foreground">
              {t("desktop.ledger.tray.in_parts")}
            </span>
          )}
          {paused && (
            <span className="min-w-0 truncate text-muted-foreground">
              {t("desktop.ledger.tray.paused")}
            </span>
          )}
          <span
            role="status"
            className="ledger-tray-undone min-w-0 truncate text-muted-foreground"
          >
            {undone > 0
              ? countWords(
                  t,
                  undone,
                  {
                    one: "desktop.ledger.tray.undone.one",
                    other: "desktop.ledger.tray.undone.other",
                  },
                  { count: undone },
                )
              : null}
          </span>
        </span>
      ) : (
        <span className="flex-1" />
      )}
      {open && (
        <>
          <IconButton
            label={t("desktop.ledger.tray.undo")}
            shortcut={chordText(UNDO_CHORD)}
            aria-keyshortcuts={chordAria(UNDO_CHORD)}
            size="sm"
            aria-disabled={canUndo ? undefined : true}
            onClick={() => {
              if (!canUndo) return;
              onUndo();
              setUndone((count) => count + 1);
            }}
          >
            <Icon name="reset" />
          </IconButton>
          <Button
            variant="ghost"
            size="sm"
            className="ledger-tray-discard"
            onClick={onDiscard}
          >
            {t("desktop.ledger.tray.discard")}
          </Button>
        </>
      )}
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            size="sm"
            className="ledger-tray-review"
            aria-keyshortcuts={chordAria(REVIEW_CHORD)}
            aria-disabled={paused || tally.units === 0 ? true : undefined}
            aria-label={
              paused
                ? described(t, t("desktop.ledger.tray.review"), paused)
                : t("desktop.ledger.tray.review_count", { count: tally.units })
            }
            onClick={() => {
              if (!paused && tally.units > 0) onReview();
            }}
          >
            {t("desktop.ledger.tray.review")}
          </Button>
        </TooltipTrigger>
        <TooltipContent>
          {paused ? (
            paused
          ) : (
            <>
              {t("desktop.ledger.tray.review_count", { count: tally.units })}
              <Kbd>{chordText(REVIEW_CHORD)}</Kbd>
            </>
          )}
        </TooltipContent>
      </Tooltip>
    </div>
  );
}
