import { CountryEditor } from "@/components/editors/CountryEditor";
import { NotesEditor } from "@/components/editors/NotesEditor";
import { TextEditor } from "@/components/editors/TextEditor";
import { TypedField } from "@/components/editors/TypedField";
import type { FieldSpec } from "@/shared/fieldKind";
import { countryName } from "@/shared/codeNames";
import { usedCodeOptions } from "../ledger/suggestions/ledgerSuggestions";
import { profileInput } from "../../shell/profileInput";
import { useStrings } from "../../shell/strings";
import type { ProfileField } from "../../shell/userProfile";

const SPECS: Readonly<Record<string, FieldSpec>> = {
  date: { kind: "date" },
  integer: { kind: "integer" },
  decimal: { kind: "decimal" },
  money: { kind: "money" },
  tax_id: { kind: "taxId" },
};

/** Stored text longer than this reads better over several lines. */
const LONG_TEXT = 60;

/** Whether a detail is free text whose stored value is long enough to be
 * edited over several lines. Read from what is stored, not from what is
 * typed, so the editor never changes shape under the person. */
export function isLongText(field: ProfileField): boolean {
  const { kind, type } = profileInput(field);
  return (
    kind === "text" &&
    type === "text" &&
    !field.masked &&
    !field.choices.length &&
    !field.country_options?.length &&
    (field.value ?? "").length > LONG_TEXT
  );
}

/** The editor a profile detail is entered in, by what the detail holds. The
 * value is the canonical text the profile saves, or the text typed while it
 * is not yet readable. */
export function ProfileValueEditor({
  field,
  value,
  onChange,
  ...rest
}: {
  field: ProfileField;
  value: string;
  onChange(value: string): void;
  id: string;
  disabled: boolean;
  required?: boolean;
  invalid?: boolean;
  describedBy?: string;
  onBlur?(): void;
}) {
  const locale = useStrings().locale ?? "en";
  const { name, autoComplete, kind, type } = profileInput(field);
  if (field.country_options?.length)
    return (
      <CountryEditor
        {...rest}
        name={name}
        value={value}
        onChange={onChange}
        suggestions={usedCodeOptions(
          [],
          (code) => countryName(locale, code) ?? undefined,
          { codes: field.country_options, locale },
        )}
      />
    );
  const spec = SPECS[kind];
  if (spec)
    return (
      <TypedField
        field={spec}
        {...rest}
        name={name}
        value={value}
        onChange={onChange}
      />
    );
  if (isLongText(field))
    return (
      <NotesEditor
        {...rest}
        name={name}
        value={value}
        onChange={onChange}
        autoComplete={autoComplete}
        rows={4}
        maxLength={4096}
      />
    );
  return (
    <TextEditor
      {...rest}
      name={name}
      value={value}
      onChange={onChange}
      type={type}
      autoComplete={autoComplete}
      maxLength={4096}
    />
  );
}
