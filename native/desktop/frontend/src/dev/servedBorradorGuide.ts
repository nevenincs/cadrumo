// What the backend serves the Renta draft guide, for the fixtures that stand
// in for it: the official Renta page's address, the filing years a draft PDF
// can be imported for, and the application's sentence for a draft printed for
// another taxpayer in each language. They are recorded in the generated
// `borradorGuide.json` by the backend's own functions; nothing here is written
// by hand, and a language the recording does not hold has no sentence.

import served from "@fixtures/desktop-borrador-guide/borradorGuide.json" with { type: "json" };

/** The official Renta page as the AEAT sync status serves it. It is never
 * opened by a fixture. */
export const SERVED_RENTA_PAGE: string = served.borrador_page_url;

/** The filing years a draft import is served for, latest first, as the host
 * offers them. */
export const SERVED_BORRADOR_IMPORT_YEARS: readonly number[] = [
  ...served.borrador_import_years,
].sort((a, b) => b - a);

/** The application's sentence refusing a draft printed for another taxpayer,
 * in `language`; null where the recording holds none. */
export function servedTaxIdMismatch(language: string): string | null {
  const words: Record<string, string> = served.refusal_words;
  return words[language] ?? null;
}
