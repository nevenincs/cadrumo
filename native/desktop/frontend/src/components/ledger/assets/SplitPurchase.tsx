import { useState, type KeyboardEvent } from "react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { IconButton } from "@/components/ui/icon-button";
import type { LedgerPort } from "../../../shell/ledger";
import type { ActivityAssetAcquisitionCandidate } from "../../../shell/ledgerActivityAssetReadContract";
import { useStrings } from "../../../shell/strings";
import { WriteHold } from "../WritePause";
import { useSetupWrite } from "../setup/SetupParts";
import { setupCall } from "../setup/setupModel";
import { FieldsGrid } from "./AssetFieldsGrid";
import { WriteLine } from "./AssetFormStatus";
import { useLedgerRead } from "./assetFormState";
import type { RevisionBase } from "./assetRevision";
import { answer, type FormDraft, type FormField } from "./assetFormValues";
import { correctionLanding, neverReused, purchaseOf } from "./assetWrites";
import { ASSET_KEYS } from "./assetsWords";
import {
  KEPT_BASIS,
  KEPT_IVA,
  KEPT_PART,
  KEPT_TRANSACTION,
  keptFields,
  keptPartRequest,
  MAX_PARTS,
  MIN_PARTS,
  partFields,
  partKey,
  pickedPartFields,
  splitLanding,
  splitRequest,
} from "./purchaseSplit";

const NO_CANDIDATES: readonly ActivityAssetAcquisitionCandidate[] = [];
const NO_KEYS: ReadonlySet<string> = new Set();
const PART_FACTS = ["description", "taxable_base", "iva_amount", "amount"];

/** The element that took the whole purchase and moves onto the part it keeps,
 * at the revision it stands at. */
type Keeping = { assetId: string; revision: number };

type SplitProps = {
  port: LedgerPort;
  locale: string;
  /** The purchase split. */
  transactionId: string;
  keeping: Keeping | null;
  /** The split landed: the ledger's parts, in the order stated. */
  onSplit(parts: string[]): void;
};

/**
 * The parts of one purchase, each with its description, taxable base, IVA
 * and amount paid, from two up to what the ledger takes. Whether they add up
 * to the purchase is the backend's to say: a refusal shows its own words and
 * keeps what was typed. It sits inside another form, so Enter sends nothing.
 */
function SplitPurchase({
  port,
  locale,
  transactionId,
  keeping,
  onSplit,
  onClose,
}: SplitProps & { onClose(): void }) {
  const t = useStrings();
  const [count, setCount] = useState(MIN_PARTS);
  const [draft, setDraft] = useState<FormDraft>(
    keeping === null ? {} : { [KEPT_PART]: "0", [KEPT_IVA]: "0" },
  );
  // The kept part's cost follows its taxable base until it is typed.
  const [basisTyped, setBasisTyped] = useState(false);
  const [tried, setTried] = useState(false);
  const title = t("desktop.ledger.assets.split.title");
  const write = useSetupWrite(title);
  const rows = Array.from({ length: count }, (_, at) => partFields(at));
  const kept =
    keeping === null
      ? []
      : keptFields(count, (part) =>
          t("desktop.ledger.assets.split.part", { part }),
        );
  const fields = [...rows.flat(), ...kept];
  const answered = answer(fields, draft, null);
  const request = splitRequest(
    transactionId,
    answered.values,
    count,
    keeping?.assetId ?? null,
  );
  const missing = new Set(
    tried
      ? fields
          .filter((field) => (answered.values[field.key] ?? null) === null)
          .map((field) => field.key)
      : [],
  );

  const onField = (field: FormField, value: string) => {
    if (field.key === KEPT_BASIS) setBasisTyped(true);
    setDraft((current) => {
      const next = { ...current, [field.key]: value };
      const base = partKey(Number(next[KEPT_PART] ?? "0"), "taxable_base");
      if (
        keeping !== null &&
        !basisTyped &&
        (field.key === KEPT_PART || field.key === base)
      )
        next[KEPT_BASIS] = next[base] ?? "";
      return next;
    });
  };

  const addPart = () => setCount((current) => Math.min(current + 1, MAX_PARTS));
  const removePart = (removed: number) => {
    setDraft((current) => {
      const next = { ...current };
      for (let at = removed; at < count; at++)
        for (const fact of PART_FACTS) {
          const later = current[partKey(at + 1, fact)];
          if (at + 1 < count && later !== undefined)
            next[partKey(at, fact)] = later;
          else delete next[partKey(at, fact)];
        }
      const keptAt = Number(current[KEPT_PART] ?? "0");
      if (keeping !== null && keptAt >= removed)
        next[KEPT_PART] = String(keptAt === removed ? 0 : keptAt - 1);
      return next;
    });
    setCount((current) => Math.max(current - 1, MIN_PARTS));
  };

  const send = async () => {
    if (write.busy) return;
    if (request === null || Object.keys(answered.problems).length > 0) {
      setTried(true);
      return;
    }
    const done = await write.run(
      () =>
        setupCall(
          port,
          "ledger.actividad-asset.split-acquisition",
          request,
          true,
        ),
      splitLanding(port, transactionId, keeping),
    );
    if (done.kind === "done" && done.result.outcome === "succeeded")
      onSplit(done.result.part_transaction_ids ?? []);
  };

  // Enter in a part's field would send the form this editor sits in.
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Enter" && event.target instanceof HTMLInputElement) {
      event.preventDefault();
      event.stopPropagation();
    }
  };

  const grid = (drawn: readonly FormField[]) => (
    <FieldsGrid
      fields={drawn}
      options={null}
      draft={draft}
      onField={onField}
      problems={answered.problems}
      missing={missing}
      candidates={NO_CANDIDATES}
      purchaseKnown={NO_KEYS}
      locale={locale}
    />
  );

  return (
    <div
      role="group"
      aria-label={title}
      className="ledger-asset-split flex flex-col gap-3 rounded-md border p-3"
      onKeyDown={onKeyDown}
    >
      <p className="text-sm text-muted-foreground">
        {t("desktop.ledger.assets.split.intro")}
      </p>
      {rows.map((drawn, at) => (
        <fieldset
          key={at}
          data-part={at}
          className="ledger-asset-split-part flex flex-col gap-2"
        >
          <legend className="flex items-center gap-1 text-sm font-medium">
            {t("desktop.ledger.assets.split.part", { part: at + 1 })}
            {count > MIN_PARTS && (
              <IconButton
                type="button"
                size="sm"
                variant="ghost"
                label={t("desktop.ledger.inspector.split.remove_part", {
                  part: at + 1,
                })}
                className="ledger-asset-split-remove"
                onClick={() => removePart(at)}
              >
                <Icon name="close" />
              </IconButton>
            )}
          </legend>
          {grid(drawn)}
        </fieldset>
      ))}
      {count < MAX_PARTS && (
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="ledger-asset-split-add self-start"
          onClick={addPart}
        >
          <Icon name="plus" />
          {t("desktop.ledger.inspector.split.add_part")}
        </Button>
      )}
      {keeping !== null && (
        <fieldset className="ledger-asset-split-kept flex flex-col gap-2">
          <legend className="text-sm font-medium">
            {t("desktop.ledger.assets.split.kept")}
          </legend>
          {grid(kept)}
        </fieldset>
      )}
      {tried &&
        (request === null || Object.keys(answered.problems).length > 0) && (
          <p
            role="alert"
            className="ledger-asset-split-missing flex items-start gap-1.5 text-sm text-destructive"
          >
            <Icon name="alert" size="xs" className="mt-0.5" />
            <span>{t("desktop.ledger.assets.write.fix_marked")}</span>
          </p>
        )}
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          size="sm"
          variant="ghost"
          aria-disabled={write.busy || undefined}
          onClick={() => {
            if (!write.busy) onClose();
          }}
        >
          {t("desktop.ledger.form.cancel")}
        </Button>
        <WriteHold>
          <Button
            type="button"
            size="sm"
            className="ledger-asset-split-submit"
            aria-disabled={write.busy || undefined}
            onClick={() => void send()}
          >
            {write.busy
              ? t("desktop.ledger.form.saving")
              : t("desktop.ledger.assets.split.submit")}
          </Button>
        </WriteHold>
      </div>
      <WriteLine
        call={write.last}
        fields={fields}
        saved={{
          done: t("desktop.ledger.assets.split.done"),
          reused: t(ASSET_KEYS.write.reused),
          reusedOf: neverReused,
        }}
      />
    </div>
  );
}

/**
 * The act that splits a purchase into the elements its invoice lists: a
 * button that opens the parts' editor, closed again once the split lands.
 */
export function SplitDoor(props: SplitProps) {
  const t = useStrings();
  const [open, setOpen] = useState(false);
  if (!open)
    return (
      <WriteHold>
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="ledger-asset-split-open self-start"
          onClick={() => setOpen(true)}
        >
          <Icon name="split" />
          {t("desktop.ledger.assets.split.open")}
        </Button>
      </WriteHold>
    );
  return (
    <SplitPurchase
      {...props}
      onSplit={(parts) => {
        setOpen(false);
        props.onSplit(parts);
      }}
      onClose={() => setOpen(false)}
    />
  );
}

/**
 * Moving an element whose purchase was split since it took it onto the part it
 * keeps: one of the parts no element names yet, and the cost stated for it,
 * saved as a correction of the element.
 */
function KeepPart({
  port,
  locale,
  assetId,
  base,
  parts,
  onKept,
}: {
  port: LedgerPort;
  locale: string;
  assetId: string;
  base: RevisionBase;
  /** The parts of the purchase no element names. */
  parts: readonly ActivityAssetAcquisitionCandidate[];
  onKept(): void;
}) {
  const t = useStrings();
  const [draft, setDraft] = useState<FormDraft>({});
  const [tried, setTried] = useState(false);
  const write = useSetupWrite(t("desktop.ledger.assets.split.kept"));
  const fields = pickedPartFields();
  const answered = answer(fields, draft, null);
  const request = keptPartRequest(base, answered.values);
  const missing = new Set(
    tried
      ? fields
          .filter((field) => (answered.values[field.key] ?? null) === null)
          .map((field) => field.key)
      : [],
  );
  const onField = (field: FormField, value: string) =>
    setDraft((current) => {
      const next = { ...current, [field.key]: value };
      // A part fills the cost it knows, until another part is picked.
      const part = parts.find((found) => found.transaction_id === value);
      if (field.key === KEPT_TRANSACTION && part !== undefined) {
        next[KEPT_BASIS] = part.taxable_base?.decimal ?? "";
        next[KEPT_IVA] = part.non_deductible_iva?.decimal ?? "";
      }
      return next;
    });
  const send = async () => {
    if (write.busy) return;
    if (request === null || Object.keys(answered.problems).length > 0) {
      setTried(true);
      return;
    }
    const done = await write.run(
      () => setupCall(port, "ledger.actividad-asset.correct", request, true),
      correctionLanding(port, assetId, base.revision.revision_number),
    );
    if (done.kind === "done" && done.result.outcome === "succeeded") onKept();
  };
  return (
    <div
      role="group"
      aria-label={t("desktop.ledger.assets.split.kept")}
      className="ledger-asset-keep-part flex flex-col gap-3 rounded-md border p-3"
      onKeyDown={(event) => {
        // Enter in a field would send the form this control sits in.
        if (event.key === "Enter" && event.target instanceof HTMLInputElement) {
          event.preventDefault();
          event.stopPropagation();
        }
      }}
    >
      <p className="text-sm text-muted-foreground">
        {t("desktop.ledger.assets.split.pick_intro")}
      </p>
      <FieldsGrid
        fields={fields}
        options={null}
        draft={draft}
        onField={onField}
        problems={answered.problems}
        missing={missing}
        candidates={parts}
        purchaseKnown={NO_KEYS}
        locale={locale}
      />
      {tried &&
        (request === null || Object.keys(answered.problems).length > 0) && (
          <p
            role="alert"
            className="ledger-asset-split-missing flex items-start gap-1.5 text-sm text-destructive"
          >
            <Icon name="alert" size="xs" className="mt-0.5" />
            <span>{t("desktop.ledger.assets.write.fix_marked")}</span>
          </p>
        )}
      <WriteHold>
        <Button
          type="button"
          size="sm"
          className="ledger-asset-keep-part-submit self-start"
          aria-disabled={write.busy || undefined}
          onClick={() => void send()}
        >
          {write.busy
            ? t("desktop.ledger.form.saving")
            : t("desktop.ledger.assets.split.pick_submit")}
        </Button>
      </WriteHold>
      <WriteLine
        call={write.last}
        fields={fields}
        saved={{
          done: t("desktop.ledger.assets.split.kept_done"),
          reused: t(ASSET_KEYS.write.reused),
          reusedOf: neverReused,
        }}
      />
    </div>
  );
}

/**
 * Splitting the purchase an element took whole: the element keeps one part,
 * at the cost stated for it, and the other parts are offered to new elements.
 * Drawn only for an element that names a purchase of the ledger. Once that
 * purchase is split, its parts no element names are offered instead, and the
 * element moves onto the one it keeps.
 */
export function KeptSplit({
  port,
  reader,
  locale,
  assetId,
  split,
  onSplit,
}: {
  port: LedgerPort;
  reader?: string | null;
  locale: string;
  assetId: string;
  /** Whether a split already landed from this form. */
  split: boolean;
  onSplit(): void;
}) {
  const t = useStrings();
  const inspected = useLedgerRead(
    port,
    reader,
    "ledger.actividad-asset.inspect",
    { asset_id: assetId },
    assetId,
  );
  const base =
    inspected.read?.kind === "done"
      ? (inspected.read.result.revisions?.at(-1) ?? null)
      : null;
  const purchase = base === null ? null : purchaseOf(base.revision);
  const candidates = useLedgerRead(
    port,
    reader,
    "ledger.actividad-asset.acquisition-candidates",
    purchase === null ? null : {},
    `${assetId}:${purchase ?? ""}`,
  );
  const parts =
    candidates.read?.kind === "done"
      ? (candidates.read.result.candidates ?? NO_CANDIDATES).filter(
          (found) => found.split_from_transaction_id === purchase,
        )
      : null;
  const landed = () => {
    inspected.reload();
    candidates.reload();
    onSplit();
  };
  return (
    <div className="ledger-asset-kept-split flex flex-col gap-2">
      {split && (
        <Alert
          tone="success"
          icon={<Icon name="check" />}
          className="ledger-asset-split-saved"
        >
          {t("desktop.ledger.assets.split.kept_done")}
        </Alert>
      )}
      {base !== null &&
        purchase !== null &&
        parts !== null &&
        (parts.length > 0 ? (
          <KeepPart
            key={purchase}
            port={port}
            locale={locale}
            assetId={assetId}
            base={base}
            parts={parts}
            onKept={landed}
          />
        ) : (
          <SplitDoor
            key={purchase}
            port={port}
            locale={locale}
            transactionId={purchase}
            keeping={{ assetId, revision: base.revision.revision_number }}
            onSplit={landed}
          />
        ))}
    </div>
  );
}
