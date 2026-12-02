import { useCallback, type RefObject, type SetStateAction } from "react";
import type { DockPane } from "./docking";
import type { Layout, Maximized, PanelTab } from "./layout";
import { WORKSPACE_COLUMNS } from "./useWorkspaceFocus";

/** How a column, the bottom panel or a maximized area is shown and put away,
 * from the rail, the palette, a shortcut or a pane's own controls. */
export function useColumnCommands({
  layout,
  maximized,
  setMaximized,
  patch,
  focusView,
  guarded,
  showPage,
  showDocs,
  pageOn,
  panelVisible,
  activePanes,
  agentVisible,
  agentFits,
  docsVisible,
  mainOccupied,
  wantsAgent,
}: {
  layout: Layout;
  maximized: Maximized;
  setMaximized: (update: SetStateAction<Maximized>) => void;
  patch: (change: Partial<Layout>) => void;
  focusView: (view: PanelTab) => void;
  guarded: (proceed: () => void) => void;
  showPage: (page: Layout["page"]) => void;
  showDocs: () => void;
  pageOn: boolean;
  panelVisible: boolean;
  activePanes: DockPane[];
  agentVisible: boolean;
  agentFits: boolean;
  docsVisible: boolean;
  mainOccupied: boolean;
  wantsAgent: RefObject<boolean>;
}) {
  const openTab = useCallback(
    (tab: PanelTab, { toggle = true }: { toggle?: boolean } = {}) => {
      if (
        toggle &&
        panelVisible &&
        activePanes.includes(tab) &&
        layout.tab === tab
      ) {
        patch({ panelOpen: false });
        if (maximized === "panel") setMaximized(null);
        return;
      }
      if (maximized && maximized !== "panel") setMaximized(null);
      patch({ panelOpen: true, tab });
      focusView(tab);
    },
    [
      panelVisible,
      activePanes,
      layout.tab,
      maximized,
      patch,
      focusView,
      setMaximized,
    ],
  );

  const toggleMaximize = useCallback(
    (area: Exclude<Maximized, null>) => {
      if (maximized === area) {
        setMaximized(null);
        return;
      }
      if (area === "agent" && !layout.agentShown) patch({ agentShown: true });
      if (area === "docs" && !layout.docsShown && !pageOn)
        patch({ docsShown: true });
      if (area === "panel" && !layout.panelOpen) patch({ panelOpen: true });
      setMaximized(area);
    },
    [
      maximized,
      setMaximized,
      layout.agentShown,
      layout.docsShown,
      layout.panelOpen,
      pageOn,
      patch,
    ],
  );

  // A column's own close: put away, and the layout restored if it was the
  // one maximized.
  const closeColumn = useCallback(
    (column: (typeof WORKSPACE_COLUMNS)[number]) => {
      if (column === "docs") {
        guarded(() => {
          showPage("docs");
          patch({ docsShown: false });
          setMaximized((area) => (area === column ? null : area));
        });
      } else {
        setMaximized((area) => (area === column ? null : area));
        patch({ agentShown: false });
      }
    },
    [patch, setMaximized, guarded, showPage],
  );
  // A column asked for from the rail, the palette or a shortcut: put away
  // when it is on screen, else shown with the layout restored around it.
  const toggleColumn = useCallback(
    (column: (typeof WORKSPACE_COLUMNS)[number]) => {
      const onScreen = column === "agent" ? agentVisible : docsVisible;
      if (onScreen && maximized === null) return closeColumn(column);
      if (column === "agent" && !agentFits) {
        // Too narrow to sit beside anything: the agent takes the window.
        if (onScreen) return closeColumn(column);
        patch({ agentShown: true });
        setMaximized(mainOccupied ? "agent" : null);
        wantsAgent.current = true;
        return;
      }
      setMaximized(null);
      if (column === "docs") showDocs();
      else {
        patch({ agentShown: true });
        wantsAgent.current = true;
      }
    },
    [
      agentVisible,
      agentFits,
      mainOccupied,
      docsVisible,
      maximized,
      closeColumn,
      setMaximized,
      showDocs,
      patch,
      wantsAgent,
    ],
  );
  return { openTab, toggleMaximize, closeColumn, toggleColumn };
}
