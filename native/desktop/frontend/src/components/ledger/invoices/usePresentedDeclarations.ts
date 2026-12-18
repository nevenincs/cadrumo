// Which declarations registered as presented an invoice's dates fall in, as
// the ledger answers it from the profile's filing records. The editor asks
// once a write is up for review, and never decides the periods itself.

import { useEffect, useState } from "react";
import type { LedgerPort } from "../../../shell/ledger";
import type {
  InvoiceAddWindowRequest,
  InvoiceUpdateWindowRequest,
  OutputLanguage,
} from "../../../shell/ledgerInvoiceContract";
import type {
  InvoiceDates,
  InvoicePresentedDeclaration,
} from "../../../shell/ledgerInvoiceReadContract";
import type { CatalogueInvoiceSnapshot } from "../../../shell/ledgerInvoiceContract";
import { readAnswer } from "../../../shell/ledgerWindow";

export type PresentedCheck =
  | { phase: "idle" }
  | { phase: "checking" }
  | { phase: "failed" }
  | {
      phase: "answered";
      declarations: readonly InvoicePresentedDeclaration[];
    };

/** The dates an add would store. */
export const addedDates = (
  request: InvoiceAddWindowRequest,
): InvoiceDates[] => [
  {
    issued_at: request.issued_at,
    operation_date: request.operation_date ?? null,
  },
];

/** The dates a correction leaves and the ones it brings: a move out of a
 * presented period changes that declaration as much as a move into one. */
export function correctedDates(
  stored: CatalogueInvoiceSnapshot,
  request: InvoiceUpdateWindowRequest,
): InvoiceDates[] {
  const before: InvoiceDates = {
    issued_at: stored.issued_at,
    operation_date: stored.operation_date,
  };
  if (!request.patch.fields.includes("operation_date")) return [before];
  return [
    before,
    {
      issued_at: stored.issued_at,
      operation_date: request.patch.values.operation_date ?? null,
    },
  ];
}

/** The ledger's answer for `dates`, asked again on `retry`; idle while no
 * dates are given. */
export function usePresentedDeclarations(
  port: LedgerPort,
  language: OutputLanguage,
  dates: readonly InvoiceDates[] | null,
) {
  const key = dates ? JSON.stringify(dates) : null;
  const [attempt, setAttempt] = useState(0);
  const [check, setCheck] = useState<PresentedCheck>({ phase: "idle" });
  useEffect(() => {
    if (key === null) {
      setCheck({ phase: "idle" });
      return;
    }
    let current = true;
    setCheck({ phase: "checking" });
    port
      .submit("ledger.invoice.presented-declarations", {
        output_language: language,
        dates: JSON.parse(key) as InvoiceDates[],
      })
      .then((outcome) => {
        if (!current) return;
        const answer = readAnswer(outcome);
        setCheck(
          answer.kind === "answer"
            ? {
                phase: "answered",
                declarations: answer.result.declarations,
              }
            : { phase: "failed" },
        );
      })
      .catch(() => {
        if (current) setCheck({ phase: "failed" });
      });
    return () => {
      current = false;
    };
  }, [port, language, key, attempt]);
  return { check, retry: () => setAttempt((count) => count + 1) };
}
