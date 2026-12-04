import { useId, useRef, useState, type RefObject } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/components/ui/cn";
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
  clearSearch,
}: {
  navigation: Navigation;
  state: SettingsSnapshot;
  sections: readonly SettingsSection[];
  items: readonly SettingsSearchItem[];
  searchRef: RefObject<HTMLInputElement | null>;
  clearSearch: () => void;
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
    clearSearch();
  };
  const optionId = (index: number) => `${id}-result-${index}`;
  const statuses = new Set(state.sources.map((source) => source.state));
  return (
    <aside
      className={cn(
        "flex min-w-0 flex-col gap-3 self-start",
        !state.query &&
          "sticky top-1 settings-narrow:static settings-short:static",
      )}
    >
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
            className="grid gap-1"
          >
            {results.map((item, index) => (
              <Button
                key={`${item.section}:${item.id}:${index}`}
                id={optionId(index)}
                variant="ghost"
                size="sm"
                role="option"
                aria-selected={index === activeIndex}
                className="grid h-auto min-h-control-sm min-w-0 justify-start gap-1 border border-transparent py-2 text-left text-sm text-foreground whitespace-normal wrap-anywhere aria-selected:border-ring aria-selected:bg-selected"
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
              </Button>
            ))}
          </div>
        </>
      ) : (
        <>
          <nav
            aria-label={t("desktop.settings.section")}
            className="grid content-start gap-5 settings-narrow:hidden"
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
                        <Button
                          key={section.id}
                          variant="ghost"
                          aria-current={
                            section.id === state.location.section
                              ? "page"
                              : undefined
                          }
                          className="h-auto min-h-control-md min-w-0 justify-start border-l-(length:--selection-edge) border-transparent py-2 text-left text-foreground whitespace-normal wrap-anywhere aria-[current=page]:border-ring aria-[current=page]:bg-selected aria-[current=page]:font-semibold"
                          onClick={() =>
                            navigation.select({ section: section.id })
                          }
                        >
                          {section.label}
                        </Button>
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
