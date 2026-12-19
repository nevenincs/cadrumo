import { cn } from "@/components/ui/cn";
import { useStrings } from "../../../shell/strings";
import type { PastFilingsFilter } from "./pastFilingsRows";

type Choice<V> = { value: V; count: number };

/** One filter as a list of choices, each with how many filed declarations
 * it holds, the one in force marked; the first choice is every one. */
function FilterList<V extends string | number>({
  heading,
  everyLabel,
  every,
  choices,
  current,
  name,
  onChoose,
}: {
  heading: string;
  everyLabel: string;
  every: number;
  choices: Choice<V>[];
  current: V | null;
  name: (value: V) => string;
  onChoose(value: V | null): void;
}) {
  const item = (label: string, count: number, value: V | null) => (
    <li key={value ?? "every"}>
      <button
        type="button"
        aria-current={current === value ? "true" : undefined}
        onClick={() => onChoose(value)}
        className={cn(
          "flex w-full cursor-pointer items-baseline gap-2 rounded-md px-2 py-1 text-left text-sm text-muted-foreground hover:bg-accent hover:text-foreground",
          "aria-[current]:bg-selected aria-[current]:font-medium aria-[current]:text-foreground",
        )}
      >
        <span className="min-w-0 flex-1 truncate">{label}</span>
        <span className="shrink-0 text-xs text-faint tabular-nums">
          {count}
        </span>
      </button>
    </li>
  );
  return (
    <section aria-label={heading} className="flex flex-col gap-1">
      <h3 className="px-2 text-xs font-medium text-faint">{heading}</h3>
      <ul>
        {item(everyLabel, every, null)}
        {choices.map((choice) =>
          item(name(choice.value), choice.count, choice.value),
        )}
      </ul>
    </section>
  );
}

/**
 * The past filings browser's filters: a filing year and a modelo, each
 * chosen from what was filed. Drawn in the page's start pane, or above the
 * list where the page has none.
 */
export function PastFilingsFilters({
  years,
  modelos,
  filter,
  onFilter,
}: {
  /** The years filed in under the modelo chosen, and how many in all. */
  years: { every: number; choices: Choice<number>[] };
  /** The modelos filed in the year chosen, and how many in all. */
  modelos: { every: number; choices: Choice<string>[] };
  filter: PastFilingsFilter;
  onFilter(filter: PastFilingsFilter): void;
}) {
  const t = useStrings();
  return (
    <nav
      aria-label={t("desktop.past_filings.filters")}
      className="past-filings-filters flex flex-col gap-4 p-2"
    >
      <FilterList
        heading={t("desktop.calendar.year")}
        everyLabel={t("desktop.past_filings.all_years")}
        every={years.every}
        choices={years.choices}
        current={filter.year}
        name={String}
        onChoose={(year) => onFilter({ ...filter, year })}
      />
      <FilterList
        heading={t("workspace.declarations.list.column.modelo")}
        everyLabel={t("desktop.past_filings.all_modelos")}
        every={modelos.every}
        choices={modelos.choices}
        current={filter.modelo}
        name={(modelo) => t("desktop.calendar.modelo", { modelo })}
        onChoose={(modelo) => onFilter({ ...filter, modelo })}
      />
    </nav>
  );
}
