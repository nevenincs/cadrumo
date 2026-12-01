import { useState } from "react";
import { TypedField } from "@/components/editors/TypedField";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { formatDay } from "../../../shared/dateFormats";
import {
  formatAmount,
  formatDecimal,
  formatPercent,
} from "../../../shared/numbers";
import { facts, labelled } from "../../../shell/compose";
import type { GrammarRefusal } from "../../../shell/ledgerGrammar";
import type {
  ActivityAssetAcquisitionCandidate,
  ActivityAssetTableGroup,
  ActivityAssetFormOptionsView,
} from "../../../shell/ledgerActivityAssetReadContract";
import { useStrings, type Translate } from "../../../shell/strings";
import { EditorField } from "../setup/EditorField";
import { ChoiceField, FormGrid } from "../setup/SetupParts";
import { grammarText } from "../setup/setupWords";
import {
  specOf,
  type FieldSection,
  type FormDraft,
  type FormField,
} from "./assetFormValues";
import { ASSET_KEYS, tokenWord } from "./assetsWords";

const NO_NOTES: Readonly<Record<string, string | null>> = {};
const NO_KEYS: ReadonlySet<string> = new Set();
const CLASS_FIELD = "amortization.authority_class_key";
/** The fields beside which the chosen table class's corridor is said: the
 * class itself, and the coefficient chosen inside it. */
const CORRIDOR_FIELDS: ReadonlySet<string> = new Set([
  CLASS_FIELD,
  "amortization.linear_coefficient",
]);
/** What the registry allows a table class, as one line: the corridor of its
 * coefficient and its maximum period. */
const corridorText = (
  t: Translate,
  locale: string,
  group: ActivityAssetTableGroup,
) => {
  const text = ASSET_KEYS.plan.limits;
  return facts(t, [
    labelled(
      t,
      t(text.maximum_coefficient),
      formatPercent(locale, group.maximum_coefficient.decimal, {
        unit: "fraction",
      }),
    ),
    labelled(
      t,
      t(text.minimum_coefficient),
      formatPercent(locale, group.minimum_coefficient.decimal, {
        unit: "fraction",
      }),
    ),
    labelled(
      t,
      t(text.maximum_period),
      t(text.period_years, {
        years: formatDecimal(locale, group.maximum_period_years.decimal),
      }),
    ),
  ]);
};

/** The parts of a form in the order they are drawn, each with its heading. */
const SECTION_WORD: Readonly<Record<FieldSection, string>> = {
  element: "desktop.ledger.assets.form.section.element",
  acquisition: "desktop.ledger.assets.form.section.acquisition",
  cost: "desktop.ledger.assets.form.section.cost",
  opening: "desktop.ledger.assets.form.section.opening",
  method: "desktop.ledger.assets.form.section.method",
  method_optional: "desktop.ledger.assets.form.section.method_optional",
};
const SECTIONS = Object.keys(SECTION_WORD) as FieldSection[];

/** A choice's word: the generated word of its family, the catalogue key it
 * names, the text served with it, else the generic word. */
function choiceWord(
  t: Translate,
  option: FormField["choices"][number],
): string {
  if (option.family !== null) return tokenWord(t, option.family, option.token);
  if (option.word !== undefined) {
    const said = t(option.word);
    return said === option.word ? t(ASSET_KEYS.unrecognised) : said;
  }
  return option.label ?? t(ASSET_KEYS.unrecognised);
}

/**
 * The fields of an act, each drawn by its control. The form decides nothing
 * about them: their choices, bounds and starting values are the backend's. A
 * required field still to fill in is marked until something is typed; a
 * field the record cannot do without says so when it is emptied.
 */
export function FieldsGrid({
  fields,
  options,
  draft,
  onField,
  problems,
  missing,
  cleared = NO_KEYS,
  candidates,
  purchaseKnown,
  notes = NO_NOTES,
  locale,
}: {
  fields: readonly FormField[];
  options: ActivityAssetFormOptionsView | null;
  draft: FormDraft;
  onField(field: FormField, value: string): void;
  problems: Record<string, GrammarRefusal>;
  /** The fields to mark as still to fill in. */
  missing: ReadonlySet<string>;
  /** The fields emptied that the record cannot do without. */
  cleared?: ReadonlySet<string>;
  candidates: readonly ActivityAssetAcquisitionCandidate[];
  /** Fields the picked purchase does not know. */
  purchaseKnown: ReadonlySet<string>;
  /** What the backend says of a field's value, by field key. */
  notes?: Readonly<Record<string, string | null>>;
  locale: string;
}) {
  const t = useStrings();
  const [showOptional, setShowOptional] = useState(false);
  const unstated = (field: FormField) => (draft[field.key] ?? "") === "";
  const drawn = (field: FormField) => {
    const raw = draft[field.key] ?? "";
    const problem = problems[field.key];
    const fillIn = missing.has(field.key) && unstated(field);
    const emptied = cleared.has(field.key);
    const hint =
      [
        field.hint_key ? t(field.hint_key) : null,
        CORRIDOR_FIELDS.has(field.key)
          ? (() => {
              const chosen = draft[CLASS_FIELD] ?? "";
              const group = options?.table_groups.find(
                (found) => found.class_key === chosen,
              );
              return group ? corridorText(t, locale, group) : null;
            })()
          : null,
        notes[field.key] ?? null,
        purchaseKnown.has(field.key) && unstated(field)
          ? t("desktop.ledger.assets.field.not_known")
          : null,
        field.control === "candidate" && candidates.length === 0
          ? t("desktop.ledger.assets.field.acquisition_none", {
              movements: t("desktop.ledger.section.movements"),
              documents: t("desktop.ledger.section.documents"),
            })
          : null,
      ]
        .filter(Boolean)
        .join(" ") || undefined;
    const error = problem
      ? grammarText(t, problem)
      : emptied
        ? t("desktop.ledger.assets.write.cannot_clear")
        : fillIn
          ? t(ASSET_KEYS.write.fill_in)
          : null;
    const label = t(field.label_key);
    const choose = (value: string) => onField(field, value);
    const spec = specOf(field);
    return (
      <div key={field.key} data-field={field.key} className="contents">
        {spec === null ? (
          <ChoiceField
            label={label}
            value={raw}
            onValue={choose}
            placeholder={t("desktop.ledger.form.choose")}
            hint={hint}
            required={field.required}
            error={error}
            options={
              field.control === "candidate"
                ? candidates.map((candidate) => ({
                    value: candidate.transaction_id,
                    label: t("desktop.ledger.assets.field.acquisition_option", {
                      description: candidate.description,
                      date: formatDay(locale, candidate.booked_date),
                      amount: formatAmount(locale, candidate.amount.decimal, {
                        currency: candidate.currency,
                      }),
                    }),
                  }))
                : field.control === "flag"
                  ? [
                      { value: "yes", label: t("desktop.ledger.form.yes") },
                      { value: "no", label: t("desktop.ledger.form.no") },
                    ]
                  : field.choices.map((option) => ({
                      value: option.token,
                      label: choiceWord(t, option),
                    }))
            }
          />
        ) : (
          <EditorField label={label} hint={hint} error={error}>
            {(control) => (
              <TypedField
                {...control}
                field={spec}
                name={field.key}
                required={field.required}
                value={raw}
                onChange={choose}
                {...field.offers}
              />
            )}
          </EditorField>
        )}
      </div>
    );
  };
  if (!fields.some((field) => field.section !== undefined))
    return <FormGrid>{fields.map(drawn)}</FormGrid>;
  // An optional part opens on request, and stays open while one of its
  // fields says something or is marked.
  const optional = fields.filter(
    (field) => field.section === "method_optional",
  );
  const optionalOpen =
    showOptional ||
    optional.some(
      (field) =>
        !unstated(field) ||
        missing.has(field.key) ||
        problems[field.key] !== undefined,
    );
  return (
    <div className="flex flex-col gap-4">
      {SECTIONS.map((section) => {
        const inSection = fields.filter((field) => field.section === section);
        if (inSection.length === 0) return null;
        const heading = t(SECTION_WORD[section]);
        if (section === "method_optional")
          return (
            <div
              key={section}
              data-section={section}
              className="ledger-asset-form-section flex flex-col gap-2"
            >
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="ledger-asset-form-optional self-start"
                aria-expanded={optionalOpen}
                onClick={() => setShowOptional((open) => !open)}
              >
                <Icon name={optionalOpen ? "chevronDown" : "forward"} />
                {heading}
              </Button>
              {optionalOpen && <FormGrid>{inSection.map(drawn)}</FormGrid>}
            </div>
          );
        return (
          <fieldset
            key={section}
            data-section={section}
            className="ledger-asset-form-section flex flex-col gap-2"
          >
            <legend className="text-sm font-medium">{heading}</legend>
            <FormGrid>{inSection.map(drawn)}</FormGrid>
          </fieldset>
        );
      })}
    </div>
  );
}
