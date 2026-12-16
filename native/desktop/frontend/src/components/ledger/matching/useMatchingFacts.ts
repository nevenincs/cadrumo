// What matching reads beside the period's movements: the invoice catalogue,
// the links the two catalogues disagree about, and the declarations whose
// sealed figures the ledger has moved under. Each is read once it is shown
// and again when the page reads its movements again; a failed read is said
// as failed, never as nothing to match. It lives in this hook's memory and
// goes with the profile.

import { useCallback, useEffect, useRef, useState } from "react";
import type { LedgerCheckProjection } from "../../../shell/ledgerInvoiceContract";
import type { CatalogueInvoiceSnapshot } from "../../../shell/ledgerInvoiceContract";
import type { LedgerPort } from "../../../shell/ledger";
import type { LedgerPeriod } from "../../../shell/ledgerGrammar";
import { periodScope } from "../../../shell/ledgerScope";
import type { LedgerStatusProjection } from "../../../shell/ledgerReadContract";
import {
  readAnswer,
  readFailure,
  type LedgerReadFailure,
} from "../../../shell/ledgerWindow";
import { readLedgerAllPages } from "../useLedgerPages";

export type Facts<T> =
  | { phase: "reading"; value: T | null }
  | { phase: "ready"; value: T }
  | { phase: "failed"; failure: LedgerReadFailure; value: null };

export type MatchingFacts = {
  invoices: Facts<CatalogueInvoiceSnapshot[]>;
  inconsistencies: Facts<LedgerCheckProjection["link_inconsistencies"]>;
  affected: Facts<LedgerStatusProjection["stale_filings"]>;
};

const READING = { phase: "reading", value: null } as const;
const START: MatchingFacts = {
  invoices: READING,
  inconsistencies: READING,
  affected: READING,
};

async function read<T>(
  ask: () => Promise<Parameters<typeof readAnswer>[0]>,
  pick: (result: never) => T,
): Promise<Facts<T>> {
  try {
    const answer = readAnswer(await ask());
    return answer.kind === "answer"
      ? { phase: "ready", value: pick(answer.result as never) }
      : { phase: "failed", failure: answer.failure, value: null };
  } catch (error) {
    return { phase: "failed", failure: readFailure(error), value: null };
  }
}

/**
 * The facts matching needs from `reader`'s ledger, read while `shown`, and
 * again whenever `generation` names a new read of the movements. The link
 * check covers `period`, or every period where the page shows every period;
 * the links the invoices state are checked whatever it covers.
 */
export function useMatchingFacts(
  port: LedgerPort,
  reader: string | null,
  shown: boolean,
  generation: number | null,
  period: LedgerPeriod | null,
): { facts: MatchingFacts; reread(): void } {
  const year = period?.year ?? null;
  const code = period?.code ?? null;
  const [facts, setFacts] = useState<MatchingFacts>(START);
  const [wanted, setWanted] = useState(0);
  const asked = useRef(0);
  const lastReader = useRef(reader);

  useEffect(() => {
    if (lastReader.current !== reader) {
      lastReader.current = reader;
      setFacts(START);
    }
    if (!shown || reader === null) return;
    asked.current += 1;
    const mine = asked.current;
    const keep = <T>(held: Facts<T>): Facts<T> => ({
      phase: "reading",
      value: held.value,
    });
    setFacts((held) => ({
      invoices: keep(held.invoices),
      inconsistencies: keep(held.inconsistencies),
      affected: keep(held.affected),
    }));
    const settle =
      <K extends keyof MatchingFacts>(key: K) =>
      (value: MatchingFacts[K]) => {
        if (mine !== asked.current) return;
        setFacts((held) => ({ ...held, [key]: value }));
      };
    // Matching looks among every invoice, so every page is read.
    void readLedgerAllPages(port, "ledger.invoice.list", {})
      .then((answer): Facts<CatalogueInvoiceSnapshot[]> =>
        answer.kind === "answer"
          ? { phase: "ready", value: answer.result }
          : { phase: "failed", failure: answer.failure, value: null },
      )
      .then(settle("invoices"));
    void read(
      () =>
        port.submit(
          "ledger.check",
          periodScope(year === null || code === null ? null : { year, code }),
        ),
      (result: LedgerCheckProjection) => result.link_inconsistencies,
    ).then(settle("inconsistencies"));
    void read(
      () => port.submit("ledger.status", {}),
      (result: LedgerStatusProjection) => result.stale_filings,
    ).then(settle("affected"));
  }, [port, reader, shown, generation, wanted, year, code]);

  const reread = useCallback(() => setWanted((count) => count + 1), []);
  return { facts: reader === lastReader.current ? facts : START, reread };
}
