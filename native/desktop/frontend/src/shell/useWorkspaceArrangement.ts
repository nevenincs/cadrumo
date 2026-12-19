import { useCallback, useRef, useState } from "react";
import { activateDockPane, type DockPane } from "./docking";
import type { Host } from "./host";
import {
  pageChange,
  resetWorkspaceLayout,
  type Layout,
  type LedgerView,
  type ProfileView,
} from "./layout";
import type { AccountPhase } from "./signIn";
import type { Translate } from "./strings";
import { useFullscreen } from "./useFullscreen";
import { useShellLayout } from "./useShellLayout";
import { useWindowPresentation } from "./useWindowPresentation";

/** How the workspace is arranged and how the window changes it: the saved
 * layout and preferences, the dock, full screen, what is maximized while
 * the account allows it, and the updates that show a pane or a page. */
export function useWorkspaceArrangement({
  host,
  phase,
  say,
  t,
}: {
  host: Host;
  phase: AccountPhase;
  say: (text: string) => void;
  t: Translate;
}) {
  const workspace = useRef<HTMLDivElement>(null);
  const { viewportWidth, prefersDark } = useWindowPresentation(workspace);
  const {
    prefs,
    setPrefs,
    layout,
    setLayout,
    docking,
    changeDocking,
    setMaximized,
  } = useShellLayout();
  const fullscreen = useFullscreen(host, () =>
    say(t("desktop.titlebar.failed")),
  );
  const [reset, setReset] = useState<"closed" | "confirm" | "applying">(
    "closed",
  );
  const resetOpener = useRef<HTMLElement | null>(null);
  const askResetLayout = useCallback((opener?: HTMLElement | null) => {
    const held = opener ?? document.activeElement;
    const triggerId = held
      ?.closest("[data-dock-menu]")
      ?.getAttribute("aria-labelledby");
    resetOpener.current = triggerId
      ? (held?.ownerDocument.getElementById(triggerId) ?? null)
      : held && "focus" in held
        ? (held as HTMLElement)
        : null;
    setReset("confirm");
  }, []);
  const closeReset = () =>
    setReset((current) => (current === "confirm" ? "closed" : current));
  const resetLayout = async () => {
    if (reset !== "confirm") return;
    setReset("applying");
    if (!(await fullscreen.leavePaneFullscreen())) {
      setReset("confirm");
      return;
    }
    setLayout(resetWorkspaceLayout);
    resetOpener.current = null;
    setReset("closed");
  };
  const enterFullscreen = fullscreen.toggle;
  const revealPane = fullscreen.reveal;
  const activatePane = useCallback(
    (pane: DockPane) => {
      revealPane(pane);
      changeDocking((current) => activateDockPane(current, pane));
    },
    [changeDocking, revealPane],
  );
  // The least width the Ledger page asks beside the agent, while it shows.
  const [ledgerFloor, setLedgerFloor] = useState<number | null>(null);
  // Account gating affects presentation without erasing the saved arrangement.
  const maximized =
    layout.maximized === "agent" && phase !== "signed-in"
      ? null
      : layout.maximized;
  // What navigation callbacks read when they run, after render.
  const layoutNow = useRef(layout);
  layoutNow.current = layout;
  // Shows a page through the layout store; only the navigator, past the
  // guards, calls it directly.
  const showPage = useCallback(
    (page: Layout["page"]) => {
      revealPane("docs");
      setLayout((current) => ({
        ...current,
        ...pageChange(page),
        docking: current.docking
          ? activateDockPane(current.docking, "docs")
          : null,
      }));
    },
    [revealPane, setLayout],
  );
  const patch = useCallback(
    (change: Partial<Layout>) => {
      const pane =
        change.tab ??
        (change.agentShown
          ? "agent"
          : change.docsShown
            ? "docs"
            : change.panelOpen
              ? layoutNow.current.tab
              : null);
      if (pane) revealPane(pane);
      setLayout((current) => {
        let docking = current.docking;
        if (docking && pane) docking = activateDockPane(docking, pane);
        return { ...current, docking, ...change };
      });
    },
    [revealPane, setLayout],
  );
  const changeProfileView = useCallback(
    (update: (current: ProfileView) => ProfileView) =>
      setLayout((current) => ({
        ...current,
        profileView: update(current.profileView),
      })),
    [setLayout],
  );
  const changeLedgerView = useCallback(
    (update: (current: LedgerView) => LedgerView) =>
      setLayout((current) => ({
        ...current,
        ledgerView: update(current.ledgerView),
      })),
    [setLayout],
  );
  return {
    resetOpen: reset !== "closed",
    resetOpener,
    resetPending: reset === "applying",
    closeReset,
    askResetLayout,
    resetLayout,
    workspace,
    viewportWidth,
    prefersDark,
    prefs,
    setPrefs,
    layout,
    setLayout,
    layoutNow,
    docking,
    changeDocking,
    maximized,
    setMaximized,
    fullscreen,
    enterFullscreen,
    revealPane,
    activatePane,
    ledgerFloor,
    setLedgerFloor,
    showPage,
    patch,
    changeProfileView,
    changeLedgerView,
  };
}
