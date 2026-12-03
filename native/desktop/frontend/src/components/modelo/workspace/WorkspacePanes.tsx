import {
  createContext,
  useContext,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import { fittedPaneSize, ResizablePane } from "@/components/ui/resizable-pane";
import type {
  PanePlacement,
  PanePreferenceControl,
} from "../../../shell/panePreference";
import { useStrings } from "../../../shell/strings";

/** The panes around a declaration's form whose presentation the viewer
 * keeps: the To do and Outline rail, and the chosen box's details. */
export type WorkspacePanes = {
  side: PanePreferenceControl;
  details: PanePreferenceControl;
};

/** The names the panes are kept under in the viewer's preferences. */
export const WORKSPACE_PANE_IDS = {
  side: "modelo.workspace.side",
  details: "modelo.workspace.details",
} as const;

// Width in rem at which the rail opens by default.
const RAIL_ROOM_REM = 56;
// Width in rem from which, until the person chooses, the details start shown
// beside the form. Narrower, they start closed and open beside the form when
// a box is chosen or they are asked for: by default they never take height
// from the boxes. The person's own choice always wins over it.
const DETAILS_BESIDE_REM = 72;
// Each pane's default, least and most in rem, and the most of the form's
// area it takes, so the form keeps the rest at any window size.
const RAIL = { size: 15, min: 10, max: 28, share: 0.4 };
const DETAILS_SIDE = { size: 22, min: 8, max: 40, share: 0.45 };
// Under the form the details open at two fifths of the area and give way to
// the form's least room on a short window.
const DETAILS_BOTTOM = { share: 0.4, min: 6, max: 48, maxShare: 0.6 };
// The least room under the form's least height that stacking needs, in rem:
// the details' least and two rem of travel for their line. A window that
// cannot give it draws the details beside the form instead.
const DETAILS_STACK_ROOM = DETAILS_BOTTOM.min + 2;
// The least width in rem the form keeps beside the details, so a box's
// label stays readable once its value goes under it. Where the window
// cannot hold it beside the details' least, the details give way to it.
const FORM_BESIDE_LEAST = 15;
// The two separators' hairlines, in CSS pixels.
const HANDLES = 2;

const remPx = () =>
  parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;

type PaneDoor = {
  open: boolean;
  toggle(): void;
  controls: string;
  /** Whether the window holds the door as drawn, so pressing it does nothing. */
  held?: boolean;
};
const PaneDoors = createContext<{
  side: PaneDoor;
  /** Null where the declaration has no details. */
  details: PaneDoor | null;
  /** Whether the details go beside the form, shown or hidden; null where
   * the declaration has no details. */
  placement: PaneDoor | null;
} | null>(null);

/**
 * The controls that show and hide the panes beside the form and set where
 * the details go, each with its own icon: the rail at the start, the details
 * at the end or under the form, and the line between the form and the
 * details. They stay together and are drawn whatever is shown, so none
 * comes and goes with another's state.
 */
function WorkspacePaneToggles() {
  const doors = useContext(PaneDoors);
  const t = useStrings();
  if (!doors) return null;
  const { side, details, placement } = doors;
  return (
    <div
      role="group"
      aria-label={t("desktop.modelo.panes.label")}
      data-pane-toggles=""
      className="flex flex-none items-center gap-1"
    >
      {/* The rail's control keeps the rail's own name; whether it is shown
          is its pressed state. */}
      <IconButton
        label={t("desktop.modelo.side.label")}
        size="sm"
        aria-pressed={side.open}
        aria-controls={side.open ? side.controls : undefined}
        data-pane-toggle="side"
        onClick={side.toggle}
      >
        <Icon name="panelLeft" />
      </IconButton>
      {details && placement && (
        <DetailsToggles details={details} placement={placement} />
      )}
    </div>
  );
}

/** The details' control, with the icon of where they go, and beside it the
 * control that sets where: beside the form when pressed, under it when not,
 * whether or not the details are shown, so a choice made while they are
 * hidden holds when they are shown. Its icon draws the line as it is. */
function DetailsToggles({
  details,
  placement,
}: {
  details: PaneDoor;
  placement: PaneDoor;
}) {
  const t = useStrings();
  const beside = placement.open;
  const controls = details.open ? details.controls : undefined;
  // Why the arrangement control does nothing while the window holds it.
  const reason = t("desktop.modelo.details.under_held");
  const name = t("desktop.modelo.details.beside");
  return (
    <>
      <IconButton
        label={t(
          details.open
            ? "desktop.modelo.details.hide"
            : "desktop.modelo.details.show",
        )}
        size="sm"
        aria-pressed={details.open}
        aria-controls={controls}
        data-pane-toggle="details"
        onClick={details.toggle}
      >
        <Icon name={beside ? "panelRight" : "panelBottom"} />
      </IconButton>
      <IconButton
        label={name}
        size="sm"
        aria-pressed={beside}
        aria-controls={controls}
        aria-disabled={placement.held || undefined}
        accessibleName={name}
        hint={placement.held ? reason : undefined}
        aria-description={placement.held ? reason : undefined}
        data-pane-toggle="placement"
        onClick={placement.toggle}
      >
        <Icon name={beside ? "splitBeside" : "splitUnder"} />
      </IconButton>
    </>
  );
}

/** The pane controls, drawn in `place` once the workspace has drawn it. */
function PaneControls({ place }: { place: HTMLElement | null }) {
  return place ? createPortal(<WorkspacePaneToggles />, place) : null;
}

function useBoxSize() {
  const box = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<{ width: number; height: number } | null>(
    null,
  );
  useLayoutEffect(() => {
    const element = box.current;
    if (!element) return;
    const measure = () =>
      setSize({ width: element.clientWidth, height: element.clientHeight });
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    measure();
    return () => observer.disconnect();
  }, []);
  return [box, size] as const;
}

/** What the form column holds against the details under it: its toolbar
 * and tabs as drawn and its scroller's (`data-modelo-form`) least height. */
function formLeast(element: HTMLElement): number {
  const scroller = element.querySelector<HTMLElement>("[data-modelo-form]");
  if (!scroller) return 0;
  const least = parseFloat(getComputedStyle(scroller).minHeight) || 0;
  return element.scrollHeight - scroller.offsetHeight + least;
}

/** The width the form column has with the details under it: its own track
 * and the details' track beside it, which is empty when they are under the
 * form. Null where the area's tracks cannot be read. */
function stackedWidth(column: HTMLElement): number | null {
  const area = column.parentElement;
  if (!area) return null;
  const tracks = getComputedStyle(area)
    .gridTemplateColumns.split(" ")
    .map(parseFloat);
  const [, form, beside] = tracks;
  if (
    tracks.length !== 3 ||
    form === undefined ||
    beside === undefined ||
    !Number.isFinite(form) ||
    !Number.isFinite(beside)
  )
    return null;
  return form + beside;
}

/** `formLeast` with the column laid out `width` wide. The form's toolbar
 * wraps onto more lines in the narrower column beside the details, so what
 * stacking leaves the form is measured at the width stacking draws it, and
 * the column is put back before anything is painted. */
function formLeastAt(column: HTMLElement, width: number | null): number {
  if (width === null || Math.abs(column.offsetWidth - width) < 1)
    return formLeast(column);
  const drawn = column.style.width;
  column.style.width = `${width}px`;
  try {
    return formLeast(column);
  } finally {
    column.style.width = drawn;
  }
}

/** What the form column holds as drawn, and as it would hold with the
 * details under it, which decides whether they can go there. */
type FormRoom = { drawn: number; stacked: number };

/** The form column's least room, as the window and the form change. */
function useFormLeast(column: RefObject<HTMLDivElement | null>): FormRoom {
  const [room, setRoom] = useState<FormRoom>({ drawn: 0, stacked: 0 });
  useLayoutEffect(() => {
    const form = column.current;
    if (!form) return;
    let watched: Element | null = null;
    const measure = () => {
      const scroller = form.querySelector("[data-modelo-form]");
      if (scroller !== watched) {
        if (watched) observer.unobserve(watched);
        if (scroller) observer.observe(scroller);
        watched = scroller;
      }
      const drawn = Math.ceil(formLeast(form));
      const stacked = Math.ceil(formLeastAt(form, stackedWidth(form)));
      setRoom((now) =>
        now.drawn === drawn && now.stacked === stacked
          ? now
          : { drawn, stacked },
      );
    };
    const observer = new ResizeObserver(measure);
    observer.observe(form);
    measure();
    return () => observer.disconnect();
  }, [column]);
  return room;
}

/** `roomy` as first measured, kept while the area stays drawn; null until
 * it is measured. */
function useRoomAtOpening(roomy: boolean | null): boolean | null {
  const [kept, setKept] = useState<boolean | null>(null);
  if (kept === null && roomy !== null) setKept(roomy);
  return kept ?? roomy;
}

/** Whether a box was chosen while the form was drawn: the box chosen when it
 * was first drawn asks for nothing. */
function useAskedFor(chosen: string | null): boolean {
  const [first] = useState(chosen);
  const [asked, setAsked] = useState(false);
  if (!asked && chosen !== null && chosen !== first) setAsked(true);
  return asked;
}

type Bounds = { min: number; max: number; maxShare: number; keep?: number };

/** Where the details go for whoever has not chosen: beside the form, so the
 * boxes keep the area's whole height. Under it only as the person chose. */
const AUTOMATIC_PLACEMENT: PanePlacement = "side";

/** What is kept when the person asks for `next`: choosing the arrangement
 * the area would pick anyway hands the choice back to the area. */
function chosenPlacement(
  next: PanePlacement,
  automatic: PanePlacement,
): PanePlacement | null {
  return next === automatic ? null : next;
}

/** The rail's bounds. Beside the details it leaves them their least and the
 * form its least, and takes half of what is left over, so both lines keep
 * room to move on a narrow area. */
function railBounds(rem: number, width: number, beside: boolean): Bounds {
  const bounds = {
    min: RAIL.min * rem,
    max: RAIL.max * rem,
    maxShare: RAIL.share,
  };
  if (!beside) return bounds;
  const others = (DETAILS_SIDE.min + FORM_BESIDE_LEAST) * rem + HANDLES;
  const spare = Math.max(0, width - bounds.min - others);
  return { ...bounds, keep: others + spare / 2 };
}

/** The details' bounds and default in `placement`. Beside the form they
 * leave the rail as drawn and the form its least width; under it, the form
 * keeps `keep`. Where an area cannot hold both, the form's least wins and
 * the details are drawn smaller than their own least, never over the form. */
function detailsBounds(
  placement: PanePlacement,
  rem: number,
  area: { height: number; rail: number; keep: number },
): Bounds & { size: number } {
  if (placement === "side")
    return {
      size: DETAILS_SIDE.size * rem,
      min: DETAILS_SIDE.min * rem,
      max: DETAILS_SIDE.max * rem,
      maxShare: DETAILS_SIDE.share,
      keep: area.rail + FORM_BESIDE_LEAST * rem + HANDLES,
    };
  return {
    size: area.height * DETAILS_BOTTOM.share,
    min: DETAILS_BOTTOM.min * rem,
    max: DETAILS_BOTTOM.max * rem,
    maxShare: DETAILS_BOTTOM.maxShare,
    keep: area.keep,
  };
}

/** The rail's width as drawn in an area `width` wide, or 0 while hidden. */
function railDrawn(
  side: PanePreferenceControl,
  bounds: Bounds,
  open: boolean,
  rem: number,
  width: number,
) {
  return open
    ? fittedPaneSize(side.preference.side ?? RAIL.size * rem, bounds, width)
    : 0;
}

/** Whether the details under the form get their least when the area is
 * first measured; null until it is. */
function roomyUnder(
  least: number,
  room: { height: number } | null,
  rem: number,
): boolean | null {
  if (least <= 0 || room === null) return null;
  return room.height - least >= DETAILS_BOTTOM.min * rem;
}

/** Whether the area can hold the form's least room and the details' least
 * under it with room for their line to move; true until it is measured. */
function stackFits(
  least: number,
  room: { height: number } | null,
  rem: number,
): boolean {
  if (least <= 0 || room === null) return true;
  return room.height - least >= DETAILS_STACK_ROOM * rem + HANDLES;
}

/** Whether the rail is shown and where the details go: as the person chose,
 * or beside the form, and held there where the area is too short to stack
 * them. */
function chosenOrAutomatic(
  panes: WorkspacePanes,
  width: number,
  rem: number,
  stackable: boolean,
) {
  const automatic = AUTOMATIC_PLACEMENT;
  const wanted = panes.details.preference.placement ?? automatic;
  const held = !stackable;
  return {
    sideOpen: panes.side.preference.open ?? width >= RAIL_ROOM_REM * rem,
    automatic,
    placement: held ? ("side" as const) : wanted,
    wanted,
    held,
  };
}

/** How the form's area is laid out: whether each pane is shown, where the
 * details go and what bounds each pane keeps. */
function useArrangement(
  panes: WorkspacePanes,
  room: { width: number; height: number } | null,
  formRoom: FormRoom,
  hasDetails: boolean,
  asked: boolean,
) {
  // Whether and how the details go under the form is judged on the column as
  // stacking draws it, whichever arrangement is drawn now: judged beside the
  // details, a toolbar wrapped by the narrower column would hold the details
  // beside a form that has room for them under it.
  const least = formRoom.stacked;
  const rem = remPx();
  const { width, height } = room ?? {
    width: window.innerWidth,
    height: window.innerHeight,
  };
  const { side, details } = panes;
  const { sideOpen, automatic, placement, wanted, held } = chosenOrAutomatic(
    panes,
    width,
    rem,
    stackFits(least, room, rem),
  );
  const beside = placement === "side";
  // Beside the form, until the person chose, the details start shown on a
  // wide area and otherwise wait closed until a box is chosen. Under the
  // form, as the person chose, the form's toolbar, tabs and its scroller's
  // least height come first: opened where the details would get less than
  // their least, they start hidden, and a window made shorter later keeps
  // them shown. Whether they start shown follows the arrangement asked for,
  // not the one a short area holds them in.
  const roomy = useRoomAtOpening(roomyUnder(least, room, rem));
  const detailsOpen =
    hasDetails &&
    (details.preference.open ??
      (wanted === "side"
        ? asked || width >= DETAILS_BESIDE_REM * rem
        : roomy === true));
  const rail = railBounds(rem, width, detailsOpen && beside);
  return {
    rem,
    sideOpen,
    detailsOpen,
    placement,
    held,
    automatic,
    rail,
    details: detailsBounds(placement, rem, {
      height,
      rail: railDrawn(side, rail, sideOpen, rem, width),
      keep: least,
    }),
    // Only the form's own least: the details are stacked only where the
    // area holds them, so the area is never drawn taller for them.
    areaLeast: Math.max(formRoom.drawn, 0),
  };
}

/**
 * The form view's area: the rail at its start, the form, the details beside
 * it or under it, and the staged-edit bar over the form's foot. Each pane is
 * shown or hidden from the form's toolbar and resized by its separator, in
 * either arrangement of the details.
 *
 * Where the details go is the person's: the toolbar's arrangement control
 * puts them beside the form (a vertical line) or under it (a horizontal
 * line). Whoever has not chosen gets the arrangement the area's width
 * suggests; choosing the one the area would pick anyway hands the choice
 * back to the area, so a second press returns to the automatic arrangement.
 * Each arrangement keeps its own size. All of this is the viewer's
 * presentation, kept by the caller, never a fact about the declaration.
 *
 * The form's least room wins over any arrangement: under the form, the form
 * keeps its toolbar, its tabs and its scroller's least height; beside it, the form keeps
 * its least width and the details give way to it. Where the area is too
 * short to hold the form's least height and the details' least under it,
 * with room for their line to move, the details are drawn beside the form
 * whatever was chosen, and the arrangement control is held pressed
 * (aria-disabled) until the area grows: a short window never puts a pane
 * outside it, and the person's choice comes back with the room. Beside is
 * the arrangement that always fits, since there the details give way to the
 * form's width. Nothing is clipped and nothing is pushed out of the window.
 */
export function FormPanes({
  panes,
  panelId,
  rail,
  form,
  details,
  staged,
  controls,
  chosen = null,
}: {
  panes: WorkspacePanes;
  /** The id of the tab panel this area is. */
  panelId: string;
  rail: ReactNode;
  form: ReactNode;
  /** Null where the declaration has no details to show. */
  details: ReactNode | null;
  staged: ReactNode;
  /** Where the pane controls are drawn: a place in the workspace's view
   * bar, so they stay put whatever the panes do to the form's width. */
  controls: HTMLElement | null;
  /** The box chosen on the form; choosing one shows its details where they
   * wait closed for the person to ask. */
  chosen?: string | null;
}) {
  const t = useStrings();
  const [panel, room] = useBoxSize();
  const column = useRef<HTMLDivElement>(null);
  const least = useFormLeast(column);
  const railId = useId();
  const detailsId = useId();
  const asked = useAskedFor(chosen);
  const layout = useArrangement(panes, room, least, details !== null, asked);
  const { side, details: detailsPane } = panes;
  const beside = layout.placement === "side";
  const doors = {
    side: {
      open: layout.sideOpen,
      toggle: () => side.setOpen(!layout.sideOpen),
      controls: railId,
    },
    details:
      details === null
        ? null
        : {
            open: layout.detailsOpen,
            toggle: () => detailsPane.setOpen(!layout.detailsOpen),
            controls: detailsId,
          },
    placement:
      details === null
        ? null
        : {
            open: beside,
            held: layout.held,
            toggle: () => {
              if (layout.held) return;
              // Where the details go never shows or hides them: until the
              // person chose, whether they are shown follows the arrangement,
              // so it is held as drawn.
              if (detailsPane.preference.open === null)
                detailsPane.setOpen(layout.detailsOpen);
              detailsPane.setPlacement(
                chosenPlacement(beside ? "bottom" : "side", layout.automatic),
              );
            },
            controls: detailsId,
          },
  };

  // One grid with the panes always in the same places in the document, so
  // the details move between beside and under the form without being drawn
  // anew, and keep what they read.
  return (
    <PaneDoors.Provider value={doors}>
      <PaneControls place={controls} />
      <div
        ref={panel}
        id={panelId}
        role="tabpanel"
        data-details={layout.detailsOpen ? layout.placement : "closed"}
        className="relative grid min-h-60 flex-1 grid-cols-[auto_minmax(0,1fr)_auto] grid-rows-[minmax(0,1fr)_auto_auto]"
        style={
          layout.areaLeast > 0 ? { minHeight: layout.areaLeast } : undefined
        }
      >
        {layout.sideOpen && (
          <ResizablePane
            edge="start"
            id={railId}
            aria-label={t("desktop.modelo.side.label")}
            handleLabel={t("desktop.modelo.side.resize")}
            size={side.preference.side}
            onSize={(size) => side.setSize("side", size)}
            defaultSize={RAIL.size * layout.rem}
            {...layout.rail}
            boxClassName="col-start-1 row-span-3 row-start-1"
            className="bg-chrome"
          >
            {rail}
          </ResizablePane>
        )}
        <div
          ref={column}
          className="col-start-2 row-start-1 flex min-h-0 min-w-0 flex-col"
        >
          {form}
        </div>
        {layout.detailsOpen && (
          <ResizablePane
            edge={beside ? "end" : "bottom"}
            id={detailsId}
            aria-label={t("desktop.modelo.details.label")}
            handleLabel={t("desktop.modelo.details.resize")}
            size={detailsPane.preference[layout.placement]}
            onSize={(size) => detailsPane.setSize(layout.placement, size)}
            defaultSize={layout.details.size}
            min={layout.details.min}
            max={layout.details.max}
            maxShare={layout.details.maxShare}
            keep={layout.details.keep}
            boxClassName={
              beside
                ? "col-start-3 row-span-3 row-start-1"
                : "col-start-2 row-start-2"
            }
            className="overflow-y-auto bg-card"
          >
            {details}
          </ResizablePane>
        )}
        {/* The staged-edit bar is drawn over the form's foot, in the
            form's own cell, so it takes no height from the boxes when it
            comes or goes; where the workspace scrolls as a whole it is held
            at the bottom of what is drawn, so applying or discarding never
            takes a scroll. */}
        <div className="sticky bottom-0 z-(--layer-pinned) col-start-2 row-start-1 min-w-0 self-end">
          {staged}
        </div>
      </div>
    </PaneDoors.Provider>
  );
}
