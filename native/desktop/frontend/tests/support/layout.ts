import type { Page } from "@playwright/test";
import type { Layout, Prefs } from "../../src/shell/layout";

/** Raw persisted input also permits obsolete keys to exercise loading old state. */
type Seed = {
  prefs?: Partial<Prefs> & Record<string, unknown>;
  layout?: Partial<Layout> | Record<string, unknown>;
};

/** The documentation shown, with no agent column. */
export const DOCS_FIRST: Seed = {
  layout: { agentShown: false, docsShown: true, page: "docs" },
};

/**
 * Stores a layout before the window first loads, as a person who arranged it
 * would have left it. Registered after a spec's own clearing of storage, it
 * runs after it; a reload inside the test keeps what the test has changed.
 */
export async function seedLayout(target: Page, seed: Seed = DOCS_FIRST) {
  await target.addInitScript((stored) => {
    if (sessionStorage.getItem("layout-seeded")) return;
    localStorage.setItem("cadrumo-shell-layout", JSON.stringify(stored));
    sessionStorage.setItem("layout-seeded", "1");
  }, seed);
}

/**
 * Gives the documentation pane the width it has beside another pane: the agent
 * column takes the room the documentation's neighbour would. The stored layout
 * is changed and the window loaded again, so the page draws at that width from
 * the start; maximized, the page still has the whole window.
 */
export async function paneWidth(target: Page) {
  await target.evaluate((share) => {
    const stored = JSON.parse(
      localStorage.getItem("cadrumo-shell-layout") ?? "{}",
    ) as { layout?: Record<string, unknown> };
    localStorage.setItem(
      "cadrumo-shell-layout",
      JSON.stringify({
        ...stored,
        layout: {
          ...stored.layout,
          agentShown: true,
          agentRatio: share,
          docking: null,
        },
      }),
    );
    // The window saves its own arrangement as it unloads; this page keeps
    // the one just stored instead.
    Storage.prototype.setItem = () => undefined;
  }, AGENT_SHARE);
  await target.reload();
}

// The agent's share that leaves the documentation what it had beside another
// pane: 56 percent of what the default agent column leaves.
const AGENT_SHARE = 1 - 0.76 * 0.56;
