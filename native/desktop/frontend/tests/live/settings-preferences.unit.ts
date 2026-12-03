import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import {
  DEFAULT_LAYOUT,
  loadState,
  resetTypography,
  resetWorkspaceLayout,
  saveState,
  type Prefs,
} from "../../src/shell/layout.ts";

let record: string | null = null;
const storage = {
  getItem: () => record,
  setItem: (_key: string, value: string) => {
    record = value;
  },
};
beforeEach(() => {
  record = null;
  Object.defineProperty(globalThis, "localStorage", {
    value: storage,
    configurable: true,
  });
});

test("legacy preferences add typography defaults without replacing valid choices", () => {
  record = JSON.stringify({
    prefs: {
      appearance: "dark",
      terminals: "dark",
      fontSize: "large",
      language: "hu",
    },
  });
  assert.deepEqual(loadState().prefs, {
    appearance: "dark",
    terminals: "dark",
    fontSize: "large",
    uiFont: "default",
    uiScale: "100",
  });
  assert.equal(Object.hasOwn(JSON.parse(record).prefs, "language"), false);
});

test("each typography field validates independently of all other preferences", () => {
  record = JSON.stringify({
    prefs: {
      appearance: "light",
      terminals: "dark",
      fontSize: "small",
      uiFont: "serif",
      uiScale: 125,
    },
  });
  assert.deepEqual(loadState().prefs, {
    appearance: "light",
    terminals: "dark",
    fontSize: "small",
    uiFont: "serif",
    uiScale: "100",
  });
  record = JSON.stringify({
    prefs: {
      appearance: "invalid",
      fontSize: 13,
      uiFont: "downloaded-font",
      uiScale: "112.5",
    },
  });
  assert.deepEqual(loadState().prefs, {
    appearance: "follow",
    terminals: "match",
    fontSize: "medium",
    uiFont: "default",
    uiScale: "112.5",
  });
});

test("every offered family and size survives the real shell serializer", () => {
  for (const uiFont of ["default", "system", "serif", "mono"] as const)
    for (const uiScale of ["100", "112.5", "125", "150"] as const) {
      const prefs: Prefs = {
        appearance: "light",
        terminals: "dark",
        fontSize: "x-large",
        uiFont,
        uiScale,
      };
      saveState(prefs, DEFAULT_LAYOUT);
      assert.deepEqual(loadState().prefs, prefs);
    }
});

test("typography reset changes its two fields only and leaves its input intact", () => {
  const prefs: Prefs = Object.freeze({
    appearance: "dark",
    terminals: "dark",
    fontSize: "large",
    uiFont: "mono",
    uiScale: "150",
  });
  assert.deepEqual(resetTypography(prefs), {
    appearance: "dark",
    terminals: "dark",
    fontSize: "large",
    uiFont: "default",
    uiScale: "100",
  });
  assert.equal(prefs.uiScale, "150");
});

test("workspace reset preserves current work and preferences through persistence", () => {
  const prefs: Prefs = {
    appearance: "dark",
    terminals: "dark",
    fontSize: "large",
    uiFont: "system",
    uiScale: "125",
  };
  const layout = {
    ...DEFAULT_LAYOUT,
    page: "ledger" as const,
    zoom: 1.5,
    logLevel: 3,
    calendarView: "list" as const,
    maximized: "panel" as const,
    agentRatio: 0.6,
    panelRatio: 0.7,
    docsShown: true,
    panelOpen: true,
    tab: "python" as const,
  };
  const reset = resetWorkspaceLayout(layout);
  assert.equal(reset.page, "ledger");
  assert.equal(reset.zoom, 1.5);
  assert.equal(reset.logLevel, 3);
  assert.equal(reset.calendarView, "list");
  assert.equal(reset.profileView, layout.profileView);
  assert.equal(reset.ledgerView, layout.ledgerView);
  assert.equal(reset.maximized, null);
  assert.equal(reset.agentRatio, 0.24);
  assert.equal(reset.panelRatio, 0.3);
  assert.equal(reset.panelOpen, false);
  assert.equal(reset.tab, "console");
  assert.equal(reset.docsShown, false);
  assert.equal(
    resetWorkspaceLayout({ ...layout, page: "docs" }).docsShown,
    true,
  );
  saveState(prefs, reset);
  assert.deepEqual(loadState().prefs, prefs);
});

test("unavailable storage leaves session preferences usable and falls back on next load", () => {
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    get() {
      throw new Error("storage disabled");
    },
  });
  const session: Prefs = {
    appearance: "light",
    terminals: "dark",
    fontSize: "x-large",
    uiFont: "mono",
    uiScale: "150",
  };
  assert.doesNotThrow(() => saveState(session, DEFAULT_LAYOUT));
  assert.equal(session.uiFont, "mono");
  assert.equal(session.uiScale, "150");
  assert.deepEqual(loadState().prefs, {
    appearance: "follow",
    terminals: "match",
    fontSize: "medium",
    uiFont: "default",
    uiScale: "100",
  });
  assert.equal(resetTypography(session).fontSize, "x-large");
});
