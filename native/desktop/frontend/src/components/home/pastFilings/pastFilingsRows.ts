import type { FiledMatch, FiledRow } from "../../../shell/aeatSyncResults";
import type { ModeloDeclarationListRowV1 as Row } from "../../../shell/modeloContract/modeloDeclarations";

// Which declarations the past filings browser lists, and how it groups and
// filters them. The read model decides each row's group and AEAT state; this
// only picks the rows already said to be filed, here or at the AEAT.

/** What the AEAT is seen to hold of a return once it was submitted. */
const SEEN_AT_AEAT = new Set<Row["aeat_submission_state"]>([
  "submitted_observed",
  "accepted",
  "justificante_verified",
]);

/** A row the read model says was filed: recorded as filed here, held by the
 * AEAT with no local work, or seen submitted at the AEAT. */
export const isPastFiling = (row: Row): boolean =>
  row.group === "recorded" ||
  row.group === "aeat_unlinked" ||
  SEEN_AT_AEAT.has(row.aeat_submission_state);

/** The filters the person chose: one year and one modelo, or every one. */
export type PastFilingsFilter = { year: number | null; modelo: string | null };

export const NO_FILTER: PastFilingsFilter = { year: null, modelo: null };

export const matchesFilter = (row: Row, filter: PastFilingsFilter) =>
  (filter.year === null || row.filing_year === filter.year) &&
  (filter.modelo === null || row.modelo === filter.modelo);

/** Each value with how many filed rows carry it, in the order a list shows
 * them: years latest first, modelos by number. */
export function tally<V extends string | number>(
  rows: readonly Row[],
  value: (row: Row) => V | null,
  order: (a: V, b: V) => number,
): { value: V; count: number }[] {
  const counts = new Map<V, number>();
  for (const row of rows) {
    const held = value(row);
    if (held !== null) counts.set(held, (counts.get(held) ?? 0) + 1);
  }
  return [...counts]
    .map(([held, count]) => ({ value: held, count }))
    .sort((a, b) => order(a.value, b.value));
}

/** Filed rows by filing year, latest first; a row without a year last. Within
 * a year the read model's own order is kept. */
export function byYear(rows: readonly Row[]): [number | null, Row[]][] {
  const years = new Map<number | null, Row[]>();
  for (const row of rows)
    years.set(row.filing_year, [...(years.get(row.filing_year) ?? []), row]);
  return [...years].sort(([a], [b]) =>
    a === null ? 1 : b === null ? -1 : b - a,
  );
}

/** An annual declaration's period as the AEAT results name it: none. */
const ANNUAL_PERIODS = new Set(["0A"]);

/** What the AEAT sync results say of this declaration against the profile's
 * records, when they hold it. */
export function filedMatch(
  row: Row,
  filed: readonly FiledRow[] | null | undefined,
): FiledRow | null {
  if (!filed || row.filing_year === null) return null;
  const period =
    row.period_code === null || ANNUAL_PERIODS.has(row.period_code)
      ? null
      : row.period_code;
  return (
    filed.find(
      (entry) =>
        entry.form === row.modelo &&
        entry.year === row.filing_year &&
        entry.period === period,
    ) ?? null
  );
}

/** The glyph and tone a match against the AEAT wears. */
export const MATCH_MARK: Record<
  FiledMatch,
  { icon: "check" | "alert" | "office" | "pending"; tone: string }
> = {
  matched: { icon: "check", tone: "text-success" },
  differing: { icon: "alert", tone: "text-warning" },
  aeat_only: { icon: "office", tone: "text-warning" },
  local_only: { icon: "pending", tone: "text-muted-foreground" },
};
