// What scope a ledger read or check is asked for, and how the two refusals
// that are about scope rather than about the request are said. The backend
// reads only a period, a page, ids or an index: a selection it cannot place
// asks for a period, and a store not yet brought to the current layout asks
// for the profile to be opened again. Both are states with a way forward,
// not failures, so they are worded as guidance.

import type { PublicPeriod } from "./ledgerClassificationContract";
import { publicPeriod, type LedgerPeriod } from "./ledgerGrammar";
import type { Translate } from "./strings";

/** The refusal of a selection that needs a dated period. */
export const NEEDS_PERIOD = "REFUSED_LEDGER_SELECTION_NEEDS_PERIOD";
/** The refusal of a read of a store not yet upgraded; asking again after
 * the profile is opened again can succeed. */
export const STORE_NEEDS_UPGRADE = "REFUSED_PROFILE_STORE_NEEDS_UPGRADE";

/** A scope refusal the page words as guidance. */
export type ScopeState = "needs_period" | "store_needs_upgrade";

/** The scope state a refusal `reason` names, or null for any other. */
export function scopeState(
  reason: string | null | undefined,
): ScopeState | null {
  if (reason === NEEDS_PERIOD) return "needs_period";
  if (reason === STORE_NEEDS_UPGRADE) return "store_needs_upgrade";
  return null;
}

/** The guidance for a scope refusal, or null where `reason` is another. */
export function scopeText(
  t: Translate,
  reason: string | null | undefined,
): string | null {
  const state = scopeState(reason);
  return state === null ? null : t(`desktop.ledger.scope.${state}`);
}

/** The scope of a check or export: the period chosen, or every period when
 * every period is what the page shows. */
export type PeriodScope =
  | { period: PublicPeriod; every_period?: never }
  | { every_period: true; period?: never };

export function periodScope(period: LedgerPeriod | null): PeriodScope {
  return period === null
    ? { every_period: true }
    : { period: publicPeriod(period) };
}
