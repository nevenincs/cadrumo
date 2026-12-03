import { useEffect } from "react";
import type { Prefs } from "./layout";
import { DARK_TERMINAL, LIGHT_TERMINAL } from "./terminalThemes";

/** The window's colour scheme, following the operating system where
 * the preferences say so, the terminals' theme, and the document's scheme
 * and language as the styles and assistive technology read them. */
export function useWindowAppearance({
  prefersDark,
  prefs,
  locale,
}: {
  prefersDark: boolean;
  prefs: Prefs;
  locale: string;
}) {
  const scheme =
    prefs.appearance === "follow"
      ? prefersDark
        ? "dark"
        : "light"
      : prefs.appearance;
  const terminalTheme =
    prefs.terminals === "dark" || scheme === "dark"
      ? DARK_TERMINAL
      : LIGHT_TERMINAL;

  useEffect(() => {
    document.documentElement.dataset.scheme = scheme;
    document.documentElement.lang = locale;
    document.documentElement.dataset.uiFont = prefs.uiFont;
    document.documentElement.dataset.uiScale = prefs.uiScale;
  }, [scheme, locale, prefs.uiFont, prefs.uiScale]);
  return { scheme, terminalTheme };
}
