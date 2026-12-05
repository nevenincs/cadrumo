import assert from "node:assert/strict";
import { test } from "node:test";
import {
  normalizeSettingsText,
  searchSettings,
  settingsHighlights,
} from "../../src/shell/settingsSearch.ts";
import type { SettingsSearchItem } from "../../src/shell/settingsNavigation.ts";

const items = [
  {
    section: "appearance",
    id: "app-text-size",
    label: "Tamaño del texto de la aplicación",
    context: ["Apariencia"],
    aliases: ["fuente letra"],
    order: 0,
  },
  {
    section: "appearance",
    id: "terminal-text-size",
    label: "Tamaño del texto del terminal",
    context: ["Terminales"],
    aliases: ["consola"],
    order: 1,
  },
  {
    section: "data-management",
    id: "install",
    label: "Instalación",
    context: ["Avanzado"],
    aliases: [],
    order: 2,
  },
] as const satisfies readonly SettingsSearchItem[];

test("folds accents, canonical Unicode, case and whitespace without changing labels", () => {
  assert.equal(
    normalizeSettingsText("  TA\u0301MANO\t TERMINAL \n"),
    "tamano terminal",
  );
  assert.equal(normalizeSettingsText("ŐRŰLT"), "orult");
  assert.deepEqual(
    searchSettings(items, "  tamano  TERMINAL ").map((item) => item.id),
    ["terminal-text-size"],
  );
  assert.equal(searchSettings(items, "instalacion")[0]?.label, "Instalación");
});

test("every token must match across labels, context and public aliases", () => {
  assert.deepEqual(
    searchSettings(items, "tamano consola").map((item) => item.id),
    ["terminal-text-size"],
  );
  assert.deepEqual(
    searchSettings(items, "instalacion avanzado").map((item) => item.id),
    ["install"],
  );
  assert.deepEqual(searchSettings(items, "tamano desconocido"), []);
  assert.deepEqual(searchSettings(items, " \t "), []);
});

test("ranks label prefixes before substrings before context with stable screen order", () => {
  const ranked: SettingsSearchItem[] = [
    {
      ...items[0],
      id: "context",
      label: "Appearance",
      context: ["Font"],
      order: 0,
    },
    { ...items[0], id: "substring", label: "App font", context: [], order: 1 },
    { ...items[0], id: "prefix", label: "Font family", context: [], order: 2 },
    { ...items[0], id: "tie", label: "Font size", context: [], order: 3 },
  ];
  assert.deepEqual(
    searchSettings(ranked, "font").map((item) => item.id),
    ["prefix", "tie", "substring", "context"],
  );
  assert.deepEqual(
    searchSettings(ranked, "font").map((item) => item.id),
    ["prefix", "tie", "substring", "context"],
  );
});

test("highlights original accented characters and repeated matches", () => {
  assert.deepEqual(settingsHighlights("Instalación", "instalacion"), [
    { text: "Instalación", match: true },
  ]);
  assert.deepEqual(settingsHighlights("ő és ő", "o"), [
    { text: "ő", match: true },
    { text: " és ", match: false },
    { text: "ő", match: true },
  ]);
  assert.deepEqual(settingsHighlights("Cafe\u0301", "cafe"), [
    { text: "Cafe\u0301", match: true },
  ]);
  assert.equal(
    settingsHighlights("Tamaño del terminal", "tamano terminal")
      .map((part) => part.text)
      .join(""),
    "Tamaño del terminal",
  );
  assert.deepEqual(settingsHighlights("Idioma", "missing"), [
    { text: "Idioma", match: false },
  ]);
});

test("search is pure and can accept only already-published owner items", () => {
  const frozen = items.map((item) =>
    Object.freeze({
      ...item,
      context: Object.freeze([...item.context]),
      aliases: Object.freeze([...item.aliases]),
    }),
  );
  assert.equal(
    searchSettings(Object.freeze(frozen), "terminal")[0]?.id,
    "terminal-text-size",
  );
  assert.deepEqual(
    frozen.map((item) => item.id),
    items.map((item) => item.id),
  );
});

test("rank ties follow section order before independent owner item order", () => {
  const acrossSections: SettingsSearchItem[] = [
    { ...items[0], section: "agent", id: "agent", label: "Font", order: 0 },
    { ...items[0], section: "appearance", id: "app", label: "Font", order: 9 },
    {
      ...items[0],
      section: "appearance",
      id: "terminal",
      label: "Font",
      order: 10,
    },
  ];
  assert.deepEqual(
    searchSettings(acrossSections, "font").map((item) => item.id),
    ["app", "terminal", "agent"],
  );
});
