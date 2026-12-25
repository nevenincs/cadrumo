import * as React from "react";
import { createPortal } from "react-dom";
import { escapeWithin } from "@/components/ui/escapeLayers";

// A dialog or sheet the person works in opens as a native window of its own,
// owned by the window it was opened over, when the host offers that. The new
// window runs no script: this document renders the dialog into it, so every
// handler, state and host call stays here, and the window adds no authority.

type TaskWindowOffer = false | "native" | "browser";
let offered: TaskWindowOffer = false;

/** The host offers decorated native windows. The scenario harness can also
 * open browser popups without relying on a native title-bar close. */
function offerTaskWindows(offer: TaskWindowOffer) {
  offered = offer;
}

function taskWindowsOffered(): boolean {
  return offered !== false && typeof window.open === "function";
}

/** The documents of the task windows open now, newest last. */
const documents: Document[] = [];

function taskWindowDocuments(): readonly Document[] {
  return documents;
}

/** Meets a task window's document as it opens, and returns how to leave it. */
type DocumentVisit = (opened: Document) => () => void;
const visits = new Map<DocumentVisit, Map<Document, () => void>>();

/** Has `visit` meet every task window's document, those open now and each
 * one opened later, until the returned function is called. A window's
 * document leaves as the window closes or replaces it. */
function visitTaskWindows(visit: DocumentVisit): () => void {
  const leaves = new Map<Document, () => void>();
  visits.set(visit, leaves);
  documents.forEach((open) => leaves.set(open, visit(open)));
  return () => {
    visits.delete(visit);
    leaves.forEach((leave) => leave());
  };
}

/** The element a layer opened inside a task window portals into: that
 * window's body. Undefined in the main window, where layers use its body. */
const LayerContainer = React.createContext<HTMLElement | undefined>(undefined);

function useLayerContainer(): HTMLElement | undefined {
  return React.useContext(LayerContainer);
}

/** The width token a surface's classes name, as the window's first width. */
const WIDTHS = ["dialog-xl", "dialog-lg", "dialog-md", "palette", "sheet"];

function widthToken(className: string | undefined, fallback: string): string {
  const named = className
    ?.split(/\s+/)
    .map((token) => /^w-([a-z-]+)$/.exec(token)?.[1])
    .find((token) => token !== undefined && WIDTHS.includes(token));
  return named ?? fallback;
}

function rem(value: string): number | null {
  const size = Number.parseFloat(value);
  if (!Number.isFinite(size)) return null;
  const root = Number.parseFloat(
    getComputedStyle(document.documentElement).fontSize,
  );
  return value.trim().endsWith("rem") ? size * (root || 16) : size;
}

function firstSize(token: string): { width: number; height: number } {
  const style = getComputedStyle(document.documentElement);
  const width = rem(style.getPropertyValue(`--spacing-${token}`)) ?? 512;
  const room = window.screen?.availHeight || window.outerHeight || 800;
  return {
    width: Math.round(width),
    height: Math.round(Math.min(room * 0.8, Math.max(320, room * 0.6))),
  };
}

/** Copies this document's stylesheets and root attributes into `target`,
 * and keeps them in step while the window is open. */
function mirror(target: Document): () => void {
  const copies = new Map<Node, Node>();
  const stylesheet = (node: Node): node is HTMLElement =>
    node instanceof HTMLStyleElement ||
    (node instanceof HTMLLinkElement && node.rel === "stylesheet");
  const add = (node: Node) => {
    if (!stylesheet(node) || copies.has(node)) return;
    const copy = target.importNode(node, true);
    copies.set(node, copy);
    target.head.append(copy);
  };
  const root = () => {
    const from = document.documentElement;
    const to = target.documentElement;
    for (const { name } of [...to.attributes])
      if (!from.hasAttribute(name)) to.removeAttribute(name);
    for (const { name, value } of [...from.attributes])
      to.setAttribute(name, value);
  };
  document.head.querySelectorAll("style, link").forEach(add);
  root();
  const heads = new MutationObserver((changes) => {
    for (const change of changes) {
      change.addedNodes.forEach(add);
      change.removedNodes.forEach((node) => {
        (copies.get(node) as ChildNode | undefined)?.remove();
        copies.delete(node);
      });
    }
  });
  heads.observe(document.head, { childList: true });
  const roots = new MutationObserver(root);
  roots.observe(document.documentElement, { attributes: true });
  return () => {
    heads.disconnect();
    roots.disconnect();
    copies.forEach((copy) => (copy as ChildNode).remove());
  };
}

/** The native title follows the surface's own title. */
function followTitle(target: Document): () => void {
  const title = () => {
    const shown = target.body
      .querySelector('[data-slot$="-title"]')
      ?.textContent?.trim();
    const name = shown || document.title;
    if (target.title !== name) target.title = name;
  };
  title();
  const watch = new MutationObserver(title);
  watch.observe(target.body, {
    subtree: true,
    childList: true,
    characterData: true,
  });
  return () => watch.disconnect();
}

/** The immediate owner of a blocking task window takes no input while it is
 * open. */
const heldOwners = new Map<HTMLElement, { count: number; wasInert: boolean }>();
function holdOwner(owner: HTMLElement): () => void {
  const held = heldOwners.get(owner) ?? { count: 0, wasInert: owner.inert };
  heldOwners.set(owner, held);
  held.count += 1;
  owner.inert = true;
  return () => {
    held.count -= 1;
    if (held.count > 0) return;
    heldOwners.delete(owner);
    owner.inert = held.wasInert;
  };
}

/** Adds a task window's document, newest last, and takes it away again. */
function addDocument(added: Document): () => void {
  if (documents.length === 0) followFocus(true);
  documents.push(added);
  visits.forEach((leaves, visit) => leaves.set(added, visit(added)));
  return () => {
    const at = documents.indexOf(added);
    if (at >= 0) documents.splice(at, 1);
    if (documents.length === 0) followFocus(false);
    visits.forEach((leaves) => {
      const leave = leaves.get(added);
      leaves.delete(added);
      leave?.();
    });
  };
}

/**
 * While a task window is open this document reports, as its focused
 * element, the one focused in the newest task window that has the focus.
 * The foundation's focus and roving-focus code compares against this
 * document's focus wherever it runs; without this an arrow key in a radio
 * group or menu inside a task window would pass over every item to the last.
 * While no task window has the focus, as when the person works in this
 * window beside a free one, its own focus stands.
 */
function followFocus(follow: boolean) {
  if (!follow) {
    Reflect.deleteProperty(document, "activeElement");
    return;
  }
  const own = Object.getOwnPropertyDescriptor(
    Document.prototype,
    "activeElement",
  );
  Object.defineProperty(document, "activeElement", {
    configurable: true,
    get() {
      const mine = own?.get?.call(document) as Element | null;
      for (const open of [...documents].reverse()) {
        const theirs = open.hasFocus() ? open.activeElement : null;
        if (theirs && theirs !== open.body) return theirs;
      }
      return mine;
    },
  });
}

/** Grows or shrinks a new window to the height its content asks for, within
 * the screen, once: after that the person's size stands. */
function fitHeight(target: Window, content: HTMLElement | null) {
  if (!content) return;
  // The surface fills its window; its own height is what it holds.
  const filled = content.style.height;
  content.style.height = "auto";
  const wanted = content.offsetHeight;
  content.style.height = filled;
  const chrome = target.outerHeight - target.innerHeight;
  const room = (target.screen?.availHeight || wanted + chrome) * 0.9;
  const height = Math.round(Math.min(room, wanted + chrome));
  if (height > 0 && Math.abs(height - target.outerHeight) > 8)
    target.resizeTo(target.outerWidth, height);
}

/** Whether `node` takes focus by Tab: what the foundation's focus trap
 * would move to first. */
function tabbable(node: HTMLElement): boolean {
  const field = node as HTMLInputElement;
  return (
    node.tabIndex >= 0 &&
    !field.disabled &&
    field.type !== "hidden" &&
    node.tagName !== "A" &&
    node.closest("[hidden]") === null
  );
}

/**
 * The opening focus of a surface in a task window. The foundation's trap
 * checks focus against this document, where it never moves, so it would pass
 * over every control to the surface itself; this checks the window's own.
 * A caller's handler runs first and may take the focus itself.
 */
function focusOnOpen(own?: (event: Event) => void): (event: Event) => void {
  return (event) => {
    own?.(event);
    if (event.defaultPrevented) return;
    event.preventDefault();
    const surface = event.currentTarget as HTMLElement;
    const owner = surface.ownerDocument;
    const before = owner.activeElement;
    for (const node of surface.querySelectorAll<HTMLElement>("*")) {
      if (!tabbable(node)) continue;
      node.focus({ preventScroll: true });
      // A group that hands its focus on to an item has taken it too.
      if (owner.activeElement !== before) return;
    }
    surface.focus({ preventScroll: true });
  };
}

type Opened = { view: Window; body: HTMLElement; hasNativeClose: boolean };
type ReturnFocus = (event: Event) => void;
const OPEN_TIMEOUT_MS = 2_000;

/** Windows a surface let go of in this task, closed at the next one unless
 * the surface takes them back: one that mounts again at once, as a
 * development render does, keeps its window instead of opening a second. */
const parked = new Set<{
  name: string;
  owner: HTMLElement;
  view: Window;
  timer: number;
}>();

/** The request for a task window: its name, the task window it opens over
 * when it is not the main one, and `free` when its owner keeps working. */
function requestUrl(name: string, owner: HTMLElement, blocking: boolean) {
  const over = owner === document.body ? undefined : owner.dataset.taskWindow;
  return [
    `about:blank#${name}`,
    ...(over ? [`owner=${over}`] : []),
    ...(blocking ? [] : ["free"]),
  ].join(";");
}

/**
 * Renders `children` into a native window named `name` while mounted, and
 * `inline` instead where the host refuses the window. The person closing the
 * window calls `onClose`; a surface that stays open gets its window back.
 * A blocking window (the default) holds its owner while it is open; one that
 * is not leaves the owner working beside it.
 */
function TaskWindow({
  name,
  width,
  blocking = true,
  onClose,
  inline,
  children,
}: {
  name: string;
  width: string;
  blocking?: boolean;
  onClose: () => void;
  inline: (returnFocus: ReturnFocus) => React.ReactNode;
  children: (
    hasNativeClose: boolean,
    returnFocus: ReturnFocus,
  ) => React.ReactNode;
}) {
  const owner = useLayerContainer() ?? document.body;
  const [presentation, setPresentation] = React.useState<
    Opened | "inline" | null
  >(null);
  const opened = presentation === "inline" ? null : presentation;
  const [attempt, setAttempt] = React.useState(0);
  const close = React.useRef(onClose);
  const opener = React.useRef<HTMLElement | null>(null);
  const presenting = React.useRef(false);
  const returnFocus: ReturnFocus = (event) => {
    // A replacement document and a guarded close keep the surface mounted.
    const node = opener.current;
    if (presenting.current || event.defaultPrevented || !node?.isConnected)
      return;
    node.focus({ preventScroll: true });
    if (node.ownerDocument.activeElement === node) event.preventDefault();
  };
  React.useLayoutEffect(() => {
    close.current = onClose;
  });
  React.useLayoutEffect(() => {
    presenting.current = true;
    const focused = owner.ownerDocument.activeElement;
    if (
      focused &&
      focused !== owner &&
      owner.contains(focused) &&
      "focus" in focused
    )
      opener.current = focused as HTMLElement;
    const hasNativeClose = offered === "native";
    const { width: w, height: h } = firstSize(width);
    const left = Math.round(window.screenX + (window.outerWidth - w) / 2);
    const top = Math.round(
      window.screenY + Math.max(48, window.outerHeight * 0.08),
    );
    const kept = [...parked]
      .reverse()
      .find(
        (entry) =>
          entry.name === name && entry.owner === owner && !entry.view.closed,
      );
    if (kept) {
      parked.delete(kept);
      window.clearTimeout(kept.timer);
    }
    let view: Window | null = kept?.view ?? null;
    try {
      view ??= window.open(
        requestUrl(name, owner, blocking),
        // No target name: a window still closing is never reused.
        "_blank",
        `popup,width=${w},height=${h},left=${left},top=${top}`,
      );
    } catch {
      // Some hosts signal refusal by throwing instead of returning null.
    }
    if (!view) {
      setPresentation("inline");
      return () => {
        presenting.current = false;
      };
    }
    setPresentation(null);
    let deadline = window.performance.now() + OPEN_TIMEOUT_MS;
    let release: (() => void) | undefined;
    let mounted: { document: Document; body: HTMLElement } | null = null;
    let shown = false;
    const undo: (() => void)[] = [];
    let retry: number | undefined;
    let retired = false;
    const detach = () => {
      mounted = null;
      while (undo.length) {
        try {
          undo.pop()?.();
        } catch {
          // A revoked WindowProxy can reject listener removal. The remaining
          // observers still belong to this document and need to be disconnected.
        }
      }
    };
    // The window's document can be replaced once as it settles on its blank
    // page; the dialog moves to whichever document the window holds.
    const settle = (target: Window): boolean => {
      try {
        const next = target.document;
        if (!next?.body || !next.head) return false;
        const { body } = next;
        if (next === mounted?.document && body === mounted.body) return true;
        detach();
        mounted = { document: next, body };
        body.dataset.taskWindow = name;
        undo.push(mirror(next));
        undo.push(followTitle(next));
        undo.push(escapeWithin(target));
        if (blocking) release ??= holdOwner(owner);
        undo.push(addDocument(next));
        shown = true;
        setPresentation({ view: target, body, hasNativeClose });
        return true;
      } catch {
        // A pending WindowProxy may not expose its document yet.
        return false;
      }
    };
    const target = view;
    const sync = () => {
      const closed = target.closed;
      if (!closed) {
        const now = window.performance.now();
        if (settle(target)) {
          deadline = now + OPEN_TIMEOUT_MS;
          return;
        }
        if (mounted) {
          detach();
          setPresentation(null);
        }
        if (now < deadline) return;
      }
      window.clearInterval(watch);
      retired = true;
      detach();
      release?.();
      if (!closed || !shown) {
        if (!closed) target.close();
        setPresentation("inline");
        return;
      }
      setPresentation(null);
      close.current();
      // Still mounted after its close: the surface may not close yet.
      retry = window.setTimeout(() => setAttempt((count) => count + 1), 0);
    };
    const watch = window.setInterval(sync, 150);
    sync();
    return () => {
      presenting.current = false;
      window.clearInterval(watch);
      window.clearTimeout(retry);
      if (retired) return;
      detach();
      release?.();
      if (target.closed) return;
      const entry = {
        name,
        owner,
        view: target,
        timer: window.setTimeout(() => {
          parked.delete(entry);
          if (!target.closed) target.close();
        }, 0),
      };
      parked.add(entry);
    };
  }, [name, owner, width, blocking, attempt]);
  React.useEffect(() => {
    if (!opened) return;
    // The popup may disappear before the passive effect or frame runs.
    const { view, body } = opened;
    const current = () => {
      try {
        return !view.closed && view.document.body === body;
      } catch {
        return false;
      }
    };
    if (!current()) return;
    const frame = view.requestAnimationFrame(() => {
      if (current())
        fitHeight(
          view,
          body.querySelector<HTMLElement>('[data-slot$="-content"]'),
        );
    });
    view.focus();
    return () => {
      if (current()) view.cancelAnimationFrame(frame);
    };
  }, [opened]);
  if (presentation === "inline") return inline(returnFocus);
  if (!opened) return null;
  return createPortal(
    <LayerContainer.Provider value={opened.body}>
      {children(opened.hasNativeClose, returnFocus)}
    </LayerContainer.Provider>,
    opened.body,
  );
}

export {
  focusOnOpen,
  LayerContainer,
  offerTaskWindows,
  TaskWindow,
  taskWindowDocuments,
  taskWindowsOffered,
  useLayerContainer,
  visitTaskWindows,
  widthToken,
};
