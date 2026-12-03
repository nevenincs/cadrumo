import "./support/servedLimits";
import { expect, test } from "@playwright/test";
import { answer } from "../src/components/ledger/assets/assetFormValues";
import {
  KEPT_BASIS,
  KEPT_IVA,
  KEPT_PART,
  KEPT_TRANSACTION,
  keptFields,
  keptPartRequest,
  partFields,
  partKey,
  pickedPartFields,
  splitRequest,
} from "../src/components/ledger/assets/purchaseSplit";
import { purchaseOf } from "../src/components/ledger/assets/assetWrites";
import type { LedgerResult } from "../src/shell/ledger";
import { canonicalDecimal } from "../src/shell/ledgerGrammar";
import type { ActivityAssetAcquisitionCandidate } from "../src/shell/ledgerActivityAssetReadContract";
import {
  CANDIDATES,
  CORRECT,
  INSPECT,
  listOf,
  portOf,
  refused,
  settled,
} from "./support/assetContract";

// Splitting a purchase whose invoice lists several elements: the request the
// part editor makes from what is typed, and the scenario ledger's answer, which
// offers each part as a purchase of its own in place of the whole and moves an
// element that took the whole onto the part it keeps.

const SPLIT = "ledger.actividad-asset.split-acquisition";

const candidatesOf = async (port: ReturnType<typeof portOf>) =>
  (await settled<LedgerResult<typeof CANDIDATES>>(port.submit(CANDIDATES, {})))
    .candidates!;

/** Whole cents of a decimal text, and back. */
const toCents = (text: string) => Math.round(Number(text) * 100);
const fromCents = (cents: number) => (cents / 100).toFixed(2);

/** The first purchase that states its taxable base and IVA. */
const statedPurchase = (found: readonly ActivityAssetAcquisitionCandidate[]) =>
  found.find(
    (candidate) =>
      candidate.taxable_base !== null && candidate.iva_amount !== null,
  )!;

/** What an element's revision records it cost: price plus non-deductible
 * IVA, in cents. */
const recordedCost = (basis: {
  basis_amount: { decimal: string };
  non_deductible_iva: { decimal: string };
}) =>
  toCents(basis.basis_amount.decimal) +
  toCents(basis.non_deductible_iva.decimal);

/** Two parts of an element's own purchase, the first paying `paid` cents, so
 * that a cost up to it fits the part. */
const ownParts = (paid: number) => [
  {
    description: "Parte de este elemento",
    taxable_base: { decimal: fromCents(paid) },
    iva_amount: { decimal: "0.00" },
    amount: { decimal: fromCents(paid) },
  },
  {
    description: "Otro elemento",
    taxable_base: { decimal: "40" },
    iva_amount: { decimal: "8.4" },
    amount: { decimal: "48.4" },
  },
];

/** What a person types into two parts that share the purchase's figures:
 * the first takes `share` cents of the base, the second the rest. */
function twoParts(
  purchase: ActivityAssetAcquisitionCandidate,
  baseShift = 0,
): Record<string, string> {
  const base = toCents(purchase.taxable_base!.decimal);
  const iva = toCents(purchase.iva_amount!.decimal);
  const amount = toCents(purchase.amount.decimal);
  const first = Math.floor(base / 2);
  const firstIva = Math.floor(iva / 2);
  const firstAmount = Math.floor(amount / 2);
  return {
    [partKey(0, "description")]: "Monitor",
    [partKey(0, "taxable_base")]: fromCents(first),
    [partKey(0, "iva_amount")]: fromCents(firstIva),
    [partKey(0, "amount")]: fromCents(firstAmount),
    [partKey(1, "description")]: "Teclado",
    [partKey(1, "taxable_base")]: fromCents(base - first + baseShift),
    [partKey(1, "iva_amount")]: fromCents(iva - firstIva),
    [partKey(1, "amount")]: fromCents(amount - firstAmount),
  };
}

test("the parts typed become the request the split operation decodes, with no part left unstated", () => {
  const fields = [...partFields(0), ...partFields(1)];
  const draft = {
    [partKey(0, "description")]: "Monitor",
    [partKey(0, "taxable_base")]: "100.00",
    [partKey(0, "iva_amount")]: "21.00",
    [partKey(0, "amount")]: "121.00",
    [partKey(1, "description")]: "Teclado",
    [partKey(1, "taxable_base")]: "50.00",
    [partKey(1, "iva_amount")]: "10.50",
    [partKey(1, "amount")]: "60.50",
  };
  const stated = answer(fields, draft, null);
  expect(stated.problems).toEqual({});
  const request = splitRequest("tx-1", stated.values, 2, null)!;
  const figure = (text: string) => ({ decimal: canonicalDecimal(text)! });
  expect(request).toEqual({
    transaction_id: "tx-1",
    parts: [
      {
        description: "Monitor",
        taxable_base: figure("100.00"),
        iva_amount: figure("21.00"),
        amount: figure("121.00"),
      },
      {
        description: "Teclado",
        taxable_base: figure("50.00"),
        iva_amount: figure("10.50"),
        amount: figure("60.50"),
      },
    ],
  });
  // A part with a figure missing makes no request.
  const lacking = answer(
    fields,
    { ...draft, [partKey(1, "iva_amount")]: "" },
    null,
  );
  expect(splitRequest("tx-1", lacking.values, 2, null)).toBeNull();
  // One part alone is no split.
  expect(
    splitRequest("tx-1", answer(partFields(0), draft, null).values, 1, null),
  ).toBeNull();

  // An element that took the whole states which part it keeps and its cost.
  const kept = keptFields(2, String);
  const keeping = answer(
    [...fields, ...kept],
    {
      ...draft,
      [KEPT_PART]: "1",
      [KEPT_BASIS]: "50.00",
      [KEPT_IVA]: "0",
    },
    null,
  );
  expect(
    kept
      .find((field) => field.key === KEPT_PART)!
      .choices.map((choice) => choice.token),
  ).toEqual(["0", "1"]);
  expect(splitRequest("tx-1", keeping.values, 2, "asset-1")!.kept).toEqual({
    asset_id: "asset-1",
    part_index: 1,
    basis_amount: figure("50.00"),
    non_deductible_iva: figure("0"),
  });
});

test("a split purchase is offered as its parts, each with its own base and IVA and the purchase's evidence", async () => {
  const port = portOf();
  const before = await candidatesOf(port);
  const purchase = statedPurchase(before);
  const fields = [...partFields(0), ...partFields(1)];
  const stated = answer(fields, twoParts(purchase), null);
  const request = splitRequest(
    purchase.transaction_id,
    stated.values,
    2,
    null,
  )!;
  expect(Object.keys(request).sort()).toEqual(["parts", "transaction_id"]);

  const result = await settled<LedgerResult<typeof SPLIT>>(
    port.submit(SPLIT, request),
  );
  expect(result.outcome).toBe("succeeded");
  expect(result.parent_transaction_id).toBe(purchase.transaction_id);
  expect(result.history).toBeNull();
  const parts = result.part_transaction_ids!;
  expect(parts).toHaveLength(2);

  const after = await candidatesOf(port);
  const offered = after.map((candidate) => candidate.transaction_id);
  expect(offered).not.toContain(purchase.transaction_id);
  expect(offered).toEqual(expect.arrayContaining(parts));
  const first = after.find(
    (candidate) => candidate.transaction_id === parts[0],
  )!;
  expect(first).toMatchObject({
    description: "Monitor",
    taxable_base: request.parts[0]!.taxable_base,
    iva_amount: request.parts[0]!.iva_amount,
    invoice_evidence_id: purchase.invoice_evidence_id,
    evidence_fingerprint: purchase.evidence_fingerprint,
  });
  // The purchase is split once: a second split of it names no purchase.
  const again = await refused(port.submit(SPLIT, request));
  expect(again.detail.refusal.reason_key).toBe(
    "ledger.actividad_asset.errors.acquisition_transaction_missing",
  );
});

test("parts whose bases do not add up to the purchase are refused with the backend's reason, and nothing is split", async () => {
  const port = portOf();
  const before = await candidatesOf(port);
  const purchase = statedPurchase(before);
  const fields = [...partFields(0), ...partFields(1)];
  const stated = answer(fields, twoParts(purchase, 1), null);
  const request = splitRequest(
    purchase.transaction_id,
    stated.values,
    2,
    null,
  )!;
  const found = await refused(port.submit(SPLIT, request));
  expect(found.detail.refusal.code).toBe("REFUSED_ACTIVIDAD_ASSET_VALIDATION");
  expect(found.detail.refusal.reason_key).toBe(
    "ledger.actividad_asset.errors.split_acquisition_bases_do_not_add_up",
  );
  expect(
    Object.fromEntries(
      found.detail.refusal.reason_facts.map((fact) => [fact.key, fact.value]),
    ),
  ).toEqual({
    parts: fromCents(toCents(purchase.taxable_base!.decimal) + 1),
    stated: purchase.taxable_base!.decimal,
  });
  expect(await candidatesOf(port)).toEqual(before);
});

test("an element that took the whole purchase keeps its part at the cost stated, and the other part is offered", async () => {
  const port = portOf();
  const owning = [];
  for (const row of await listOf(port)) {
    const inspected = await settled<LedgerResult<typeof INSPECT>>(
      port.submit(INSPECT, { asset_id: row.asset_id }),
    );
    const latest = inspected.revisions!.at(-1)!;
    const purchase = purchaseOf(latest.revision);
    if (purchase !== null) owning.push({ row, latest, purchase });
  }
  const { row, latest, purchase } = owning[0]!;
  // The element keeps the cost it records, so no claim it carries is left
  // above it: only the payment it names moves.
  const cost = {
    basis_amount: latest.revision.basis.basis_amount,
    non_deductible_iva: latest.revision.basis.non_deductible_iva,
  };
  // The part it keeps pays exactly what the element records it cost.
  const parts = ownParts(recordedCost(latest.revision.basis));
  // Another element does not own this purchase.
  const other = owning.find((found) => found.purchase !== purchase);
  if (other !== undefined) {
    const refusal = await refused(
      port.submit(SPLIT, {
        transaction_id: purchase,
        parts,
        kept: {
          asset_id: other.row.asset_id,
          part_index: 0,
          basis_amount: { decimal: "100" },
          non_deductible_iva: { decimal: "0" },
        },
      }),
    );
    expect(refusal.detail.refusal.reason_key).toBe(
      "ledger.actividad_asset.errors.split_acquisition_not_its_purchase",
    );
  }

  const result = await settled<LedgerResult<typeof SPLIT>>(
    port.submit(SPLIT, {
      transaction_id: purchase,
      parts,
      kept: {
        asset_id: row.asset_id,
        part_index: 0,
        basis_amount: cost.basis_amount,
        non_deductible_iva: cost.non_deductible_iva,
      },
    }),
  );
  expect(result.outcome).toBe("succeeded");
  const [keptPart, freePart] = result.part_transaction_ids!;
  const inspected = await settled<LedgerResult<typeof INSPECT>>(
    port.submit(INSPECT, { asset_id: row.asset_id }),
  );
  const now = inspected.revisions!.at(-1)!;
  expect(now.revision.revision_number).toBe(
    latest.revision.revision_number + 1,
  );
  expect(purchaseOf(now.revision)).toBe(keptPart);
  expect(now.revision.basis).toMatchObject(cost);
  const offered = (await candidatesOf(port)).map(
    (candidate) => candidate.transaction_id,
  );
  expect(offered).toContain(freePart);
  expect(offered).not.toContain(keptPart);
});

test("an element left on its purchase once split moves onto the part its correction picks, at the cost stated", async () => {
  const port = portOf();
  const owning = [];
  for (const row of await listOf(port)) {
    const inspected = await settled<LedgerResult<typeof INSPECT>>(
      port.submit(INSPECT, { asset_id: row.asset_id }),
    );
    const latest = inspected.revisions!.at(-1)!;
    const purchase = purchaseOf(latest.revision);
    if (purchase !== null) owning.push({ row, latest, purchase });
  }
  const { row, latest, purchase } = owning[0]!;
  const cost = recordedCost(latest.revision.basis);
  const parts = ownParts(cost);
  // The ledger splits first; a cost above what the kept part paid refuses
  // the element's move, and the split stays.
  const refusal = await refused(
    port.submit(SPLIT, {
      transaction_id: purchase,
      parts,
      kept: {
        asset_id: row.asset_id,
        part_index: 0,
        basis_amount: { decimal: fromCents(cost + 1) },
        non_deductible_iva: { decimal: "0" },
      },
    }),
  );
  expect(refusal.detail.refusal.reason_key).toBe(
    "ledger.actividad_asset.errors.acquisition_cost_exceeds_payment",
  );
  const still = await settled<LedgerResult<typeof INSPECT>>(
    port.submit(INSPECT, { asset_id: row.asset_id }),
  );
  expect(purchaseOf(still.revisions!.at(-1)!.revision)).toBe(purchase);
  const offered = (await candidatesOf(port)).filter(
    (candidate) => candidate.split_from_transaction_id === purchase,
  );
  expect(offered.map((candidate) => candidate.description)).toEqual(
    parts.map((part) => part.description),
  );
  const [kept, other] = offered;

  // The correction form's fields: the part, then its cost.
  const fields = pickedPartFields();
  expect(fields.map((field) => [field.key, field.control])).toEqual([
    [KEPT_TRANSACTION, "candidate"],
    [KEPT_BASIS, "amount"],
    [KEPT_IVA, "amount"],
  ]);
  expect(
    keptPartRequest(
      latest,
      answer(fields, { [KEPT_TRANSACTION]: kept!.transaction_id }, null).values,
    ),
  ).toBeNull();
  const stated = answer(
    fields,
    {
      [KEPT_TRANSACTION]: kept!.transaction_id,
      // The element keeps the cost it records, so no claim it carries is
      // left above it.
      [KEPT_BASIS]: latest.revision.basis.basis_amount.decimal,
      [KEPT_IVA]: latest.revision.basis.non_deductible_iva.decimal,
    },
    null,
  );
  const request = keptPartRequest(latest, stated.values)!;
  expect(request.superseding_claims).toEqual([]);
  expect(request.revision.supersedes_revision_id).toBe(latest.revision_id);
  expect(Object.hasOwn(request.revision, "revision_number")).toBe(false);
  const result = await settled<LedgerResult<typeof CORRECT>>(
    port.submit(CORRECT, request),
  );
  expect(result.outcome).toBe("succeeded");

  const now = (
    await settled<LedgerResult<typeof INSPECT>>(
      port.submit(INSPECT, { asset_id: row.asset_id }),
    )
  ).revisions!.at(-1)!;
  expect(purchaseOf(now.revision)).toBe(kept!.transaction_id);
  expect(now.revision.basis).toMatchObject({
    basis_amount: stated.values[KEPT_BASIS],
    non_deductible_iva: stated.values[KEPT_IVA],
  });
  const after = (await candidatesOf(port)).map(
    (candidate) => candidate.transaction_id,
  );
  expect(after).not.toContain(kept!.transaction_id);
  expect(after).toContain(other!.transaction_id);
});
