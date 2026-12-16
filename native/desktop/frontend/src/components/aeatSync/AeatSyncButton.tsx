import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { useStrings } from "../../shell/strings";
import type { AeatSyncPreselect } from "../../shell/useAeatSyncAsk";

/**
 * The one way to get data from the AEAT, the same words, icon and look on
 * every surface. It opens the one AEAT sync panel with `preselect` chosen;
 * `name` only tells an assistive reader which data a button beside others
 * asks for, the visible words stay the same.
 */
export function AeatSyncButton({
  preselect,
  name,
  pending = false,
  disabled = false,
  className,
  onAsk,
}: {
  /** What the panel starts with chosen; absent, everything it serves. */
  preselect?: AeatSyncPreselect;
  /** The data this button asks for, said to assistive readers. */
  name?: string;
  pending?: boolean;
  disabled?: boolean;
  className?: string;
  onAsk(preselect: AeatSyncPreselect | undefined): void;
}) {
  const t = useStrings();
  return (
    <Button
      variant="outline"
      size="sm"
      data-aeat-sync-button=""
      className={className}
      pending={pending}
      disabled={disabled}
      aria-label={
        name ? t("desktop.aeat_sync.get_area", { area: name }) : undefined
      }
      onClick={() => onAsk(preselect)}
    >
      {!pending && <Icon name="sync" size="xs" />}
      {t("desktop.aeat_sync.get")}
    </Button>
  );
}
