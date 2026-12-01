// The palette's search of the signed-in profile's movements, invoices and
// documents: one `ledger.search` read through the Ledger port. The backend
// ranks the records and words each hit; the window only draws the hits and
// opens the record a chosen one names. Hits live in the palette's memory
// only, and go with it.

import type { LedgerPort } from "./ledger";
import type { LedgerPeriod } from "./ledgerGrammar";
import { ledgerPeriod } from "./ledgerPeriods";
import type {
  LedgerSearchHitV1,
  LedgerSearchResultV1,
} from "./ledgerReadContract";
import type { OutputLanguage } from "./ledgerClassificationContract";

export type { LedgerSearchHitV1, LedgerSearchResultV1 };

/** Searches the profile's ledger records; a search that does not settle
 * with an answer rejects with its code, as the declarations search does. */
export async function searchLedgerRecords(
  port: LedgerPort,
  query: string,
  language: OutputLanguage,
  limit: number,
): Promise<LedgerSearchResultV1> {
  const outcome = await port.submit("ledger.search", {
    query,
    output_language: language,
    limit,
  });
  if (outcome.kind === "settled") return outcome.result;
  throw {
    code:
      outcome.kind === "refused"
        ? (outcome.reason ?? "refused")
        : "unavailable",
  };
}

/** The Ledger view a hit opens, and what it selects there. A document has
 * no link that selects it, so it opens the Documents section. */
export function ledgerHitView(hit: LedgerSearchHitV1): {
  view: string;
  params: { select?: string };
  period: LedgerPeriod | null;
} {
  switch (hit.kind) {
    case "movement":
      return {
        view: "ledger/movements",
        params: { select: hit.record_id },
        period: ledgerPeriod(hit.period),
      };
    case "invoice":
      return {
        view: "ledger/invoices",
        params: { select: hit.record_id },
        period: ledgerPeriod(hit.period),
      };
  }
  return { view: "ledger/documents", params: {}, period: null };
}
