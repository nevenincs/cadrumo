import type { RefObject } from "react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuShortcut,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { IconButton } from "@/components/ui/icon-button";
import { Icon } from "@/components/ui/icon";
import {
  CLASSIFY_KINDS,
  type ClassifyAvailability,
  type ClassifyKind,
} from "../../../shell/ledgerCommands";
import { counted } from "../../../shell/compose";
import { useStrings } from "../../../shell/strings";
import { CLASSIFY_CHORDS } from "./useClassifyChords";

/** What a group header's buttons do: set by the section after each render,
 * read when one is pressed. */
export type GroupCommands = {
  classify: (kind: ClassifyKind, ids: readonly string[]) => void;
  category: (ids: string[]) => void;
  select: (ids: string[]) => void;
  /** Null where the page has no rule dialog. */
  makeRule: ((ids: string[]) => void) | null;
};

/** A group header's quick actions, which act on the group's movements
 * through the page's one classify command: one Classify menu, and a menu of
 * the rest. A press on them is theirs, never the header's. */
export function GroupActions({
  ids,
  transfers,
  commands,
}: {
  ids: string[];
  transfers: boolean;
  commands: RefObject<GroupCommands>;
}) {
  const t = useStrings();
  const own = {
    onClick: (event: { stopPropagation: () => void }) =>
      event.stopPropagation(),
    onDoubleClick: (event: { stopPropagation: () => void }) =>
      event.stopPropagation(),
    onPointerDown: (event: { stopPropagation: () => void }) =>
      event.stopPropagation(),
  };
  const transferNote = transfers
    ? t("desktop.ledger.classify.transfers_only")
    : undefined;
  const kinds: [ClassifyKind, string][] = [
    ["business", t("desktop.ledger.group.business")],
    ["personal", t("desktop.ledger.group.personal")],
    ["mixed", t("desktop.ledger.group.mixed")],
  ];
  return (
    <span className="ledger-group-actions flex items-center gap-1" {...own}>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="outline"
            size="xs"
            tabIndex={-1}
            className="ledger-group-classify"
          >
            {t("desktop.ledger.group.classify")}
            <Icon name="chevronDown" size="xs" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          {kinds.map(([kind, label]) => (
            <DropdownMenuItem
              key={kind}
              disabled={kind !== "personal" && transferNote !== undefined}
              onSelect={() => commands.current.classify(kind, ids)}
            >
              {label}
              {kind !== "personal" && transferNote && (
                <DropdownMenuShortcut>{transferNote}</DropdownMenuShortcut>
              )}
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <IconButton
            label={t("desktop.ledger.group.more")}
            size="xs"
            variant="outline"
            tabIndex={-1}
            className="ledger-group-more"
          >
            <Icon name="more" />
          </IconButton>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => commands.current.category(ids)}>
            {t("desktop.ledger.group.category")}…
          </DropdownMenuItem>
          {commands.current.makeRule && (
            <DropdownMenuItem onSelect={() => commands.current.makeRule?.(ids)}>
              {t("desktop.ledger.group.make_rule")}…
            </DropdownMenuItem>
          )}
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => commands.current.select(ids)}>
            {t("desktop.ledger.group.select", { count: ids.length })}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </span>
  );
}

/** The toolbar's menu over a selection of more than one movement: each
 * classify kind with its chord, and a rule made from the selection where the
 * page has a rule dialog. As a submenu it is one row of the toolbar's "more"
 * menu, with the same items. */
export function SelectionActions({
  availabilityOf,
  classify,
  count,
  hidden,
  onCategory,
  onClearCategory,
  onMakeRule,
  submenu = false,
}: {
  availabilityOf: (kind: ClassifyKind) => ClassifyAvailability;
  classify: (kind: ClassifyKind) => void;
  /** How many movements are selected. */
  count: number;
  /** Asks one spending category for the selection. */
  onCategory: () => void;
  /** Stages the removal of the spending category from the selection. */
  onClearCategory: () => void;
  /** Selected movements the grid does not draw, which a rule cannot take. */
  hidden: boolean;
  onMakeRule?: () => void;
  /** Drawn inside another menu instead of on its own button. */
  submenu?: boolean;
}) {
  const t = useStrings();
  const name = counted(
    t,
    count,
    {
      one: "desktop.ledger.selection.actions_count_one",
      many: "desktop.ledger.selection.actions_count",
    },
    { count },
  );
  const items = (
    <>
      {CLASSIFY_KINDS.map((kind) => (
        <DropdownMenuItem
          key={kind}
          icon="tick"
          disabled={availabilityOf(kind).kind !== "ready"}
          onSelect={() => classify(kind)}
        >
          {t(`desktop.ledger.classify.as_${kind}`)}
          <DropdownMenuShortcut chord={CLASSIFY_CHORDS[kind]} />
        </DropdownMenuItem>
      ))}
      <DropdownMenuSeparator />
      <DropdownMenuItem onSelect={onCategory}>
        {t("desktop.ledger.group.category")}…
      </DropdownMenuItem>
      <DropdownMenuItem onSelect={onClearCategory}>
        {t("desktop.ledger.selection.clear_category")}
      </DropdownMenuItem>
      {onMakeRule && (
        <>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            icon="filter"
            disabled={hidden}
            onSelect={() => onMakeRule()}
          >
            {t("desktop.ledger.inspector.selection.make_rule")}…
          </DropdownMenuItem>
        </>
      )}
    </>
  );
  if (submenu)
    return (
      <DropdownMenuSub>
        <DropdownMenuSubTrigger className="ledger-selection-actions">
          {name}
        </DropdownMenuSubTrigger>
        <DropdownMenuSubContent>{items}</DropdownMenuSubContent>
      </DropdownMenuSub>
    );
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="ledger-selection-actions"
        >
          {name}
          <Icon name="chevronDown" size="xs" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">{items}</DropdownMenuContent>
    </DropdownMenu>
  );
}
