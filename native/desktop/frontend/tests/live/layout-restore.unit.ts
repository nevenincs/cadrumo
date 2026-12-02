import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { DEFAULT_LAYOUT, loadState } from "../../src/shell/layout.ts";

// What a launch restores of an arrangement a window saved while it still
// embedded the TUI: nothing of the TUI is read back, and the rest of the
// arrangement is kept.

const STORE = "cadrumo-shell-layout";

class MemoryStorage {
  #items = new Map<string, string>();
  getItem(key: string) {
    return this.#items.get(key) ?? null;
  }
  setItem(key: string, value: string) {
    this.#items.set(key, value);
  }
  removeItem(key: string) {
    this.#items.delete(key);
  }
  clear() {
    this.#items.clear();
  }
}

const storage = new MemoryStorage();
Object.defineProperty(globalThis, "localStorage", {
  value: storage,
  configurable: true,
});

const saved = (
  layout: Record<string, unknown>,
  prefs: Record<string, unknown> = {},
) => storage.setItem(STORE, JSON.stringify({ prefs, layout }));

beforeEach(() => storage.clear());

test("a first launch holds nothing of the TUI", () => {
  const { prefs, layout } = loadState();
  assert.equal(Object.hasOwn(layout, "tuiShown"), false);
  assert.equal(Object.hasOwn(layout, "splitRatio"), false);
  assert.equal(Object.hasOwn(prefs, "order"), false);
  assert.equal(Object.hasOwn(prefs, "orientation"), false);
  assert.equal(layout.maximized, DEFAULT_LAYOUT.maximized);
});

test("a saved open TUI is not read back, and the rest of the arrangement is", () => {
  saved({ tuiShown: true, docsShown: true, page: "ledger", splitRatio: 0.3 });
  const { layout } = loadState();
  assert.equal(Object.hasOwn(layout, "tuiShown"), false);
  assert.equal(Object.hasOwn(layout, "splitRatio"), false);
  assert.equal(layout.docsShown, true);
  assert.equal(layout.page, "ledger");
});

test("a saved maximized TUI leaves nothing maximized", () => {
  saved({ tuiShown: true, maximized: "tui" });
  assert.equal(loadState().layout.maximized, null);
});

test("another maximized area is still restored", () => {
  saved({ maximized: "panel", panelOpen: true });
  const { layout } = loadState();
  assert.equal(layout.maximized, "panel");
  assert.equal(layout.panelOpen, true);
});

test("the TUI's split preferences are not read back", () => {
  saved({}, { orientation: "column", order: "tui", appearance: "dark" });
  const { prefs } = loadState();
  assert.equal(Object.hasOwn(prefs, "order"), false);
  assert.equal(Object.hasOwn(prefs, "orientation"), false);
  assert.equal(prefs.appearance, "dark");
});

test("the TUI's place in a saved dock gives its room to what was beside it", () => {
  saved({
    docking: {
      version: 1,
      root: {
        kind: "split",
        axis: "row",
        ratio: 0.5,
        first: { kind: "tabs", tabs: ["tui"], active: "tui" },
        second: { kind: "tabs", tabs: ["docs"], active: "docs" },
      },
      floating: [],
      closed: [],
    },
  });
  const { layout } = loadState();
  assert.ok(layout.docking !== null);
  assert.deepEqual(layout.docking.root, {
    kind: "tabs",
    tabs: ["docs"],
    active: "docs",
  });
});
