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

/** While a task window is open the main window takes no input: the host
 * disables it, and its own content is inert where a platform does not. */
let holds = 0;
function holdOwner(): () => void {
  holds += 1;
  document.body.inert = true;
  followFocus(true);
  return () => {
    holds -= 1;
    if (holds > 0) return;
    document.body.inert = false;
    followFocus(false);
  };
}

/**
 * While a task window is open this document reports, as its focused
 * element, the one focused in the newest task window. The foundation's focus
 * and roving-focus code compares against this document's focus wherever it
 * runs; without this an arrow key in a radio group or menu inside a task
 * window would pass over every item to the last. This document takes no
 * input meanwhile, so its own focus has nothing to say.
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
      const top = documents.at(-1);
      const theirs = top?.activeElement;
      return theirs && theirs !== top.body ? theirs : mine;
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
const OPEN_TIMEOUT_MS = 2_000;

/** Windows a surface let go of in this task, closed at the next one unless
 * the surface takes them back: one that mounts again at once, as a
 * development render does, keeps its window instead of opening a second. */
const parked = new Map<string, { view: Window; timer: number }>();

/**
 * Renders `children` into a native window named `name` while mounted, and
 * `inline` instead where the host refuses the window. The person closing the
 * window calls `onClose`; a surface that stays open gets its window back.
 */
function TaskWindow({
  name,
  width,
  onClose,
  inline,
  children,
}: {
  name: string;
  width: string;
  onClose: () => void;
  inline: React.ReactNode;
  children: (hasNativeClose: boolean) => React.ReactNode;
}) {
  const [opened, setOpened] = React.useState<Opened | null>(null);
  const [refused, setRefused] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  const close = React.useRef(onClose);
  React.useLayoutEffect(() => {
    close.current = onClose;
  });
  React.useLayoutEffect(() => {
    const hasNativeClose = offered === "native";
    const { width: w, height: h } = firstSize(width);
    const left = Math.round(window.screenX + (window.outerWidth - w) / 2);
    const top = Math.round(
      window.screenY + Math.max(48, window.outerHeight * 0.08),
    );
    const kept = parked.get(name);
    parked.delete(name);
    if (kept) window.clearTimeout(kept.timer);
    const view =
      kept && !kept.view.closed
        ? kept.view
        : window.open(
            `about:blank#${name}`,
            // No target name: a window still closing is never reused.
            "_blank",
            `popup,width=${w},height=${h},left=${left},top=${top}`,
          );
    if (!view) {
      setRefused(true);
      return;
    }
    setRefused(false);
    const deadline = window.performance.now() + OPEN_TIMEOUT_MS;
    let release: (() => void) | undefined;
    let mounted: Document | null = null;
    let undo: (() => void)[] = [];
    let ended = false;
    const leave = () => {
      undo.forEach((step) => step());
      undo = [];
      const at = documents.indexOf(mounted as Document);
      if (at >= 0) documents.splice(at, 1);
    };
    // The window's document can be replaced once as it settles on its blank
    // page; the dialog moves to whichever document the window holds.
    const settle = () => {
      let next: Document;
      try {
        next = view.document;
      } catch {
        // A pending WindowProxy may not expose its document yet.
        return;
      }
      if (!next?.body || next === mounted) return;
      leave();
      release ??= holdOwner();
      mounted = next;
      documents.push(mounted);
      mounted.body.dataset.taskWindow = name;
      undo = [mirror(mounted), followTitle(mounted), escapeWithin(view)];
      setOpened({ view, body: mounted.body, hasNativeClose });
    };
    const watch = window.setInterval(() => {
      if (!view.closed) {
        settle();
        if (mounted || window.performance.now() < deadline) return;
      }
      window.clearInterval(watch);
      if (ended) return;
      ended = true;
      leave();
      release?.();
      setOpened(null);
      if (!mounted) {
        if (!view.closed) view.close();
        setRefused(true);
        return;
      }
      close.current();
      // Still mounted after its close: the surface may not close yet.
      window.setTimeout(() => setAttempt((count) => count + 1), 0);
    }, 150);
    if (!view.closed) settle();
    return () => {
      window.clearInterval(watch);
      if (!ended) {
        ended = true;
        leave();
        release?.();
      }
      if (view.closed) return;
      const timer = window.setTimeout(() => {
        parked.delete(name);
        if (!view.closed) view.close();
      }, 0);
      parked.set(name, { view, timer });
    };
  }, [name, width, attempt]);
  React.useEffect(() => {
    if (!opened) return;
    const frame = opened.view.requestAnimationFrame(() =>
      fitHeight(
        opened.view,
        opened.body.querySelector<HTMLElement>('[data-slot$="-content"]'),
      ),
    );
    opened.view.focus();
    return () => opened.view.cancelAnimationFrame(frame);
  }, [opened]);
  if (refused) return inline;
  if (!opened) return null;
  return createPortal(
    <LayerContainer.Provider value={opened.body}>
      {children(opened.hasNativeClose)}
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
  widthToken,
};
