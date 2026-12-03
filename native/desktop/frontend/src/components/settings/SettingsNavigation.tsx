import { useId, useRef, useState, type RefObject } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { Field, FieldLabel } from "@/components/ui/field";
import type { SettingsSection } from "../../shell/SettingsContext";
import type {
  SettingsNavigation as Navigation,
  SettingsSearchItem,
  SettingsSnapshot,
} from "../../shell/settingsNavigation";
import { searchSettings, settingsHighlights } from "../../shell/settingsSearch";
import { countWords, useStrings } from "../../shell/strings";
import { formatCount } from "../../shared/numbers";

export function SettingsNavigation({
  navigation,
  state,
  sections,
  items,
  searchRef,
}: {
  navigation: Navigation;
  state: SettingsSnapshot;
  sections: readonly SettingsSection[];
  items: readonly SettingsSearchItem[];
  searchRef: RefObject<HTMLInputElement | null>;
}) {
  const t = useStrings();
  const id = useId();
  const composing = useRef(false);
  const [draft, setDraft] = useState<{ value: string; query: string } | null>(
    null,
  );
  const [active, setActive] = useState({ query: "", index: 0 });
  const results = searchSettings(
    [...items, ...state.sources.flatMap((source) => source.items)].filter(
      (item) => sections.some((section) => section.id === item.section),
    ),
    state.query,
  );
  const activeIndex = Math.min(
    active.query === state.query ? active.index : 0,
    Math.max(0, results.length - 1),
  );
  const groups = [
    { id: "preferences", label: t("desktop.settings.preferences") },
    { id: "advanced", label: t("desktop.settings.advanced") },
  ] as const;
  const clear = () => {
    setDraft(null);
    navigation.setQuery("");
    searchRef.current?.focus();
  };
  const optionId = (index: number) => `${id}-result-${index}`;
  const statuses = new Set(state.sources.map((source) => source.state));
  return (
    <aside className="flex min-h-0 min-w-0 flex-col gap-3 settings-short:overflow-visible">
      <Field>
        <FieldLabel htmlFor={`${id}-search`}>
          {t("desktop.settings.search")}
        </FieldLabel>
        <Input
          ref={searchRef}
          id={`${id}-search`}
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={Boolean(state.query)}
          aria-controls={state.query ? `${id}-results` : undefined}
          aria-activedescendant={
            state.query && results.length ? optionId(activeIndex) : undefined
          }
          value={draft?.query === state.query ? draft.value : state.query}
          onChange={(event) => {
            if (composing.current)
              setDraft({ value: event.target.value, query: state.query });
            else {
              setDraft(null);
              navigation.setQuery(event.target.value);
            }
            setActive({ query: event.target.value, index: 0 });
          }}
          onCompositionStart={() => {
            composing.current = true;
          }}
          onCompositionEnd={(event) => {
            composing.current = false;
            setDraft(null);
            navigation.setQuery(event.currentTarget.value);
            setActive({ query: event.currentTarget.value, index: 0 });
          }}
          onKeyDown={(event) => {
            if (
              event.nativeEvent.isComposing ||
              composing.current ||
              event.keyCode === 229
            )
              return;
            if (
              state.query &&
              results.length &&
              (event.key === "ArrowDown" || event.key === "ArrowUp")
            ) {
              event.preventDefault();
              const index =
                (activeIndex +
                  (event.key === "ArrowDown" ? 1 : -1) +
                  results.length) %
                results.length;
              setActive({ query: state.query, index });
              event.currentTarget.ownerDocument
                .getElementById(optionId(index))
                ?.scrollIntoView({ block: "nearest" });
            } else if (state.query && results.length && event.key === "Enter") {
              event.preventDefault();
              const item = results[activeIndex];
              if (item)
                navigation.select({ section: item.section, item: item.id });
            }
          }}
        />
      </Field>
      {state.query ? (
        <>
          <div
            role="status"
            className="grid gap-1 text-sm text-muted-foreground"
          >
            <p>
              {results.length
                ? countWords(
                    t,
                    results.length,
                    {
                      one: "desktop.settings.results_one",
                      other: "desktop.settings.results",
                    },
                    { count: formatCount(t.locale ?? "en", results.length) },
                  )
                : t("desktop.settings.no_results")}
            </p>
            {statuses.has("loading") && (
              <p>{t("desktop.settings.search_loading")}</p>
            )}
            {statuses.has("idle") && <p>{t("desktop.settings.search_idle")}</p>}
            {statuses.has("unavailable") && (
              <p>{t("desktop.settings.search_unavailable")}</p>
            )}
            {statuses.has("failed") && (
              <p>{t("desktop.settings.search_failed")}</p>
            )}
          </div>
          <Button
            variant="ghost"
            size="sm"
            className="justify-self-start self-start"
            onClick={clear}
          >
            {t("desktop.settings.clear_search")}
          </Button>
          <div
            id={`${id}-results`}
            role="listbox"
            aria-label={t("desktop.settings.search")}
            className="grid min-h-0 gap-1 overflow-y-auto settings-short:overflow-visible"
          >
            {results.map((item, index) => (
              <button
                key={`${item.section}:${item.id}:${index}`}
                id={optionId(index)}
                type="button"
                role="option"
                aria-selected={index === activeIndex}
                className="grid min-w-0 gap-1 rounded-md border border-transparent px-2 py-2 text-left text-sm break-words outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring aria-selected:border-primary aria-selected:bg-secondary"
                onClick={() =>
                  navigation.select({ section: item.section, item: item.id })
                }
              >
                <span>
                  {settingsHighlights(item.label, state.query).map(
                    (part, partIndex) =>
                      part.match ? (
                        <mark
                          key={partIndex}
                          className="bg-transparent font-semibold text-primary"
                        >
                          {part.text}
                        </mark>
                      ) : (
                        part.text
                      ),
                  )}
                </span>
                <span className="text-xs text-muted-foreground">
                  {[
                    sections.find((section) => section.id === item.section)
                      ?.label,
                    ...item.context,
                  ]
                    .filter(
                      (value, contextIndex, all) =>
                        value && all.indexOf(value) === contextIndex,
                    )
                    .join(" · ")}
                </span>
              </button>
            ))}
          </div>
        </>
      ) : (
        <>
          <nav
            aria-label={t("desktop.settings.section")}
            className="grid min-h-0 content-start gap-5 overflow-y-auto settings-narrow:hidden settings-short:overflow-visible"
          >
            {groups.map(
              (group) =>
                sections.some((section) => section.group === group.id) && (
                  <div key={group.id} className="grid gap-1">
                    <h3 className="px-2 text-xs font-medium text-muted-foreground">
                      {group.label}
                    </h3>
                    {sections
                      .filter((section) => section.group === group.id)
                      .map((section) => (
                        <button
                          key={section.id}
                          type="button"
                          aria-current={
                            section.id === state.location.section
                              ? "page"
                              : undefined
                          }
                          className="min-h-control-md rounded-md border-l-2 border-transparent px-2 py-2 text-left text-sm break-words outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring aria-[current=page]:border-primary aria-[current=page]:bg-secondary aria-[current=page]:font-semibold aria-[current=page]:text-foreground"
                          onClick={() =>
                            navigation.select({ section: section.id })
                          }
                        >
                          {section.label}
                        </button>
                      ))}
                  </div>
                ),
            )}
          </nav>
          <Field className="hidden settings-narrow:grid">
            <FieldLabel htmlFor={`${id}-section`}>
              {t("desktop.settings.section")}
            </FieldLabel>
            <NativeSelect
              id={`${id}-section`}
              value={state.location.section}
              onChange={(event) => {
                const section = sections.find(
                  (section) => section.id === event.target.value,
                );
                if (section)
                  navigation.select(
                    { section: section.id },
                    { takeFocus: false },
                  );
              }}
            >
              {groups.map(
                (group) =>
                  sections.some((section) => section.group === group.id) && (
                    <optgroup key={group.id} label={group.label}>
                      {sections
                        .filter((section) => section.group === group.id)
                        .map((section) => (
                          <option key={section.id} value={section.id}>
                            {section.label}
                          </option>
                        ))}
                    </optgroup>
                  ),
              )}
            </NativeSelect>
          </Field>
        </>
      )}
    </aside>
  );
}
