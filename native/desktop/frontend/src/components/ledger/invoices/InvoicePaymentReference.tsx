import { useMemo, useState } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Combobox } from "@/components/ui/combobox";
import { Icon } from "@/components/ui/icon";
import type { LedgerPort } from "../../../shell/ledger";
import type {
  CatalogueInvoiceSnapshot,
  InvoiceReferencedMovementSnapshot,
  TransactionDirection,
} from "../../../shell/ledgerInvoiceContract";
import type { LedgerTransactionProjection } from "../../../shell/ledgerInvoiceContract";
import { LEDGER_PAGE_SIZE } from "../../../shell/ledgerWindow";
import { useStrings } from "../../../shell/strings";
import { useSetupRead } from "../setup/SetupParts";
import { FormField } from "./InvoiceFields";
import type { CorrectionDraft } from "./invoiceModel";
import { paymentMovementWords } from "./invoiceWords";

/** A listed movement as the payment reference words it. */
function referencedOf(
  found: LedgerTransactionProjection,
): InvoiceReferencedMovementSnapshot {
  return {
    date: found.value_date ?? found.booked_date,
    description: found.description,
    amount: { decimal: found.amount },
    currency: found.currency,
    direction: found.direction as TransactionDirection,
  };
}

/** The movements of `year`, newest first, read once the person asks. */
function useYearMovements(
  port: LedgerPort,
  reader: string | null,
  year: number,
  wanted: boolean,
) {
  return useSetupRead(
    port,
    reader,
    "ledger.list",
    wanted
      ? {
          filters: ["period=0A", `year=${year}`],
          sort_by: "date",
          sort_order: "desc",
          limit: LEDGER_PAGE_SIZE,
        }
      : null,
    `invoice-payment:${year}:${wanted}`,
  ).read;
}

/**
 * The movement that paid the invoice, named by its day, concept and amount
 * as the ledger serves it. The person chooses it among the invoice's linked
 * movements first, then among the movements of the invoice's year and the
 * next; the movement's id is only the hidden value the correction sends.
 * The choice can be cleared, and a stored movement that is no longer in
 * the ledger is said to be gone.
 */
export function InvoicePaymentReference({
  port,
  reader,
  invoice,
  correction,
  locale,
  error,
  correct,
}: {
  port: LedgerPort;
  reader: string | null;
  invoice: CatalogueInvoiceSnapshot;
  correction: CorrectionDraft;
  locale: string;
  error: string | null;
  correct<K extends keyof CorrectionDraft>(
    key: K,
    value: CorrectionDraft[K],
  ): void;
}) {
  const t = useStrings();
  // The movements are read only once the person opens the choice.
  const [wanted, setWanted] = useState(false);
  const year = Number(invoice.issued_at.slice(0, 4));
  const issuedYear = useYearMovements(port, reader, year, wanted);
  const nextYear = useYearMovements(port, reader, year + 1, wanted);
  const choices = useMemo(() => {
    const listed = new Map<string, InvoiceReferencedMovementSnapshot>();
    const options: {
      value: string;
      label: string;
      group: string;
      keywords?: readonly string[];
    }[] = [];
    const linkedGroup = t("desktop.ledger.invoices.payment_reference.linked");
    for (const movement of invoice.linked_payment?.movements ?? []) {
      const referenced: InvoiceReferencedMovementSnapshot = {
        date: movement.date,
        description: movement.description,
        amount: movement.amount,
        currency: movement.currency,
        direction: movement.direction,
      };
      listed.set(movement.transaction_id, referenced);
      options.push({
        value: movement.transaction_id,
        label: paymentMovementWords(t, locale, invoice, {
          paymentId: movement.transaction_id,
          paymentMovement: referenced,
        }),
        group: linkedGroup,
      });
    }
    const otherGroup = t("desktop.ledger.invoices.payment_reference.other");
    for (const read of [issuedYear, nextYear])
      for (const { transaction: found } of read?.kind === "done"
        ? read.result.items
        : []) {
        if (listed.has(found.transaction_id)) continue;
        const referenced = referencedOf(found);
        listed.set(found.transaction_id, referenced);
        options.push({
          value: found.transaction_id,
          label: paymentMovementWords(t, locale, invoice, {
            paymentId: found.transaction_id,
            paymentMovement: referenced,
          }),
          group: otherGroup,
          keywords: [found.counterparty],
        });
      }
    return { listed, options };
  }, [invoice, issuedYear, nextYear, locale, t]);
  const reads = [issuedYear, nextYear];
  const footer = !wanted
    ? null
    : reads.some((read) => read === null)
      ? t("desktop.ledger.form.reading")
      : reads.some((read) => read?.kind !== "done")
        ? t("desktop.ledger.form.failed")
        : reads.some(
              (read) =>
                read?.kind === "done" && read.result.next_cursor !== null,
            )
          ? t("desktop.ledger.invoices.payment_reference.cut", {
              count: LEDGER_PAGE_SIZE,
            })
          : null;
  const stored = invoice.payment_reference;
  const gone =
    stored !== null &&
    stored.state === "missing" &&
    correction.paymentId === stored.transaction_id;
  const words = paymentMovementWords(t, locale, invoice, correction);
  return (
    <FormField
      label={t("desktop.ledger.invoices.field.payment_id")}
      hint={t("desktop.ledger.invoices.hint.payment_id")}
      error={error}
      className="ledger-invoice-payment-reference col-span-2"
    >
      {(control) => (
        <div className="flex flex-col gap-2">
          {gone && (
            <Alert
              tone="warning"
              icon={<Icon name="alert" />}
              className="ledger-invoice-payment-gone"
            >
              {t("desktop.ledger.invoices.payment_reference.missing_note")}
            </Alert>
          )}
          <div className="flex items-center gap-2">
            <Combobox
              label={t("desktop.ledger.invoices.field.payment_id")}
              value={correction.paymentId || null}
              options={choices.options}
              emptyLabel={t("desktop.ledger.inspector.no_match")}
              footer={footer}
              onCommit={(value) => {
                correct("paymentId", value);
                correct("paymentMovement", choices.listed.get(value) ?? null);
              }}
            >
              <Button
                {...control}
                type="button"
                variant="outline"
                data-state-reference={
                  correction.paymentId === ""
                    ? "none"
                    : gone
                      ? "missing"
                      : "chosen"
                }
                className="ledger-invoice-payment-choice min-w-0 flex-1 justify-between font-normal"
                onFocus={() => setWanted(true)}
                onPointerDown={() => setWanted(true)}
              >
                <span className="truncate">
                  {words || t("desktop.ledger.invoices.payment_reference.none")}
                </span>
                <Icon name="chevronDown" size="xs" />
              </Button>
            </Combobox>
            {correction.paymentId !== "" && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="ledger-invoice-payment-clear"
                onClick={() => {
                  correct("paymentId", "");
                  correct("paymentMovement", null);
                }}
              >
                {t("desktop.ledger.invoices.payment_reference.clear")}
              </Button>
            )}
          </div>
        </div>
      )}
    </FormField>
  );
}
