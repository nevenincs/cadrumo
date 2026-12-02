import type { PaneControl } from "../components/PaneHeader";
import { primaryChord, type Action } from "./actions";
import type { Maximized } from "./layout";
import type { Translate } from "./strings";

/** The control a pane's header carries for the arrangement: maximize or
 * restore the pane. */
export function paneControls({
  t,
  maximized,
  byId,
  toggleMaximize,
}: {
  t: Translate;
  maximized: Maximized;
  byId: (id: string) => Action | undefined;
  toggleMaximize: (area: Exclude<Maximized, null>) => void;
}) {
  const maximizeControl = (
    area: Exclude<Maximized, null>,
    labelKey: string,
  ): PaneControl => {
    const on = maximized === area;
    return {
      id: "maximize",
      icon: on ? "restore" : "maximize",
      label: on ? t("desktop.pane.restore") : t(labelKey),
      shortcut: primaryChord(byId("view.maximize")),
      pressed: on,
      run: () => toggleMaximize(area),
    };
  };
  return { maximizeControl };
}
