import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import type { ModeloPort } from "../../../shell/modelo";
import type { ModeloIvaWalletBalanceProjection } from "../../../shell/modeloContract/modeloIvaWallet";
import type {
  ModeloWorkbenchFormProjectionV1,
  OperationNextStepV1,
} from "../../../shell/modeloContract/modeloWorkForm";
import {
  walletWriteKey,
  type ModeloWriteHolds,
} from "../../../shell/modeloWriteHolds";
import { useModeloBlockingWriteHold } from "../WriteHoldNotice";
import { runOperation } from "../dialogs/operationRun";
import type { OpeningBalanceAsk } from "./IvaWallet";

/** The backend offers the profile's IVA register and admits each action. */
export const hasIvaWallet = (envelope: ModeloWorkbenchFormProjectionV1) =>
  envelope.form.form.offers_iva_wallet;

/** The opening-balance entry the IVA balance is asked to open, and the door
 * that shows the balance (`showBalance`) and asks it at a served period. It
 * counts each ask, so the entry opens again each time rather than once. */
export function useOpeningBalanceAsk(showBalance: () => void) {
  const [ask, setAsk] = useState<OpeningBalanceAsk | null>(null);
  const open = useCallback(
    (year: number, code: string) => {
      showBalance();
      setAsk((asked) => ({
        count: (asked?.count ?? 0) + 1,
        period: { year, code },
      }));
    },
    [showBalance],
  );
  return [ask, open] as const;
}

/** Where a served IVA balance step leads on the declaration shown: the
 * opening-balance entry at the period it serves, or the balance view; null
 * for a step naming another modelo or declaration, or one keeping no IVA
 * balance. The window works out no period of its own. */
export type WalletStepPlace =
  { kind: "opening_balance"; year: number; code: string } | { kind: "balance" };
export function walletStepPlace(
  envelope: ModeloWorkbenchFormProjectionV1,
  step: OperationNextStepV1,
): WalletStepPlace | null {
  if (!hasIvaWallet(envelope)) return null;
  if (
    step.kind === "open_iva_wallet_opening_balance" &&
    step.modelo === envelope.form.form.modelo
  )
    return {
      kind: "opening_balance",
      year: step.filing_year,
      code: step.period_code,
    };
  if (
    step.kind === "open_iva_wallet" &&
    step.work_unit_id === envelope.work_unit_id
  )
    return { kind: "balance" };
  return null;
}

type BalanceRead =
  | { phase: "held" }
  | { phase: "reading" }
  | { phase: "ready"; result: ModeloIvaWalletBalanceProjection }
  | { phase: "failed"; words: string | null };

/** Balance reads never settle a write hold. Recovery also needs the owning form. */
export function useIvaWalletBalance(
  port: ModeloPort,
  holds: ModeloWriteHolds,
  year: number | null,
) {
  const [attempt, setAttempt] = useState(0);
  const blocking = useModeloBlockingWriteHold(holds, walletWriteKey);
  const version = useSyncExternalStore(
    holds.subscribe,
    () => holds.admissionVersion(walletWriteKey),
    () => 0,
  );
  const owner = useMemo(
    () => ({ port, holds, year, blocking, version, attempt }),
    [port, holds, year, blocking, version, attempt],
  );
  const [answer, setAnswer] = useState<{
    owner: object;
    read: BalanceRead;
  } | null>(null);
  useEffect(() => {
    if (year === null || blocking) return;
    let active = true;
    void runOperation(
      port,
      () => port.submit("modelo.iva-wallet.balance", { as_of_year: year }),
      () => active,
    ).then((outcome) => {
      if (!active || holds.admissionVersion(walletWriteKey) !== version) return;
      setAnswer({
        owner,
        read:
          outcome.kind === "settled"
            ? { phase: "ready", result: outcome.result }
            : {
                phase: "failed",
                words: outcome.kind === "refused" ? outcome.words : null,
              },
      });
    });
    return () => {
      active = false;
    };
  }, [port, holds, year, owner, version, blocking]);
  const read: BalanceRead = blocking
    ? { phase: "held" }
    : answer?.owner === owner
      ? answer.read
      : { phase: "reading" };
  return { read, reload: () => setAttempt((value) => value + 1) };
}
