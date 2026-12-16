import { useCallback, useEffect, useState } from "react";
import type { Layout } from "./layout";
import type { useNavigator } from "./navigation/useNavigator";
import type { AeatSyncBringArea } from "./aeatSyncContract";

/** What a page asks the AEAT sync panel to have chosen when it opens: the
 * areas, and for filed declarations the years and modelo forms. What is not
 * named starts chosen in full; what the host does not serve is left out. */
export type AeatSyncPreselect = {
  areas: readonly AeatSyncBringArea[];
  years?: readonly number[];
  forms?: readonly string[];
};

/** Data from the AEAT asked for from another page: the AEAT sync tab takes
 * it over once it has the profile's areas and opens its one panel with that
 * choice made, through its own checks and run. Leaving the tab withdraws the
 * ask. */
export function useAeatSyncAsk({
  page,
  openView,
}: {
  page: Layout["page"];
  openView: ReturnType<typeof useNavigator>["openView"];
}) {
  const [asked, setAsked] = useState<AeatSyncPreselect | null>(null);
  const handled = useCallback(() => setAsked(null), []);
  const ask = useCallback(
    (
      areas: readonly AeatSyncBringArea[],
      filed?: Omit<AeatSyncPreselect, "areas">,
    ) =>
      openView("aeat-sync", {}, null, {
        opened: () => setAsked({ areas, ...filed }),
      }),
    [openView],
  );
  useEffect(() => {
    if (page !== "aeat-sync") setAsked(null);
  }, [page]);
  return { asked, handled, ask };
}
