import type { SettingsSearchItem } from "./settingsNavigation.ts";

/** Search consumes public labels only; it performs no owner reads or actions. */
export function normalizeSettingsText(value: string): string {
  return value
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .toLowerCase()
    .replace(/\s+/gu, " ")
    .trim();
}

export function searchSettings(
  items: readonly SettingsSearchItem[],
  query: string,
): SettingsSearchItem[] {
  const tokens = normalizeSettingsText(query).split(" ").filter(Boolean);
  const sections = [
    "appearance",
    "language",
    "workspace",
    "agent",
    "component-setup",
    "data-management",
    "diagnostics",
    "development",
    "danger-zone",
  ];
  if (!tokens.length) return [];
  return items
    .map((item, index) => {
      const label = normalizeSettingsText(item.label);
      const context = normalizeSettingsText(
        [...item.context, ...item.aliases].join(" "),
      );
      if (
        !tokens.every(
          (token) => label.includes(token) || context.includes(token),
        )
      )
        return null;
      const rank = tokens.every((token) => label.startsWith(token))
        ? 0
        : tokens.every((token) => label.includes(token))
          ? 1
          : 2;
      return { item, index, rank };
    })
    .filter((entry) => entry !== null)
    .sort(
      (a, b) =>
        a.rank - b.rank ||
        sections.indexOf(a.item.section) - sections.indexOf(b.item.section) ||
        a.item.order - b.item.order ||
        a.index - b.index,
    )
    .map((entry) => entry.item);
}

/** Map folded matches back to original Unicode characters, including combining marks. */
export function settingsHighlights(
  label: string,
  query: string,
): { text: string; match: boolean }[] {
  const tokens = normalizeSettingsText(query).split(" ").filter(Boolean);
  const characters = Array.from(label);
  const owners: number[] = [];
  let folded = "";
  characters.forEach((character, index) => {
    const part = character
      .normalize("NFD")
      .replace(/\p{M}/gu, "")
      .toLowerCase();
    folded += part;
    for (let offset = 0; offset < part.length; offset++) owners.push(index);
  });
  const marked = new Set<number>();
  for (const token of tokens) {
    let start = folded.indexOf(token);
    while (start >= 0) {
      for (let offset = start; offset < start + token.length; offset++) {
        const owner = owners[offset];
        if (owner !== undefined) marked.add(owner);
      }
      start = folded.indexOf(token, start + 1);
    }
  }
  const parts: { text: string; match: boolean }[] = [];
  characters.forEach((character, index) => {
    const match =
      marked.has(index) ||
      (/\p{M}/u.test(character) && (parts.at(-1)?.match ?? false));
    const previous = parts.at(-1);
    if (previous?.match === match) previous.text += character;
    else parts.push({ text: character, match });
  });
  return parts;
}
