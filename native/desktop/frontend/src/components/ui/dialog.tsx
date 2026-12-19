import * as React from "react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { cn } from "@/components/ui/cn";
import { useEscapeLayer } from "@/components/ui/escapeLayers";
import { revealFocused } from "@/components/ui/reveal";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import {
  focusOnOpen,
  TaskWindow,
  taskWindowDocuments,
  taskWindowsOffered,
  useLayerContainer,
  widthToken,
} from "@/components/ui/task-window";

/** Whether the dialog opens as a free window: one beside the window it was
 * opened from, which keeps working, rather than a modal over it. */
const FreeWindow = React.createContext(false);

/**
 * `free` is for a window the person goes to or reads, such as Settings or
 * About, and not for one that asks something the window under it waits on.
 * Where the host offers task windows it opens beside its owner, which keeps
 * working; it never holds the window and nothing outside dismisses it. Where
 * it does not, it is the usual modal.
 */
function Dialog({
  free = false,
  modal,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Root> & { free?: boolean }) {
  const windowed = free && taskWindowsOffered();
  return (
    <FreeWindow.Provider value={windowed}>
      <DialogPrimitive.Root
        data-slot="dialog"
        modal={windowed ? false : modal}
        {...props}
      />
    </FreeWindow.Provider>
  );
}

function DialogTrigger(
  props: React.ComponentProps<typeof DialogPrimitive.Trigger>,
) {
  return <DialogPrimitive.Trigger data-slot="dialog-trigger" {...props} />;
}

function DialogClose(
  props: React.ComponentProps<typeof DialogPrimitive.Close>,
) {
  return <DialogPrimitive.Close data-slot="dialog-close" {...props} />;
}

function DialogOverlay({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Overlay>) {
  return (
    <DialogPrimitive.Overlay
      data-slot="dialog-overlay"
      className={cn(
        "fixed inset-0 z-(--layer-modal) bg-scrim",
        "data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:animate-in data-[state=open]:fade-in-0",
        className,
      )}
      {...props}
    />
  );
}

/** Whether a dialog or sheet that holds the window is open in `root`: one
 * marked `data-modal-layer`, as each is unless it opts out, here or in a
 * task window this document renders. One that is closing no longer holds it. */
function modalLayerOpen(root?: ParentNode): boolean {
  const held = '[data-modal-layer][data-state="open"]';
  if (root) return root.querySelector(held) !== null;
  return [document, ...taskWindowDocuments()].some(
    (open) => open.querySelector(held) !== null,
  );
}

/** Classes that make a surface fill the task window it opened as. */
const WINDOW_FILL =
  "static h-full w-full max-w-none sm:max-w-none max-h-none translate-x-0 translate-y-0 rounded-none shadow-none";

/**
 * The dialog surface, portalled to the document body over a scrim. Focus is
 * trapped inside while it is open and returns to the opener when it closes.
 * `closeLabel` names the corner close button wherever the surface needs one.
 * A blocking dialog with its own native Close uses that control.
 *
 * While open it holds the window (see `modalLayerOpen`). `modalLayer={false}`
 * is for a surface that must not: one that hands on the very choice it asks
 * for, such as a palette or a question about leaving, or an editor that
 * weighs its own unsaved work.
 *
 * Escape closes it while it is the topmost layer still open (see
 * `useEscapeLayer`), by way of `onOpenChange`: a dialog that may not close yet
 * says so there.
 *
 * Where the host offers it (see `task-window`), the dialog opens as a native
 * window owned by this one, named `windowName` (the host remembers where each
 * name was placed) and as wide as its width class. `presentation="layer"` keeps a
 * transient surface, a confirmation or a palette, inside the window.
 * A `free` dialog (see `Dialog`) opens a window that leaves the one under
 * it working; its surface neither holds the window nor is modal.
 */
function DialogContent({
  className,
  children,
  closeLabel,
  placement = "center",
  modalLayer = true,
  presentation = "window",
  windowName,
  onFocusCapture,
  ref,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content> & {
  closeLabel?: string;
  /** `top` suits a surface whose height changes as it is used. */
  placement?: "center" | "top";
  /** False for a surface that does not hold the window while open. */
  modalLayer?: boolean;
  /** `layer` keeps a transient surface inside the window it opened in. */
  presentation?: "window" | "layer";
  /** The task window's name, lowercase words joined by hyphens. */
  windowName?: string;
}) {
  const free = React.useContext(FreeWindow);
  const blocking = !free;
  const holds = modalLayer && blocking;
  const { ref: layer } = useEscapeLayer();
  const closer = React.useRef<HTMLButtonElement | null>(null);
  const [surface, setSurface] = React.useState<HTMLDivElement | null>(null);
  const holdSurface = React.useCallback(
    (node: HTMLDivElement | null) => {
      setSurface(node);
      if (typeof ref === "function") ref(node);
      else if (ref) ref.current = node;
    },
    [ref],
  );
  // A dialog's own footer often offers the same way out under the same name
  // ("Cancel"). The corner button then stays for the pointer but leaves the
  // accessibility tree and the tab order, so the name is offered once. It is
  // marked on the element, and again whenever the content changes, because
  // the footer is the caller's own and the surface mounts after this renders.
  React.useLayoutEffect(() => {
    if (!surface || !closeLabel) return;
    const mark = () => {
      const corner = surface.querySelector<HTMLElement>(
        '[data-slot="dialog-corner-close"]',
      );
      if (!corner) return;
      const twin = [...surface.querySelectorAll("button")].some(
        (button) =>
          button !== corner &&
          !button.hidden &&
          (button.getAttribute("aria-label") ?? button.textContent)?.trim() ===
            closeLabel,
      );
      if (twin) {
        corner.setAttribute("aria-hidden", "true");
        corner.tabIndex = -1;
      } else {
        corner.removeAttribute("aria-hidden");
        corner.removeAttribute("tabindex");
      }
    };
    mark();
    const watch = new MutationObserver(mark);
    watch.observe(surface, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
      attributeFilter: ["aria-label", "hidden"],
    });
    return () => watch.disconnect();
  }, [surface, closeLabel]);
  const container = useLayerContainer();
  const content = (
    windowed: boolean,
    hasNativeClose = false,
    returnFocus?: (event: Event) => void,
  ) => (
    <DialogPrimitive.Content
      ref={holdSurface}
      data-slot="dialog-content"
      data-modal-layer={holds ? "" : undefined}
      // Tall content scrolls inside: what takes focus is brought into view.
      onFocusCapture={(event) => {
        onFocusCapture?.(event);
        revealFocused(event);
      }}
      data-task-window={windowed ? "" : undefined}
      className={cn(
        "fixed left-1/2 z-(--layer-modal) grid w-dialog max-w-[calc(100%-var(--overlay-gutter))] grid-cols-1 -translate-x-1/2 gap-4 rounded-xl bg-card p-5 text-card-foreground shadow-overlay outline-none",
        // With a body (see `DialogBody`) the surface is a column whose
        // header and footer stay in view and only the body scrolls.
        "has-[[data-slot=dialog-body]]:flex has-[[data-slot=dialog-body]]:flex-col has-[[data-slot=dialog-body]]:overflow-hidden",
        // Where colours are forced the shadow is dropped: an edge stands in.
        "forced-colors:border forced-colors:border-[CanvasText]",
        placement === "center"
          ? "top-1/2 max-h-[calc(100%-var(--overlay-gutter))] -translate-y-1/2 overflow-y-auto"
          : "top-(--overlay-top) max-h-[calc(100dvh-2*var(--overlay-top))] overflow-y-auto",
        !windowed &&
          "data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:zoom-out-95 data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:zoom-in-95",
        className,
        windowed && WINDOW_FILL,
        windowed && "overflow-y-auto",
      )}
      {...props}
      // Work in the window beside a free one does not dismiss it: its own
      // close does, or Escape.
      onInteractOutside={(event) => {
        props.onInteractOutside?.(event);
        if (free) event.preventDefault();
      }}
      {...((windowed ||
        (container && container.ownerDocument !== document)) && {
        onOpenAutoFocus: focusOnOpen(props.onOpenAutoFocus),
      })}
      {...(returnFocus && {
        onCloseAutoFocus: (event: Event) => {
          props.onCloseAutoFocus?.(event);
          returnFocus(event);
        },
      })}
    >
      {children}
      <DialogPrimitive.Close ref={layer} hidden tabIndex={-1} />
      {closeLabel && !((modalLayer || !blocking) && hasNativeClose) && (
        <DialogPrimitive.Close asChild>
          <IconButton
            label={closeLabel}
            size="sm"
            data-slot="dialog-corner-close"
            className="absolute top-3 right-3"
          >
            <Icon name="close" />
          </IconButton>
        </DialogPrimitive.Close>
      )}
    </DialogPrimitive.Content>
  );
  if (presentation === "layer" || !taskWindowsOffered())
    return (
      // Overlay and surface stay separate children: the portal fades each
      // through its own presence, which a fragment would hide them from.
      <DialogPrimitive.Portal container={container}>
        <DialogOverlay />
        {content(false)}
      </DialogPrimitive.Portal>
    );
  const width = widthToken(className, "dialog");
  return (
    <DialogPrimitive.Portal container={container}>
      <TaskWindow
        name={windowName ?? width}
        width={width}
        blocking={blocking}
        onClose={() => closer.current?.click()}
        inline={(returnFocus) => (
          <>
            <DialogOverlay />
            {content(false, false, returnFocus)}
          </>
        )}
      >
        {(hasNativeClose, returnFocus) =>
          content(true, hasNativeClose, returnFocus)
        }
      </TaskWindow>
      {/* The window's own close goes through the surface's close, from
          this document: the window's may already be gone. */}
      <DialogPrimitive.Close ref={closer} hidden tabIndex={-1} />
    </DialogPrimitive.Portal>
  );
}

/**
 * The part of a dialog that scrolls, between a header and footer that stay in
 * view: a dialog that holds one never scrolls its actions away. Its content
 * starts at the top, so what grows below never moves what is above it.
 */
function DialogBody({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="dialog-body"
      className={cn(
        // The surface's padding is taken back so the scrollbar meets its edge
        // and focus rings are not clipped.
        "-mx-5 grid min-h-0 flex-1 content-start gap-4 overflow-y-auto px-5 py-1",
        className,
      )}
      {...props}
    />
  );
}

function DialogHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="dialog-header"
      className={cn("flex flex-col gap-1 pr-8", className)}
      {...props}
    />
  );
}

/**
 * The dialog's actions. `sticky` keeps them in view at the foot of a
 * dialog whose content scrolls inside it, over an edge the content passes
 * under; a dialog that fits shows them as it would without.
 */
function DialogFooter({
  className,
  sticky = false,
  ...props
}: React.ComponentProps<"div"> & { sticky?: boolean }) {
  return (
    <div
      data-slot="dialog-footer"
      data-sticky={sticky || undefined}
      className={cn(
        "flex flex-wrap items-center justify-end gap-2",
        // The surface's own padding is taken back so the bar meets its edges.
        sticky &&
          "sticky -bottom-5 -mx-5 -mb-5 rounded-b-xl border-t border-border bg-card px-5 pt-3 pb-5",
        className,
      )}
      {...props}
    />
  );
}

function DialogTitle({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Title>) {
  return (
    <DialogPrimitive.Title
      data-slot="dialog-title"
      className={cn("font-serif text-lg text-foreground", className)}
      {...props}
    />
  );
}

function DialogDescription({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Description>) {
  return (
    <DialogPrimitive.Description
      data-slot="dialog-description"
      className={cn("text-base text-muted-foreground", className)}
      {...props}
    />
  );
}

export {
  modalLayerOpen,
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogOverlay,
  DialogTitle,
  DialogTrigger,
};
