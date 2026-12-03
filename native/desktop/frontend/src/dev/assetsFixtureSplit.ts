// The scenario register's answer to splitting a purchase into the elements its
// invoice lists: each part becomes a ledger payment of its own, offered as a
// purchase in place of the whole, and an element that took the whole moves
// onto the part it keeps through the register's own correction. The figures
// a part states are the ones the request states; nothing is worked out here.

import type { JsonObject } from "../shell/ledger";
import type { ActivityAssetAcquisitionCandidate } from "../shell/ledgerActivityAssetReadContract";
import {
  asAmount,
  decimalOf,
  fromCents,
  json,
  STATE,
  textOf,
  toCents,
  VALIDATION,
  type Handler,
} from "./assetsFixtureBase";
import type { Register } from "./assetsFixtureRegister";
import { SCENARIO_LEDGER_PAYMENTS, SCENARIO_PAYMENTS } from "./assetsRegister";

/** The parts each split purchase became, by the purchase's id. */
export type SplitParts = Map<string, ActivityAssetAcquisitionCandidate[]>;

/** The purchase a request names: one the scenario offers, or a part of one
 * split since. */
export const purchaseNamed = (
  parts: SplitParts,
  id: unknown,
): ActivityAssetAcquisitionCandidate | undefined =>
  [...SCENARIO_PAYMENTS, ...[...parts.values()].flat()].find(
    (found) => found.transaction_id === id,
  );

const MIN_PARTS = 2;
const MAX_PARTS = 64;

export function makeSplit(
  register: Register,
  parts: SplitParts,
  correct: Handler,
) {
  const { ok, hex64, invalid, refuse, exact, find, latest, obj, taken } =
    register;

  /** The purchases offered, each split one by the parts no element took. */
  const candidates =
    (listed: Handler): Handler =>
    (request) => {
      const answer = listed(request);
      if (answer.outcome !== "succeeded") return answer;
      const offered = SCENARIO_PAYMENTS.flatMap(
        (purchase) => parts.get(purchase.transaction_id) ?? [purchase],
      );
      const ownedParents = [...parts.entries()]
        .filter(
          ([parent]) =>
            !SCENARIO_PAYMENTS.some((found) => found.transaction_id === parent),
        )
        .flatMap(([, made]) => made);
      return json({
        ...answer,
        candidates: [...offered, ...ownedParents].filter(
          (purchase) => !taken.has(purchase.transaction_id),
        ),
      });
    };

  /** What an element's own purchase states for its parts to inherit, where the
   * scenario offers it as no candidate: its evidence and day, no figure. */
  const ownedPurchase = (
    id: string,
    revision: JsonObject,
  ): ActivityAssetAcquisitionCandidate | undefined => {
    const payment = SCENARIO_LEDGER_PAYMENTS.find(
      (found) => found.transaction_id === id,
    );
    const acquisition = obj(revision.acquisition);
    if (payment === undefined || acquisition === null) return undefined;
    return {
      transaction_id: id,
      booked_date: textOf(revision.in_service_date) ?? "",
      description: payment.description,
      amount: { decimal: "0" },
      currency: "EUR",
      paid_in_euro: null,
      taxable_base: null,
      iva_amount: null,
      non_deductible_iva_state: "unknown",
      non_deductible_iva_state_key: `${STATE}unknown`,
      non_deductible_iva: null,
      invoice_evidence_id: textOf(acquisition.invoice_evidence_id),
      evidence_fingerprint: textOf(acquisition.evidence_fingerprint),
      split_from_transaction_id: null,
    };
  };

  const split: Handler = (request) => {
    exact(request, ["transaction_id", "parts", "kept"]);
    const shape = {
      parent_transaction_id: null,
      part_transaction_ids: null,
      history: null,
    };
    const parentId = textOf(request.transaction_id);
    const stated = request.parts;
    if (
      parentId === null ||
      !Array.isArray(stated) ||
      stated.length < MIN_PARTS ||
      stated.length > MAX_PARTS
    )
      return invalid();
    const given = stated.map((entry) => {
      const part = obj(entry);
      const amount = decimalOf(part?.amount);
      const base = decimalOf(part?.taxable_base);
      const iva = decimalOf(part?.iva_amount);
      const description = textOf(part?.description);
      if (
        amount === null ||
        base === null ||
        iva === null ||
        description === null
      )
        return invalid();
      return { amount, base, iva, description };
    });

    const kept = request.kept === undefined ? null : obj(request.kept);
    if (request.kept !== undefined && request.kept !== null && kept === null)
      return invalid();
    const element =
      kept === null ? undefined : find(textOf(kept.asset_id) ?? "");
    if (kept !== null && element === undefined)
      return refuse(VALIDATION, "asset_not_found", {}, shape);
    const current = element === undefined ? null : latest(element);
    if (
      current !== null &&
      obj(current.revision.acquisition)?.observed_transaction_id !== parentId
    )
      return refuse(
        VALIDATION,
        "split_acquisition_not_its_purchase",
        {},
        shape,
      );

    const parent =
      purchaseNamed(parts, parentId) ??
      (current === null
        ? undefined
        : ownedPurchase(parentId, current.revision as JsonObject));
    if (parent === undefined || parts.has(parentId))
      return refuse(
        VALIDATION,
        "acquisition_transaction_missing",
        { transaction_id: parentId },
        shape,
      );

    // The parts' bases and IVA add up to the purchase's, where it states them.
    const totals: [
      string,
      string | null,
      (part: (typeof given)[0]) => string,
    ][] = [
      [
        "split_acquisition_bases_do_not_add_up",
        parent.taxable_base?.decimal ?? null,
        (part) => part.base,
      ],
      [
        "split_acquisition_iva_does_not_add_up",
        parent.iva_amount?.decimal ?? null,
        (part) => part.iva,
      ],
    ];
    for (const [reason, whole, of] of totals) {
      if (whole === null) continue;
      const sum = given.reduce((cents, part) => cents + toCents(of(part)), 0);
      if (sum !== toCents(whole))
        return refuse(
          VALIDATION,
          reason,
          { parts: asAmount(fromCents(sum)), stated: asAmount(whole) },
          shape,
        );
    }

    const index = kept === null ? null : kept.part_index;
    if (
      index !== null &&
      (typeof index !== "number" ||
        !Number.isInteger(index) ||
        index < 0 ||
        index >= given.length)
    )
      return invalid();

    const made = given.map((part, at): ActivityAssetAcquisitionCandidate => ({
      ...parent,
      transaction_id: hex64(`split:${parentId}:${at}`),
      description: part.description,
      amount: { decimal: part.amount },
      paid_in_euro: parent.currency === "EUR" ? { decimal: part.amount } : null,
      taxable_base: { decimal: part.base },
      iva_amount: { decimal: part.iva },
      non_deductible_iva_state: "unknown",
      non_deductible_iva_state_key: `${STATE}unknown`,
      non_deductible_iva: null,
      split_from_transaction_id: parentId,
    }));

    const keptBasis = kept === null ? null : obj(kept.basis_amount);
    const keptIva = kept === null ? null : obj(kept.non_deductible_iva);
    if (kept !== null && (keptBasis === null || keptIva === null))
      return invalid();

    // The ledger splits first; the element then moves onto its part. Should
    // that correction be refused, the split stays and the element still names
    // the split purchase, for its own correction to repair.
    parts.set(parentId, made);
    taken.delete(parentId);
    let history: JsonObject | null = null;
    if (
      element !== undefined &&
      current !== null &&
      typeof index === "number"
    ) {
      const paid = made[index]!.paid_in_euro?.decimal ?? null;
      const cost =
        toCents(decimalOf(keptBasis) ?? "0") +
        toCents(decimalOf(keptIva) ?? "0");
      if (paid !== null && cost > toCents(paid))
        return refuse(
          VALIDATION,
          "acquisition_cost_exceeds_payment",
          {
            cost: asAmount(fromCents(cost)),
            price: asAmount(decimalOf(keptBasis)!),
            non_deductible_iva: asAmount(decimalOf(keptIva)!),
            paid: asAmount(paid),
          },
          shape,
        );
      const revision = structuredClone(current.revision) as JsonObject;
      const basis = obj(revision.basis)!;
      const corrected = correct({
        revision: {
          ...revision,
          revision_number: element.list.revision_number + 1,
          supersedes_revision_id: current.revision_id,
          // A correction states its baja; moving onto a part keeps the one recorded.
          disposal: revision.disposal ?? null,
          acquisition: {
            ...obj(revision.acquisition)!,
            observed_transaction_id: made[index]!.transaction_id,
          },
          basis: {
            ...basis,
            basis_amount: keptBasis!,
            non_deductible_iva: keptIva!,
          },
        },
        superseding_claims: [],
      });
      history = (corrected.history as JsonObject | null) ?? null;
      taken.add(made[index]!.transaction_id);
    }
    return json({
      ...ok,
      parent_transaction_id: parentId,
      part_transaction_ids: made.map((part) => part.transaction_id),
      history,
    });
  };

  return { candidates, split };
}
