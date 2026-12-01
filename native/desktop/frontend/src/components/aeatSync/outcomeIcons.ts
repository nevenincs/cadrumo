import type { IconName } from "@/components/ui/icon";
import type { AeatSyncOutcome } from "../../shell/aeatSyncContract";

/** The icon that stands for how a read of AEAT data ended; an area's outcome
 * and a part's outcome are the same words. */
export const OUTCOME_ICONS: Record<AeatSyncOutcome, IconName> = {
  brought: "check",
  partial: "alert",
  nothing_found: "info",
  failed: "alert",
  not_available: "info",
  unknown: "unknown",
};
