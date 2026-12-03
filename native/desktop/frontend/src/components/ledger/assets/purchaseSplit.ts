import type { LedgerPort } from "../../../shell/ledger";
import type {
  ActivityAssetKeptPart,
  ActivityAssetSplitAcquisitionWindowRequest,
} from "../../../shell/ledgerActivityAssetContract";
import type { PublicDecimal } from "../../../shell/ledgerInvoiceContract";
import type { LandingCheck } from "../WritePause";
import { setupCall } from "../setup/setupModel";
import type { FieldChoice, FormField, FormValues } from "./assetFormValues";
import { correctionLanding } from "./assetWrites";

// One purchase invoice can list several elements, each taking its own part of
// the payment. The editor states the parts; the backend checks that they add
// up to the purchase and refuses them, in its own words, where they do not.

/** A split has at least two parts and the ledger takes at most this many. */
export const MIN_PARTS = 2;
export const MAX_PARTS = 64;

const PART_FACTS = [
  ["description", "text", "desktop.ledger.assets.field.description"],
  ["taxable_base", "amount", "desktop.ledger.column.taxable_base"],
  ["iva_amount", "amount", "desktop.ledger.column.iva_amount"],
  ["amount", "amount", "desktop.ledger.column.amount"],
] as const;

export const KEPT_PART = "kept.part_index";
export const KEPT_BASIS = "kept.basis_amount";
export const KEPT_IVA = "kept.non_deductible_iva";

/** The draft key of one fact of the part at `at`. */
export const partKey = (at: number, fact: string) => `part.${at}.${fact}`;

/** The fields of each part, in order, every one required. */
export const partFields = (at: number): FormField[] =>
  PART_FACTS.map(([fact, control, label]) => ({
    key: partKey(at, fact),
    label_key: label,
    control,
    required: true,
    choices: [],
  }));

/** The fields an element that took the whole purchase states for the part it
 * keeps: which part, and its cost for that part. `partLabel` words a part's
 * number. */
export const keptFields = (
  count: number,
  partLabel: (number: number) => string,
): FormField[] => [
  {
    key: KEPT_PART,
    label_key: "desktop.ledger.assets.split.kept_part",
    control: "choice",
    required: true,
    choices: Array.from({ length: count }, (_, at): FieldChoice => ({
      token: String(at),
      family: null,
      label: partLabel(at + 1),
    })),
  },
  {
    key: KEPT_BASIS,
    label_key: "desktop.ledger.assets.field.basis",
    control: "amount",
    required: true,
    choices: [],
  },
  {
    key: KEPT_IVA,
    label_key: "desktop.ledger.assets.field.non_deductible_iva",
    control: "amount",
    required: true,
    choices: [],
  },
];

const decimal = (found: unknown): PublicDecimal | null =>
  typeof found === "object" &&
  found !== null &&
  typeof (found as PublicDecimal).decimal === "string"
    ? (found as PublicDecimal)
    : null;

/**
 * The request the editor's values make, or null while one is missing. With
 * `keeping`, the element that took the whole purchase moves onto the part it
 * names.
 */
export function splitRequest(
  transactionId: string,
  values: FormValues,
  count: number,
  keeping: string | null,
): ActivityAssetSplitAcquisitionWindowRequest | null {
  const parts = [];
  for (let at = 0; at < count; at++) {
    const description = values[partKey(at, "description")];
    const amount = decimal(values[partKey(at, "amount")]);
    const base = decimal(values[partKey(at, "taxable_base")]);
    const iva = decimal(values[partKey(at, "iva_amount")]);
    if (
      typeof description !== "string" ||
      amount === null ||
      base === null ||
      iva === null
    )
      return null;
    parts.push({ amount, taxable_base: base, iva_amount: iva, description });
  }
  if (parts.length < MIN_PARTS || parts.length > MAX_PARTS) return null;
  if (keeping === null) return { transaction_id: transactionId, parts };
  const index = Number(values[KEPT_PART]);
  const basis = decimal(values[KEPT_BASIS]);
  const iva = decimal(values[KEPT_IVA]);
  if (!Number.isInteger(index) || basis === null || iva === null) return null;
  const kept: ActivityAssetKeptPart = {
    asset_id: keeping,
    part_index: index,
    basis_amount: basis,
    non_deductible_iva: iva,
  };
  return { transaction_id: transactionId, parts, kept };
}

/** A split landed if the purchase is no longer offered whole; one that moved
 * an element landed if that element stands past the revision it had. */
export const splitLanding = (
  port: LedgerPort,
  transactionId: string,
  kept: { assetId: string; revision: number } | null,
): LandingCheck =>
  kept !== null
    ? correctionLanding(port, kept.assetId, kept.revision)
    : async () => {
        const read = await setupCall(
          port,
          "ledger.actividad-asset.acquisition-candidates",
          {},
          false,
        );
        if (read.kind !== "done" || read.result.candidates === null)
          return null;
        return read.result.candidates.some(
          (found) => found.transaction_id === transactionId,
        )
          ? "not_saved"
          : "saved";
      };
