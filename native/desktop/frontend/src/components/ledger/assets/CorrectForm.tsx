import { useState } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { formatDay } from "../../../shared/dateFormats";
import { useStrings } from "../../../shell/strings";
import { AssetForm, type ActProps } from "./AssetForm";
import { useLedgerRead } from "./assetFormState";
import { KeptSplit } from "./SplitPurchase";
import { staleClaims } from "./assetWrites";
import { figureText } from "./planWords";

/**
 * Corrects an element's tax facts or its method: a superseding revision, never
 * an edit of the last. The revision carries the element's baja, if it has one,
 * unchanged. The effective claims that no longer match the schedule
 * are offered to be recorded again under the corrected figures, in the same
 * write, so a failed correction leaves them as they were. The plan says which
 * claims are in effect and which of them no longer match. An element that took
 * a whole purchase listing several elements splits it here and keeps its own
 * part; the form then starts again from the corrected record.
 */
export function CorrectForm(props: ActProps & { assetId: string }) {
  const { port, reader, locale, assetId } = props;
  const t = useStrings();
  const plan = useLedgerRead(
    port,
    reader,
    "ledger.actividad-asset.plan",
    { asset_id: assetId },
    assetId,
  );
  const rows = plan.read?.kind === "done" ? plan.read.result.rows : null;
  const stale = rows !== null ? staleClaims(rows) : [];
  // Each is chosen until the person unchooses it.
  const [declined, setDeclined] = useState<ReadonlySet<string>>(new Set());
  // How many splits landed from here: each is a correction, so the form
  // starts again from the record it made.
  const [splits, setSplits] = useState(0);
  const chosen = stale
    .map((entry) => entry.claim.claim_id)
    .filter((id) => !declined.has(id));
  return (
    <AssetForm key={splits} {...props} kind="correction" supersede={chosen}>
      {stale.length > 0 && (
        <fieldset className="ledger-asset-supersede-claims flex flex-col gap-1.5">
          <legend className="mb-1 text-sm text-muted-foreground">
            {t("desktop.ledger.assets.correct.supersede")}
          </legend>
          {stale.map(({ year, claim }) => (
            <Label key={claim.claim_id} className="items-start text-foreground">
              <Checkbox
                className="mt-0.5"
                checked={!declined.has(claim.claim_id)}
                onChange={(event) =>
                  setDeclined((current) => {
                    const next = new Set(current);
                    if (event.target.checked) next.delete(claim.claim_id);
                    else next.add(claim.claim_id);
                    return next;
                  })
                }
              />
              {t("desktop.ledger.assets.correct.claim_item", {
                year,
                amount: figureText(locale, claim.amount) ?? "",
                from: formatDay(locale, claim.covered_from),
                until: formatDay(locale, claim.covered_through),
              })}
            </Label>
          ))}
        </fieldset>
      )}
      <KeptSplit
        port={port}
        reader={reader}
        locale={locale}
        assetId={assetId}
        split={splits > 0}
        onSplit={() => {
          setSplits((count) => count + 1);
          plan.reload();
          props.onWritten?.();
        }}
      />
    </AssetForm>
  );
}
