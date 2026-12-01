import { Button } from "@/components/ui/button";
import { FieldDescription } from "@/components/ui/field";
import type { EvidenceReviewKnownPartyNamesProjection } from "../../../shell/ledgerDocumentReviewContract";
import { useStrings } from "../../../shell/strings";

/**
 * The names the catalogue already holds for the party's read identifier,
 * offered for the name field. Picking one only fills the field; the person
 * confirms it as any other correction. A name already shown is not offered.
 */
export function KnownPartyNames({
  known,
  readField,
  shown,
  onUse,
}: {
  known: EvidenceReviewKnownPartyNamesProjection | null | undefined;
  readField: string;
  shown: string;
  onUse(name: string): void;
}) {
  const t = useStrings();
  const names =
    readField === "supplier_name"
      ? known?.supplier
      : readField === "customer_name"
        ? known?.customer
        : undefined;
  const offered = (names ?? []).filter((name) => name !== shown.trim());
  if (offered.length === 0) return null;
  return (
    <FieldDescription className="ledger-draft-known-party flex flex-wrap items-center gap-x-2">
      {t("desktop.ledger.documents.known_party_names")}
      {offered.map((name) => (
        <Button
          key={name}
          size="xs"
          variant="link"
          className="w-fit"
          aria-label={t("desktop.ledger.documents.known_party_name_use", {
            name,
          })}
          onClick={() => onUse(name)}
        >
          {name}
        </Button>
      ))}
    </FieldDescription>
  );
}
