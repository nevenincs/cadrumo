import type { Translate } from "../../../shell/strings";
import type { LedgerTransactionReviewProjection } from "../../../shell/ledgerReadContract";

/** A movement as the review names it. */
export function titleOf(
  t: Translate,
  rows: ReadonlyMap<string, LedgerTransactionReviewProjection>,
  id: string,
): string {
  return (
    rows.get(id)?.transaction.description ??
    t("desktop.ledger.apply.gone_movement")
  );
}
