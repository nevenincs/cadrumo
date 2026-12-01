import { useCallback, useEffect, useState } from "react";
import type { Layout } from "./layout";
import type { useNavigator } from "./navigation/useNavigator";
import type { AeatSyncBringArea } from "./aeatSyncContract";

/** An update of some areas asked for from another page: the AEAT sync page
 * takes it over once it has the profile's areas and asks the person first,
 * through its own checks and run. Leaving the page withdraws the ask. */
export function useAeatSyncAsk({
  page,
  openView,
}: {
  page: Layout["page"];
  openView: ReturnType<typeof useNavigator>["openView"];
}) {
  const [asked, setAsked] = useState<readonly AeatSyncBringArea[] | null>(null);
  const handled = useCallback(() => setAsked(null), []);
  const ask = useCallback(
    (areas: readonly AeatSyncBringArea[]) =>
      openView("aeat-sync", {}, null, { opened: () => setAsked(areas) }),
    [openView],
  );
  useEffect(() => {
    if (page !== "aeat-sync") setAsked(null);
  }, [page]);
  return { asked, handled, ask };
}
