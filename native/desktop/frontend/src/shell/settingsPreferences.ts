import type { LanguageControl } from "../components/LanguageSelect";
import type { SettingsSection } from "./SettingsContext";
import type { SettingsSearchItem } from "./settingsNavigation";
import type { Translate } from "./strings";
import { TERMINAL_FONT_SIZES } from "./layout";
import { terminalFontPx } from "./metrics";
import { formatPercent } from "../shared/numbers";

export function preferenceSections(t: Translate): SettingsSection[] {
  return [
    {
      id: "appearance",
      label: t("desktop.settings.section_appearance"),
      group: "preferences",
    },
    {
      id: "language",
      label: t("desktop.settings.section_language"),
      group: "preferences",
    },
    {
      id: "terminals",
      label: t("desktop.settings.section_terminals"),
      group: "preferences",
    },
    {
      id: "workspace",
      label: t("desktop.settings.section_workspace"),
      group: "preferences",
    },
  ];
}

export function preferenceSearchItems(
  t: Translate,
  language: LanguageControl,
  hasAbout: boolean,
): SettingsSearchItem[] {
  const items: SettingsSearchItem[] = [];
  const add = (
    section: SettingsSearchItem["section"],
    id: string,
    label: string,
    aliases: string[] = [],
  ) => {
    const context =
      preferenceSections(t).find((value) => value.id === section)?.label ?? "";
    items.push({
      section,
      id,
      label,
      context: [context],
      aliases,
      order: items.length,
    });
  };
  add("appearance", "theme", t("desktop.settings.theme"));
  for (const [value, key] of [
    ["follow", "desktop.settings.follow_system"],
    ["light", "desktop.settings.light"],
    ["dark", "desktop.settings.dark"],
  ] as const)
    add("appearance", `theme:${value}`, t(key), [t("desktop.settings.theme")]);
  add("appearance", "app-font", t("desktop.settings.app_font"), [
    t("desktop.settings.font_aliases"),
  ]);
  for (const key of [
    "desktop.settings.font_default",
    "desktop.settings.font_system",
    "desktop.settings.font_serif",
    "desktop.settings.font_mono",
  ])
    add("appearance", "app-font", t(key), [t("desktop.settings.app_font")]);
  add("appearance", "app-text-size", t("desktop.settings.app_text_size"), [
    t("desktop.settings.font_aliases"),
  ]);
  for (const scale of [100, 112.5, 125, 150])
    add(
      "appearance",
      "app-text-size",
      formatPercent(t.locale ?? "en", String(scale), {
        unit: "points",
        maxFraction: 1,
      }),
      [t("desktop.settings.app_text_size")],
    );
  add("appearance", "reset-typography", t("desktop.settings.reset_typography"));
  add("language", "language", t("desktop.settings.language"));
  for (const code of language.languages) {
    let name = code;
    try {
      name =
        new Intl.DisplayNames([code], { type: "language" }).of(code) ?? code;
    } catch {
      // Match LanguageSelect's public-code fallback for an unknown host offer.
    }
    add("language", "language", name, [t("desktop.settings.language")]);
  }
  add("terminals", "terminal-colors", t("desktop.settings.terminals"));
  add(
    "terminals",
    "terminal-colors:match",
    t("desktop.settings.match_appearance"),
    [t("desktop.settings.terminals")],
  );
  add("terminals", "terminal-colors:dark", t("desktop.settings.always_dark"), [
    t("desktop.settings.terminals"),
  ]);
  add("terminals", "terminal-text-size", t("desktop.settings.terminal_text"), [
    t("desktop.settings.terminal_aliases"),
  ]);
  for (const step of TERMINAL_FONT_SIZES)
    add(
      "terminals",
      `terminal-text-size:${step}`,
      String(Math.round(terminalFontPx(step))),
      [t("desktop.settings.terminal_text")],
    );
  add("workspace", "reset-layout", t("desktop.settings.reset_layout"));
  if (hasAbout) add("workspace", "about", t("desktop.about.title"));
  return items;
}
