import { useMemo } from "react";
import { dockGeometry, type DockLayout, type DockPane } from "./docking";
import type { Host } from "./host";
import {
  homeTabShown,
  type HomeTab,
  type Layout,
  type Maximized,
} from "./layout";

type Area = Exclude<Maximized, null>;

/** Home's tabs the host can draw, in their order. */
export function homeTabsOffered(
  host: Pick<Host, "views" | "modelo" | "aeatSync">,
): HomeTab[] {
  return [
    ...(host.views !== undefined ? (["calendar"] as const) : []),
    ...(host.modelo !== undefined ? (["past-filings"] as const) : []),
    ...(host.aeatSync !== undefined ? (["aeat-sync"] as const) : []),
  ];
}

/** Which areas of the workspace are offered, expanded and on screen, and the
 * room the dock gives each, from the layout and the window's width. */
export function useWorkspaceVisibility({
  host,
  layout,
  docking,
  maximized,
  fullscreenPane,
  signedIn,
  viewportWidth,
  railWidth,
  splitMinA,
  agentMin,
  docsMin,
  panelMin,
  ledgerFloor,
}: {
  host: Host;
  layout: Layout;
  docking: DockLayout;
  maximized: Maximized;
  fullscreenPane: DockPane | null;
  signedIn: boolean;
  viewportWidth: number;
  railWidth: number;
  splitMinA: number;
  agentMin: number;
  docsMin: number;
  panelMin: number;
  ledgerFloor: number | null;
}) {
  const page = layout.page;
  const views = host.views;
  // What is on screen: a maximized area alone, otherwise every area that is
  // shown. The first pane holds the documentation or a view of the profile,
  // and is on screen while either is asked for.
  const profileOn = host.userProfile !== undefined && page === "profile";
  // Home holds the calendar, the past filings and the AEAT sync as tabs; a
  // tab is on while Home shows it.
  const homeTab = homeTabShown(layout, homeTabsOffered(host));
  const homeOn = views !== undefined && homeTab !== null;
  const calendarOn = homeOn && homeTab === "calendar";
  const ledgerOn = host.ledger !== undefined && page === "ledger";
  const withholdingOn = host.ledger !== undefined && page === "withholding";
  const referenceOn = views !== undefined && page === "reference";
  const operationsOn = views !== undefined && page === "operations";
  const declarationsOn = host.modelo !== undefined && page === "declarations";
  const browserOn = host.sedeView !== undefined && page === "browser";
  const aeatSyncOn = homeOn && homeTab === "aeat-sync";
  // A page of the window holds the first pane, in place of the documentation.
  const pageOn =
    homeOn ||
    profileOn ||
    ledgerOn ||
    withholdingOn ||
    referenceOn ||
    operationsOn ||
    declarationsOn ||
    browserOn;
  const besideRail = Math.max(0, viewportWidth - railWidth);
  const mainMin = Math.max(splitMinA, ledgerOn ? (ledgerFloor ?? 0) : 0);
  const agentFits = besideRail >= agentMin + mainMin;
  const agentTab = dockGeometry(docking, [
    "agent",
    "docs",
    "console",
    "python",
    "logs",
  ]).groups.find((entry) => entry.group.tabs.includes("agent"));
  const agentHasRoom =
    agentFits ||
    maximized === "agent" ||
    fullscreenPane === "agent" ||
    docking.floating.some((entry) => entry.pane === "agent") ||
    (agentTab?.group.tabs.length ?? 0) > 1 ||
    (!layout.docsShown && !pageOn && !layout.panelOpen);
  const dockOffered = useMemo<DockPane[]>(
    () =>
      [
        ...(signedIn && layout.agentShown && agentHasRoom
          ? ["agent" as const]
          : []),
        ...(layout.docsShown || pageOn ? ["docs" as const] : []),
        ...(layout.panelOpen ? (["console", "python", "logs"] as const) : []),
      ].filter((pane) => !docking.closed.includes(pane)),
    [
      signedIn,
      layout.agentShown,
      agentHasRoom,
      layout.docsShown,
      pageOn,
      layout.panelOpen,
      docking.closed,
    ],
  );
  const requestedExpansion =
    fullscreenPane ?? (maximized === "panel" ? layout.tab : maximized);
  const expandedPane =
    requestedExpansion && dockOffered.includes(requestedExpansion)
      ? requestedExpansion
      : null;
  const activePanes = useMemo(
    () =>
      expandedPane
        ? [expandedPane]
        : [
            ...dockGeometry(docking, dockOffered).groups.map(
              (item) => item.group.active,
            ),
            ...docking.floating
              .filter((item) => dockOffered.includes(item.pane))
              .map((item) => item.pane),
          ],
    [expandedPane, docking, dockOffered],
  );
  const unhidden = (area: Area) =>
    area === "panel"
      ? activePanes.some(
          (pane) => pane === "console" || pane === "python" || pane === "logs",
        )
      : activePanes.includes(area);
  const firstPaneShown =
    (layout.docsShown || pageOn || maximized === "docs") && unhidden("docs");
  const fitLedger =
    ledgerOn &&
    firstPaneShown &&
    !docking.floating.some((entry) => entry.pane === "docs");
  const dockMinimumWidths = useMemo(
    () =>
      fitLedger ? { docs: mainMin, agent: agentMin } : { agent: agentMin },
    [fitLedger, mainMin, agentMin],
  );
  // Side by side needs room for the first pane's minimum; a narrower window
  // stacks it without changing the remembered arrangement.
  const dockBesideWidths = useMemo(() => ({ docs: mainMin }), [mainMin]);
  // The panel keeps a usable handful of rows and the panes above it their
  // floor; a window too short for both shares its height between them.
  const dockMinimumHeights = useMemo(
    () => ({
      docs: docsMin,
      agent: docsMin,
      console: panelMin,
      python: panelMin,
      logs: panelMin,
    }),
    [docsMin, panelMin],
  );
  const docsVisible = firstPaneShown && !pageOn;
  const homeVisible = homeOn && firstPaneShown;
  const calendarVisible = calendarOn && firstPaneShown;
  const ledgerVisible = ledgerOn && firstPaneShown;
  const withholdingVisible = withholdingOn && firstPaneShown;
  const referenceVisible = referenceOn && firstPaneShown;
  const operationsVisible = operationsOn && firstPaneShown;
  const declarationsVisible = declarationsOn && firstPaneShown;
  const browserVisible = browserOn && firstPaneShown;
  const panelVisible = layout.panelOpen && unhidden("panel");
  const mainOccupied = firstPaneShown || panelVisible;
  // The agent works only for a profile signed in here: signed out, it is
  // not there at all, and it comes back as it was laid out on signing in.
  const agentVisible =
    signedIn &&
    (layout.agentShown || maximized === "agent") &&
    unhidden("agent");
  return {
    profileOn,
    homeOn,
    homeTab,
    calendarOn,
    ledgerOn,
    withholdingOn,
    referenceOn,
    operationsOn,
    declarationsOn,
    browserOn,
    aeatSyncOn,
    pageOn,
    agentFits,
    dockOffered,
    expandedPane,
    activePanes,
    firstPaneShown,
    dockMinimumWidths,
    dockBesideWidths,
    dockMinimumHeights,
    docsVisible,
    homeVisible,
    calendarVisible,
    ledgerVisible,
    withholdingVisible,
    referenceVisible,
    operationsVisible,
    declarationsVisible,
    browserVisible,
    panelVisible,
    mainOccupied,
    agentVisible,
  };
}
