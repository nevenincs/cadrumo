import { useCallback, type RefObject } from "react";
import type { DocsFrameApi } from "../components/DocsFrame";
import type { TerminalStatus } from "../components/TerminalPane";
import type { DockPane } from "./docking";
import { focusedArea } from "./focusedArea";
import type { TerminalKind } from "./host";

type PageRef = RefObject<HTMLElement | null>;

export function useFocusCycle({
  agentVisible,
  firstPaneShown,
  panelVisible,
  activePanes,
  status,
  focusView,
  focusRail,
  profilePage,
  ledgerPage,
  declarationsPage,
  homePage,
  withholdingPage,
  referencePage,
  operationsPage,
  calendarPage,
  aeatSyncPage,
  docs,
  agentBody,
}: {
  agentVisible: boolean;
  firstPaneShown: boolean;
  panelVisible: boolean;
  activePanes: DockPane[];
  status: Record<TerminalKind, TerminalStatus>;
  focusView: (view: TerminalKind | "logs") => void;
  focusRail: () => void;
  profilePage: PageRef;
  ledgerPage: PageRef;
  declarationsPage: PageRef;
  homePage: PageRef;
  withholdingPage: PageRef;
  referencePage: PageRef;
  operationsPage: PageRef;
  calendarPage: PageRef;
  aeatSyncPage: PageRef;
  docs: RefObject<DocsFrameApi | null>;
  agentBody: PageRef;
}) {
  // The keyboard's way between the areas of the window, in the order they
  // are laid out. A focused terminal keeps Tab for itself, so this is how
  // focus leaves one.
  const cycleFocus = useCallback(
    (step: 1 | -1) => {
      type Stop = [DockPane | "rail", boolean, () => void];
      const docsStop: Stop = [
        "docs",
        firstPaneShown &&
          (profilePage.current !== null ||
            ledgerPage.current !== null ||
            declarationsPage.current !== null ||
            homePage.current !== null ||
            withholdingPage.current !== null ||
            referencePage.current !== null ||
            operationsPage.current !== null ||
            calendarPage.current !== null ||
            aeatSyncPage.current !== null ||
            !!docs.current),
        () =>
          (
            profilePage.current ??
            ledgerPage.current ??
            declarationsPage.current ??
            homePage.current ??
            withholdingPage.current ??
            referencePage.current ??
            operationsPage.current ??
            calendarPage.current ??
            aeatSyncPage.current ??
            docs.current
          )?.focus(),
      ];
      const stops: Stop[] = [
        ["agent", agentVisible, () => agentBody.current?.focus()],
        docsStop,
        ...(["console", "python", "logs"] as const).map((tab): Stop => [
          tab,
          panelVisible && activePanes.includes(tab),
          () => {
            if (tab === "logs")
              document
                .querySelector<HTMLElement>(".logview .filter-text")
                ?.focus();
            // Without a session there is no terminal to focus; its tab is.
            else if (status[tab].phase === "unavailable")
              document.getElementById(`tab-${tab}`)?.focus();
            else focusView(tab);
          },
        ]),
      ];
      const shown: Stop[] = activePanes.flatMap((pane) =>
        stops.filter(([id, on]) => id === pane && on),
      );
      shown.push(["rail", true, focusRail]);
      const focused =
        document.activeElement?.closest<HTMLElement>("[data-dock-pane]")
          ?.dataset.dockPane ?? focusedArea();
      const at = shown.findIndex(([area]) => area === focused);
      const to =
        at === -1
          ? step === 1
            ? 0
            : shown.length - 1
          : (at + step + shown.length) % shown.length;
      shown[to]?.[2]();
    },
    [
      agentVisible,
      firstPaneShown,
      panelVisible,
      activePanes,
      status,
      focusView,
      focusRail,
      profilePage,
      ledgerPage,
      declarationsPage,
      homePage,
      withholdingPage,
      referencePage,
      operationsPage,
      calendarPage,
      aeatSyncPage,
      docs,
      agentBody,
    ],
  );
  return cycleFocus;
}
