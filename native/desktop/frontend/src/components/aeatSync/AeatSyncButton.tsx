import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import { useStrings } from "../../shell/strings";
import type { AeatSyncPreselect } from "../../shell/useAeatSyncAsk";

/**
 * The one way to download data from AEAT, the same icon and look on every
 * surface. It opens the one AEAT download panel with `preselect` chosen.
 * Elsewhere it reads "Download from AEAT"; inside the AEAT data tab, where
 * AEAT is already said, it reads `short` "Download". `name` says which data
 * it asks for to assistive readers; `iconOnly`, for a card beside others,
 * draws the icon alone with `name` in its tooltip.
 */
export function AeatSyncButton({
  preselect,
  name,
  iconOnly = false,
  short = false,
  pending = false,
  disabled = false,
  className,
  onAsk,
}: {
  /** What the panel starts with chosen; absent, everything it serves. */
  preselect?: AeatSyncPreselect;
  /** The data this button asks for, said to assistive readers. */
  name?: string;
  /** The icon alone, with `name` as its tooltip. */
  iconOnly?: boolean;
  /** Inside the AEAT data tab: "Download" without "from AEAT". */
  short?: boolean;
  pending?: boolean;
  disabled?: boolean;
  className?: string;
  onAsk(preselect: AeatSyncPreselect | undefined): void;
}) {
  const t = useStrings();
  if (name && iconOnly)
    return (
      <IconButton
        variant="outline"
        size="sm"
        data-aeat-sync-button=""
        className={className}
        pending={pending}
        disabled={disabled}
        label={t("desktop.aeat_sync.get_area", { area: name })}
        onClick={() => onAsk(preselect)}
      >
        <Icon name="download" size="xs" />
      </IconButton>
    );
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
      {!pending && <Icon name="download" size="xs" />}
      {t(short ? "desktop.aeat_sync.get" : "desktop.aeat_sync.get_from")}
    </Button>
  );
}
