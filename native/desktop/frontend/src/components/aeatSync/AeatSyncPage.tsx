import { memo, type ComponentProps, type RefObject } from "react";
import { PaneHeader, type PaneControl } from "../PaneHeader";
import { useStrings } from "../../shell/strings";
import { AeatSyncTab } from "./AeatSyncTab";

/**
 * The AEAT sync tab as a page of its own, with its title and the page width,
 * until Home carries the tab.
 */
export const AeatSyncPage = memo(function AeatSyncPage({
  page,
  pane,
  ...tab
}: ComponentProps<typeof AeatSyncTab> & {
  /** The page's own element, for whoever sends focus to it. */
  page: RefObject<HTMLElement | null>;
  /** The pane's title and controls, which the page's header carries. */
  pane: {
    controls: PaneControl[];
    onToggleMaximize: () => void;
  };
}) {
  const t = useStrings();
  return (
    <section
      ref={page}
      tabIndex={-1}
      className="relative flex min-h-0 flex-1 flex-col outline-none"
    >
      <PaneHeader
        title={t("desktop.aeat_sync.title")}
        controls={pane.controls}
        onToggleMaximize={pane.onToggleMaximize}
      />
      <div className="mx-auto flex min-h-0 w-full max-w-page flex-1 flex-col">
        <AeatSyncTab {...tab} />
      </div>
    </section>
  );
});
