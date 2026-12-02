import { useMemo, type SetStateAction } from "react";
import type { Action } from "./actions";
import { focusedArea } from "./focusedArea";
import type { Maximized } from "./layout";
import type { Translate } from "./strings";
import { WORKSPACE_COLUMNS } from "./useWorkspaceFocus";

/** The arrangement's: resetting the layout and maximizing a column. */
export function useArrangementActions({
  t,
  maximized,
  setMaximized,
  askResetLayout,
  toggleMaximize,
  agentVisible,
  firstPaneShown,
}: {
  t: Translate;
  maximized: Maximized;
  setMaximized: (update: SetStateAction<Maximized>) => void;
  askResetLayout: () => void;
  toggleMaximize: (area: Exclude<Maximized, null>) => void;
  agentVisible: boolean;
  firstPaneShown: boolean;
}): Action[] {
  return useMemo<Action[]>(
    () => [
      {
        id: "layout.reset",
        label: t("desktop.dock.reset_layout"),
        group: "layout",
        icon: "restore",
        run: askResetLayout,
      },
      {
        id: "view.maximize",
        label: maximized
          ? t("desktop.pane.restore")
          : t("desktop.pane.maximize_focused"),
        group: "layout",
        icon: maximized ? "restore" : "maximize",
        chords: [
          { mod: true, shift: true, code: "KeyM", key: "M", scope: "global" },
        ],
        run: () => {
          if (maximized) return setMaximized(null);
          const area = focusedArea();
          toggleMaximize(
            area && area !== "rail"
              ? area
              : (WORKSPACE_COLUMNS.find((column) =>
                  column === "agent" ? agentVisible : firstPaneShown,
                ) ?? "docs"),
          );
        },
      },
      {
        id: "view.maximizeAgent",
        label: t("desktop.pane.maximize_agent"),
        group: "layout",
        icon: "maximize",
        enabled: () => maximized !== "agent",
        run: () => toggleMaximize("agent"),
      },
      {
        id: "view.maximizeDocs",
        label: t("desktop.pane.maximize_docs"),
        group: "layout",
        icon: "maximize",
        enabled: () => maximized !== "docs",
        run: () => toggleMaximize("docs"),
      },
      {
        id: "view.maximizePanel",
        label: t("desktop.pane.maximize_panel"),
        group: "layout",
        icon: "maximize",
        enabled: () => maximized !== "panel",
        run: () => toggleMaximize("panel"),
      },
    ],
    [
      t,
      maximized,
      setMaximized,
      askResetLayout,
      toggleMaximize,
      agentVisible,
      firstPaneShown,
    ],
  );
}
