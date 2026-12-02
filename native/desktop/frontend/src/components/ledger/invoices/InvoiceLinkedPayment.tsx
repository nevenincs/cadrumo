import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { formatDay } from "../../../shared/dateFormats";
import { formatAmount } from "../../../shared/numbers";
import type {
  CatalogueInvoiceSnapshot,
  InvoiceLinkedPaymentSnapshot,
  PaymentStatus,
} from "../../../shell/ledgerInvoiceContract";
import { useStrings } from "../../../shell/strings";
import { EditorSection } from "./InvoiceFields";
import { paymentLabel } from "./invoiceWords";

/**
 * What the movements linked to an invoice pay of it, as the ledger serves
 * it, beside the payment status the person stored. A link never changes
 * that status: where the coverage supports another one, the ledger offers
 * it and the person takes it into the correction, which is reviewed and
 * saved like any other change.
 */
export function LinkedPaymentFact({
  invoice,
  payment,
  chosen,
  locale,
  onTake,
}: {
  invoice: CatalogueInvoiceSnapshot;
  payment: InvoiceLinkedPaymentSnapshot;
  /** The status the correction holds now. */
  chosen: PaymentStatus;
  locale: string;
  onTake(status: PaymentStatus): void;
}) {
  const t = useStrings();
  if (payment.coverage === "none") return null;
  const covered = formatAmount(locale, payment.covered.decimal);
  const settlement = formatAmount(locale, invoice.settlement_amount.decimal);
  const offer = payment.offer;
  return (
    <Alert
      icon={<Icon name="link" />}
      className="ledger-invoice-linked-payment col-span-2"
      data-coverage={payment.coverage}
    >
      <p>
        {t(`desktop.ledger.invoices.linked_payment.${payment.coverage}`, {
          covered,
          settlement,
          currency: invoice.currency,
        })}
      </p>
      {offer !== null && chosen !== offer && (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <span className="text-xs text-muted-foreground">
            {t("desktop.ledger.invoices.linked_payment.stored", {
              status: paymentLabel(t, invoice.payment_status),
            })}
          </span>
          <Button
            size="sm"
            variant="outline"
            className="ledger-invoice-take-payment"
            data-offer={offer}
            onClick={() => onTake(offer)}
          >
            {t(
              `desktop.ledger.invoices.linked_payment.take.${offer.toLowerCase()}`,
            )}
          </Button>
        </div>
      )}
      {offer !== null && chosen === offer && (
        <p className="mt-2 text-xs text-muted-foreground">
          {t("desktop.ledger.invoices.linked_payment.taken")}
        </p>
      )}
    </Alert>
  );
}

/**
 * The movements linked to an invoice, each by its day, concept and amount,
 * with a door that opens it among the movements. One that does not count as
 * payment says why.
 */
export function LinkedMovements({
  invoice,
  locale,
  onOpenMovement,
}: {
  invoice: CatalogueInvoiceSnapshot;
  locale: string;
  onOpenMovement?: (transactionId: string) => void;
}) {
  const t = useStrings();
  const payment = invoice.linked_payment;
  const count = invoice.linked_transaction_ids.length;
  return (
    <EditorSection title={t("desktop.ledger.invoices.linked")}>
      {payment === null ? (
        <p className="flex items-center gap-1.5 text-base">
          <Icon name="link" size="xs" />
          {t("desktop.ledger.invoices.linked_count", { count })}
        </p>
      ) : payment.movements.length === 0 && payment.missing.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {t("desktop.ledger.invoices.linked_payment.no_movements")}
        </p>
      ) : (
        <ul className="ledger-invoice-linked-movements grid gap-1.5">
          {payment.movements.map((movement) => (
            <li
              key={movement.transaction_id}
              className="flex items-center gap-3 rounded-md border border-border px-2 py-1.5"
              data-transaction-id={movement.transaction_id}
            >
              <span className="tabular-nums text-muted-foreground">
                {formatDay(locale, movement.date)}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate">{movement.description}</span>
                {movement.uncounted !== null && (
                  <span className="block text-xs text-muted-foreground">
                    {t(
                      `desktop.ledger.invoices.linked_payment.uncounted.${movement.uncounted}`,
                    )}
                  </span>
                )}
              </span>
              <span className="tabular-nums">
                {formatAmount(locale, movement.amount.decimal)}{" "}
                {movement.currency}
              </span>
              {onOpenMovement && (
                <Button
                  size="sm"
                  variant="ghost"
                  className="ledger-invoice-open-movement"
                  aria-label={t(
                    "desktop.ledger.invoices.linked_payment.open_named",
                    {
                      date: formatDay(locale, movement.date),
                      description: movement.description,
                    },
                  )}
                  onClick={() => onOpenMovement(movement.transaction_id)}
                >
                  <Icon name="arrow" />
                  {t("desktop.ledger.invoices.linked_payment.open")}
                </Button>
              )}
            </li>
          ))}
          {payment.missing.length > 0 && (
            <li className="text-xs text-muted-foreground">
              {t("desktop.ledger.invoices.linked_payment.missing", {
                count: payment.missing.length,
              })}
            </li>
          )}
        </ul>
      )}
      {count > 0 && (
        <p className="text-xs text-muted-foreground">
          {t("desktop.ledger.invoices.links_removable")}
        </p>
      )}
    </EditorSection>
  );
}
