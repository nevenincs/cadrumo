import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { DEFAULT_LAYOUT, loadState } from "../../src/shell/layout.ts";

// What a launch restores of the saved arrangement: the TUI's workspace opens
// only when the person asks for it in the window, so a saved open or
// maximized workspace starts closed; the rest of the arrangement is kept.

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

const saved = (layout: Record<string, unknown>) =>
  storage.setItem(STORE, JSON.stringify({ prefs: {}, layout }));

beforeEach(() => storage.clear());

test("a first launch starts with the workspace closed", () => {
  const { layout } = loadState();
  assert.equal(DEFAULT_LAYOUT.tuiShown, false);
  assert.equal(layout.tuiShown, false);
  assert.equal(layout.maximized, null);
});

test("a workspace saved open starts closed", () => {
  saved({ tuiShown: true, docsShown: true, page: "ledger" });
  const { layout } = loadState();
  assert.equal(layout.tuiShown, false);
  // The rest of the arrangement is the person's and is restored.
  assert.equal(layout.docsShown, true);
  assert.equal(layout.page, "ledger");
});

test("a workspace saved maximized starts closed and nothing maximized", () => {
  saved({ tuiShown: true, maximized: "tui" });
  const { layout } = loadState();
  assert.equal(layout.tuiShown, false);
  assert.equal(layout.maximized, null);
});

test("another maximized area is still restored", () => {
  saved({ maximized: "panel", panelOpen: true });
  const { layout } = loadState();
  assert.equal(layout.maximized, "panel");
  assert.equal(layout.panelOpen, true);
  assert.equal(layout.tuiShown, false);
});

test("the workspace's place in the dock is kept for when it is opened", () => {
  const docking = {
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
  };
  saved({ tuiShown: true, docking });
  const { layout } = loadState();
  assert.equal(layout.tuiShown, false);
  assert.ok(layout.docking !== null);
  assert.deepEqual(layout.docking.root, docking.root);
});
