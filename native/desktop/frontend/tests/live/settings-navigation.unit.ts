import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import {
  createSettingsNavigation,
  type SettingsGuard,
  type SettingsSearchSource,
} from "../../src/shell/settingsNavigation.ts";

let focused: string[];
const element = (id: string) => ({
  isConnected: true,
  dataset: {},
  ownerDocument: { defaultView: { focus() {} } },
  getClientRects: () => [{}],
  scrollIntoView() {},
  focus() {
    focused.push(id);
  },
  querySelectorAll: () => [],
});
beforeEach(() => {
  focused = [];
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    value: {
      activeElement: element("invoker"),
      querySelector: () => element("rail"),
      createElement: (id: string) => element(id),
    },
  });
});
const source = (
  reader: string | null,
  label = "Public action",
): SettingsSearchSource => ({
  owner: "agent-providers",
  reader,
  state: "ready",
  items: [
    {
      id: "agent-provider:lane:edit",
      section: "agent",
      label,
      context: [],
      aliases: [],
      order: 0,
    },
  ],
});

test("general entries are idempotent and a fresh visit clears local navigation", () => {
  const nav = createSettingsNavigation("reader-a");
  assert.equal(nav.open(), true);
  nav.setQuery("provider");
  nav.select({ section: "agent", item: "agent-provider:lane:edit" });
  const visit = nav.getSnapshot().visit;
  nav.open();
  assert.equal(nav.getSnapshot().isOpen, true);
  assert.equal(nav.getSnapshot().visit, visit);
  assert.equal(nav.getSnapshot().location.section, "appearance");
  assert.equal(nav.getSnapshot().query, "");
  nav.close();
  nav.open();
  assert.equal(nav.getSnapshot().visit, visit + 1);
});

test("every exit and reactivation consults the current synchronous guard", () => {
  const nav = createSettingsNavigation(null);
  nav.open({ section: "data-management" });
  const live: { current: SettingsGuard } = { current: () => false };
  const remove = nav.registerGuard("installation", live);
  let handedOff = false;
  assert.equal(nav.close(), false);
  assert.equal(nav.select({ section: "appearance" }), false);
  assert.equal(nav.open(), false);
  assert.equal(
    nav.handoff(() => {
      handedOff = true;
    }),
    false,
  );
  assert.equal(nav.getSnapshot().location.section, "data-management");
  assert.equal(nav.getSnapshot().isOpen, true);
  assert.equal(handedOff, false);
  live.current = () => true;
  assert.equal(nav.close(), true);
  remove();
});

test("old cleanup cannot remove a newer registration of the same guard or source", () => {
  const nav = createSettingsNavigation("reader-a");
  const live: { current: SettingsGuard } = { current: () => false };
  const oldGuard = nav.registerGuard("installation", live);
  nav.registerGuard("installation", live);
  oldGuard();
  assert.equal(nav.open(), false);
  const publicSource = source("reader-a");
  const oldSource = nav.registerSource(publicSource);
  nav.registerSource(publicSource);
  oldSource();
  assert.deepEqual(nav.getSnapshot().sources, [publicSource]);
});

test("reader replacement synchronously removes privileged sources and rejects late publication", () => {
  const nav = createSettingsNavigation("reader-a");
  nav.open({ section: "agent", item: "agent-provider:lane:edit" });
  const machine = { ...source(null), owner: "machine-setup" };
  nav.registerSource(machine);
  const cleanup = nav.registerSource(source("reader-a"));
  nav.setReader("reader-b");
  assert.deepEqual(nav.getSnapshot().sources, [machine]);
  assert.equal(nav.getSnapshot().location.section, "appearance");
  nav.registerSource(source("reader-a", "Late private row"));
  const current = source("reader-b", "Current public row");
  nav.registerSource(current);
  cleanup();
  assert.deepEqual(nav.getSnapshot().sources, [machine, current]);
});

test("signing out and in again keeps the agent's section, less its private row", () => {
  const nav = createSettingsNavigation("reader-a");
  nav.open({ section: "agent", item: "agent-provider:lane:edit" });
  const mount = {
    node: document.createElement("mount"),
    heading: document.createElement("heading"),
  };
  nav.registerMount("agent", mount);
  nav.registerSource(source("reader-a"));
  const request = nav.getSnapshot().request;
  nav.setReader(null);
  assert.deepEqual(nav.getSnapshot().location, { section: "agent" });
  assert.deepEqual(nav.getSnapshot().sources, []);
  nav.setReader("reader-a");
  assert.deepEqual(nav.getSnapshot().location, { section: "agent" });
  // The section on screen never left, so its place for the agent stays.
  assert.equal(nav.getSnapshot().mounts.agent, mount);
  assert.equal(nav.getSnapshot().request, request);
});

test("reader loss retains a machine installation visit and its query", () => {
  const nav = createSettingsNavigation("reader-a");
  nav.open({ section: "data-management", item: "installation:repair" });
  nav.setQuery("repair");
  const request = nav.getSnapshot().request;
  nav.setReader(null);
  assert.equal(nav.getSnapshot().isOpen, true);
  assert.equal(nav.getSnapshot().request, request);
  assert.deepEqual(nav.getSnapshot().location, {
    section: "data-management",
    item: "installation:repair",
  });
  assert.equal(nav.getSnapshot().query, "repair");
});

test("close restores the actual first invoker after repeated open, once", async () => {
  const nav = createSettingsNavigation(null);
  nav.open();
  nav.open({
    section: "appearance",
    opener: document.createElement("different"),
  });
  focused = [];
  nav.close();
  nav.finishClose();
  nav.finishClose();
  await Promise.resolve();
  assert.deepEqual(focused, ["invoker"]);
});

test("close uses the rail when its invoking element disappeared", async () => {
  const nav = createSettingsNavigation(null);
  nav.open({ section: "appearance", opener: null });
  nav.close();
  nav.finishClose();
  await Promise.resolve();
  assert.deepEqual(focused, ["rail"]);
});

test("close falls back to the rail when the invoking control is still connected but hidden", async () => {
  const nav = createSettingsNavigation(null);
  const hidden = document.createElement("hidden-invoker");
  Object.defineProperty(hidden, "getClientRects", { value: () => [] });
  nav.open({ section: "appearance", opener: hidden });
  nav.close();
  nav.finishClose();
  await Promise.resolve();
  assert.deepEqual(focused, ["rail"]);
});

test("intentional handoff waits for primitive focus cleanup and does not restore Settings focus", async () => {
  const nav = createSettingsNavigation(null);
  nav.open();
  let destination = 0;
  nav.close();
  nav.handoff(() => {
    destination++;
  });
  assert.equal(destination, 0);
  nav.finishClose();
  nav.finishClose();
  await Promise.resolve();
  assert.equal(destination, 1);
  assert.deepEqual(focused, []);
});

test("late reveals cannot focus an old reader or replaced request", async () => {
  const nav = createSettingsNavigation("reader-a");
  nav.open({ section: "agent" });
  const mount = {
    node: document.createElement("mount"),
    heading: document.createElement("heading"),
  };
  nav.registerMount("agent", mount);
  let resolveTarget: ((target: HTMLElement) => void) | undefined;
  nav.registerReveal(
    "agent",
    "reader-a",
    () =>
      new Promise<HTMLElement>((resolve) => {
        resolveTarget = resolve;
      }),
  );
  nav.select({ section: "agent", item: "agent-provider:lane:edit" });
  nav.setReader("reader-b");
  assert.ok(resolveTarget);
  resolveTarget(document.createElement("old-secret-row"));
  await Promise.resolve();
  assert.deepEqual(focused, []);
  assert.equal(nav.getSnapshot().mounts.agent, undefined);
});

test("dynamic mounts and reveal endpoints tolerate stale cleanup and reveal without executing actions", async () => {
  const nav = createSettingsNavigation("reader-a");
  nav.open({ section: "agent" });
  const mount = {
    node: document.createElement("mount"),
    heading: document.createElement("heading"),
  };
  const oldMount = nav.registerMount("agent", mount);
  nav.registerMount("agent", mount);
  oldMount();
  const oldReveal = nav.registerReveal("agent", "reader-a", () =>
    document.createElement("old"),
  );
  nav.registerReveal("agent", "reader-a", () =>
    document.createElement("current"),
  );
  oldReveal();
  nav.select({ section: "agent", item: "agent-provider:lane:remove" });
  await Promise.resolve();
  assert.equal(nav.getSnapshot().mounts.agent, mount);
  assert.deepEqual(focused, ["current"]);
});

test("an unregistered reveal cannot focus its still-connected former row", async () => {
  const nav = createSettingsNavigation("reader-a");
  nav.open({ section: "agent" });
  nav.registerMount("agent", {
    node: document.createElement("mount"),
    heading: document.createElement("heading"),
  });
  let resolveTarget: ((target: HTMLElement) => void) | undefined;
  const remove = nav.registerReveal(
    "agent",
    "reader-a",
    () =>
      new Promise<HTMLElement>((resolve) => {
        resolveTarget = resolve;
      }),
  );
  nav.select({ section: "agent", item: "agent-provider:lane:edit" });
  remove();
  assert.ok(resolveTarget);
  resolveTarget(document.createElement("retired-row"));
  await Promise.resolve();
  assert.deepEqual(focused, []);
});

test("a failed or vanished row reveals the surviving section heading", async () => {
  const nav = createSettingsNavigation("reader-a");
  nav.open({ section: "agent" });
  nav.registerMount("agent", {
    node: document.createElement("mount"),
    heading: document.createElement("heading"),
  });
  nav.registerReveal("agent", "reader-a", () =>
    Promise.reject(new Error("row retired")),
  );
  nav.select({ section: "agent", item: "agent-provider:lane:edit" });
  await Promise.resolve();
  assert.deepEqual(focused, ["heading"]);
});
