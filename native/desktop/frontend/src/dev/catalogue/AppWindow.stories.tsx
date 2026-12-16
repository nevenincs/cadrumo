import type { Meta, StoryObj } from "@storybook/react-vite";
import { useMemo } from "react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { App } from "@/App";
import { findScenario } from "@/dev/scenarios";
import { scenarioHost } from "@/dev/scenarioHost";
import { translator } from "@/shell/strings";

// The production window on the development harness's made-up host, built as
// src/dev/main.tsx builds it. All values are synthetic fixture data; nothing
// reaches a backend.

// The language toolbar's choice.
function localeOf(globals: { locale?: unknown }) {
  return typeof globals.locale === "string" ? globals.locale : "en";
}

// main.tsx's DEFAULT_LATENCY_MS, which that entry module does not export.
const DEFAULT_LATENCY_MS = 600;

type Args = {
  /** The harness scenario the host plays. */
  scenario: string;
  /** Why the host reloaded the window, if it did. */
  recovery?: "reloaded" | "failed" | null;
  /** The host has a native window port, so F11 is the window's full
   * screen rather than the browser's. */
  nativeWindow?: boolean;
};

function Window({
  scenario,
  recovery = null,
  nativeWindow = false,
  language,
}: Args & { language: string }) {
  const host = useMemo(
    () =>
      scenarioHost(findScenario(scenario), {
        docs: null,
        language,
        latencyMs: DEFAULT_LATENCY_MS,
        webviewRecovery: recovery,
        window: nativeWindow,
      }),
    [scenario, recovery, nativeWindow, language],
  );
  return <App host={host} />;
}

// App reopens on the page saved in localStorage, which all stories share: a
// kept page would replace Home and make a play's rail click close its page.
function clearSavedShellState() {
  for (const key of Object.keys(localStorage))
    if (key.startsWith("cadrumo-shell-")) localStorage.removeItem(key);
  return {};
}

const meta = {
  title: "App/Window",
  parameters: { fill: true, layout: "fullscreen" },
  loaders: [
    clearSavedShellState,
    ({ globals }) => {
      t = translator(localeOf(globals));
      return {};
    },
  ],
  args: { scenario: "censo-ready" },
  render: (args, { globals }) => {
    const language = localeOf(globals);
    return <Window key={language} {...args} language={language} />;
  },
} satisfies Meta<Args>;

export default meta;
type Story = StoryObj<typeof meta>;

// The plays find the window's controls by name, in the toolbar's language.
let t = translator("en");

/** Opens a page by its button in the left rail. */
function openPage(labelKey: string): NonNullable<Story["play"]> {
  return async ({ canvasElement }) => {
    const rail = await within(canvasElement).findByRole("navigation", {
      name: t("desktop.rail.label"),
    });
    const button = await within(rail).findByRole("button", {
      name: t(labelKey),
    });
    await waitFor(() =>
      expect(button).not.toHaveAttribute("aria-disabled", "true"),
    );
    await userEvent.click(button);
  };
}

/** The window as it opens. */
export const Home: Story = {};

export const Profile: Story = {
  play: openPage("desktop.profile.title"),
};

export const Declarations: Story = {
  play: openPage("workspace.declarations.destination.overview"),
};

export const Ledger: Story = {
  play: openPage("desktop.ledger.title"),
};

/** The rail's Messages button: Home's AEAT sync tab, with the captured
 * notifications listed first. Its name carries the unread count. */
export const Messages: Story = {
  play: async ({ canvasElement }) => {
    const rail = await within(canvasElement).findByRole("navigation", {
      name: t("desktop.rail.label"),
    });
    const button = await within(rail).findByRole("button", {
      name: new RegExp(`^${t("desktop.rail.messages")}`),
    });
    await waitFor(() =>
      expect(button).not.toHaveAttribute("aria-disabled", "true"),
    );
    await userEvent.click(button);
    await within(canvasElement).findByText(
      "Requerimiento de información sobre el modelo 303",
    );
  },
};

/** Opens Home's AEAT sync tab by the rail's Messages button and the AEAT
 * sync panel by its Get button; returns the panel's confirming button. */
async function openAeatSyncPanel(canvasElement: HTMLElement) {
  const canvas = within(canvasElement);
  const rail = await canvas.findByRole("navigation", {
    name: t("desktop.rail.label"),
  });
  const messages = await within(rail).findByRole("button", {
    name: new RegExp(`^${t("desktop.rail.messages")}`),
  });
  await waitFor(() =>
    expect(messages).not.toHaveAttribute("aria-disabled", "true"),
  );
  await userEvent.click(messages);
  const get = await canvas.findByRole("button", {
    name: t("desktop.aeat_sync.get"),
  });
  await waitFor(() => expect(get).toBeEnabled());
  await userEvent.click(get);
  // The panel is an in-page floater; its submit is the confirming press.
  return waitFor(() => {
    const found = canvasElement.ownerDocument.querySelector<HTMLButtonElement>(
      "button.aeat-sync-confirm",
    );
    expect(found).not.toBeNull();
    return found!;
  });
}

/** Gets the data the panel chose and asks for the census review from the
 * run's results. */
async function reviewCensusFromResults(canvasElement: HTMLElement) {
  const confirm = await openAeatSyncPanel(canvasElement);
  await waitFor(() => expect(confirm).toBeEnabled());
  await userEvent.click(confirm);
  const results = await within(canvasElement).findByTestId(
    "aeat-sync-results",
    {},
    { timeout: 10000 },
  );
  const census = results.querySelector<HTMLElement>('[data-area="census"]');
  await expect(census).not.toBeNull();
  await userEvent.click(
    await within(census!).findByRole("button", {
      name: t("desktop.aeat_sync.results.census_review"),
    }),
  );
}

/** Getting data from the AEAT with the census asked: the run's census item
 * ends in "census review", and its button takes over that pull on the
 * profile page and opens the review of the proposed values. */
export const CensusReviewFromAeatSync: Story = {
  name: "Census review from AEAT sync",
  play: async ({ canvasElement }) => {
    await reviewCensusFromResults(canvasElement);
    const review = await within(canvasElement.ownerDocument.body).findByRole(
      "dialog",
      { name: t("desktop.profile.censo.review_title") },
      { timeout: 5000 },
    );
    await within(review).findByText("1234567UF7613S0001AB");
    await expect(
      within(review).getByRole("button", {
        name: t("desktop.profile.censo.apply"),
      }),
    ).toBeEnabled();
    await expect(
      within(review).getByRole("button", {
        name: t("desktop.profile.censo.reject"),
      }),
    ).toBeEnabled();
  },
};

/** The window before anybody signs in. */
export const SignedOut: Story = {
  name: "Signed out",
  args: { scenario: "signed-out" },
};

/** Opens the title bar's status chip. */
const openStatus: NonNullable<Story["play"]> = async ({ canvasElement }) => {
  const titlebar = await within(canvasElement).findByRole("banner", {
    name: t("desktop.titlebar.label"),
  });
  const chip = await waitFor(() => {
    const found = titlebar.querySelector<HTMLElement>(".window-status-chip");
    if (!found) throw new Error("no status chip yet");
    return found;
  });
  await userEvent.click(chip);
};

/** The session is suspended and waits for the saved sign-in: the title
 * bar's status chip says so, its panel open, and nothing is drawn over the
 * page. */
export const Reconnecting: Story = {
  args: { scenario: "reconnecting" },
  play: openStatus,
};

/** The saved sign-in could not bring the session back: the password form
 * opens, and the chip's panel keeps the way back to it once put aside. */
export const ReconnectingPasswordNeeded: Story = {
  name: "Reconnecting, password needed",
  args: { scenario: "reconnecting-password" },
};

/** The host reloaded the window and it came back: the chip's panel says so
 * until it is dismissed. */
export const WindowRecovered: Story = {
  name: "Window recovered",
  args: { recovery: "reloaded" },
  play: openStatus,
};

/** The window stopped again soon after a reload: Cadrumo needs a restart. */
export const WindowFailed: Story = {
  name: "Window failed",
  args: { recovery: "failed" },
};

/** In full screen the title bar is gone: the rail keeps the status chip's
 * place, above its bottom group, and no rail button moves for it. */
export const WindowFailedFullScreen: Story = {
  name: "Window failed, full screen",
  args: { recovery: "failed", nativeWindow: true },
  play: async ({ canvasElement }) => {
    const rail = await within(canvasElement).findByRole("navigation", {
      name: t("desktop.rail.label"),
    });
    const home = await within(rail).findByRole("button", {
      name: new RegExp(`^${t("desktop.home.title")}`),
    });
    await waitFor(() =>
      expect(home).not.toHaveAttribute("aria-disabled", "true"),
    );
    // F11 waits for the window's shortcuts, which arrive after the rail:
    // it is pressed again only while the window is not yet in full screen.
    await waitFor(
      () => {
        if (canvasElement.querySelector(".rail .window-status-chip")) return;
        home.focus();
        home.dispatchEvent(
          new KeyboardEvent("keydown", {
            key: "F11",
            code: "F11",
            bubbles: true,
            cancelable: true,
          }),
        );
        throw new Error("not in full screen yet");
      },
      { timeout: 10000, interval: 500 },
    );
  },
};

/** The census review asked for while the run's census pull is still
 * reading: the profile's band follows that pull, and the review opens by
 * itself once the pull reaches it. No second pull begins. */
export const CensusReviewOpensWhenReady: Story = {
  name: "Census review opens when the pull reaches it",
  args: { scenario: "aeat-sync-census-running" },
  play: async ({ canvasElement }) => {
    await reviewCensusFromResults(canvasElement);
    const body = within(canvasElement.ownerDocument.body);
    // The profile page has taken the run's pull over, which still reads.
    await waitFor(() => expect(window.__scenarioCenso!.starts()).toBe(1), {
      timeout: 5000,
    });
    await expect(
      body.queryByRole("dialog", {
        name: t("desktop.profile.censo.review_title"),
      }),
    ).toBeNull();
    // The host's pull goes on and reaches its review.
    window.__scenarioCenso!.reachReview();
    await body.findByRole(
      "dialog",
      { name: t("desktop.profile.censo.review_title") },
      { timeout: 5000 },
    );
    await expect(window.__scenarioCenso!.pulls()).toBe(1);
  },
};

/** The census its readiness check refuses (a NIE profile without its
 * support number): the AEAT sync panel leaves it unchosen, says what it
 * still needs in its footer, and gets nothing until another area is
 * chosen, so no census pull begins. */
export const CensusRefusedInAeatSync: Story = {
  name: "Census refused by its readiness check",
  args: { scenario: "censo-nie" },
  play: async ({ canvasElement }) => {
    const confirm = await openAeatSyncPanel(canvasElement);
    const panel = within(canvasElement.ownerDocument.body).getByRole("dialog", {
      name: t("desktop.aeat_sync.get_from"),
    });
    const census = await within(panel).findByRole("button", {
      name: t("desktop.aeat_sync.area.census.name"),
    });
    await waitFor(() => expect(census).toBeDisabled());
    await expect(census).toHaveAttribute("aria-pressed", "false");
    await within(panel).findByText(
      new RegExp(t("auth.sync.requirement.nie_support_required")),
    );
    await expect(confirm).toBeEnabled();
    await expect(window.__scenarioCenso!.starts()).toBe(0);
  },
};
