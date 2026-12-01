import { expect, test } from "@playwright/test";
import { actionText } from "../src/components/ledger/editing/ReviewActions";
import type { Translate } from "../src/shell/strings";
import { label } from "./support/strings";

// The review names what an attach acts on: the invoice the person chose to
// attach a document to, by its served number and counterparty, and the
// generic words only where the person chose the movement itself. Every value
// is synthetic.

const t = Object.assign(
  (key: string, values?: Record<string, string | number>) =>
    label(key, values, "en"),
  { locale: "en" },
) as Translate;

const attach = {
  id: "attach:m1:e1",
  kind: "attach" as const,
  transactionId: "m1",
  evidenceId: "e1",
  attachmentIds: ["a1"],
};

test("an attach to a chosen invoice names the invoice", () => {
  const text = actionText(t, "en", {
    ...attach,
    invoice: {
      invoiceId: "i1",
      number: "SW-8790",
      counterparty: "Proveedor Ejemplo SA",
    },
  });
  expect(text).toContain("SW-8790");
  expect(text).toContain("Proveedor Ejemplo SA");
  expect(text).not.toBe(label("desktop.ledger.apply.action.attach_purchase"));
});

test("an attach to the movement itself keeps the purchase-invoice words", () => {
  expect(actionText(t, "en", attach)).toBe(
    label("desktop.ledger.apply.action.attach_purchase"),
  );
});
