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

const LANGUAGE = "en";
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

function Window({ scenario, recovery = null, nativeWindow = false }: Args) {
  const host = useMemo(
    () =>
      scenarioHost(findScenario(scenario), {
        docs: null,
        language: LANGUAGE,
        latencyMs: DEFAULT_LATENCY_MS,
        webviewRecovery: recovery,
        window: nativeWindow,
      }),
    [scenario, recovery, nativeWindow],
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
  loaders: [clearSavedShellState],
  args: { scenario: "censo-ready" },
  render: (args) => <Window {...args} />,
} satisfies Meta<Args>;

export default meta;
type Story = StoryObj<typeof meta>;

const t = translator(LANGUAGE);

/** Opens a page by its button in the left rail. */
function openPage(label: string): NonNullable<Story["play"]> {
  return async ({ canvasElement }) => {
    const rail = await within(canvasElement).findByRole("navigation", {
      name: t("desktop.rail.label"),
    });
    const button = await within(rail).findByRole("button", { name: label });
    await waitFor(() =>
      expect(button).not.toHaveAttribute("aria-disabled", "true"),
    );
    await userEvent.click(button);
  };
}

/** The window as it opens. */
export const Home: Story = {};

export const Profile: Story = {
  play: openPage(t("desktop.profile.title")),
};

export const Declarations: Story = {
  play: openPage(t("workspace.declarations.destination.overview")),
};

export const Ledger: Story = {
  play: openPage(t("desktop.ledger.title")),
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

/** Getting data from the AEAT with the census asked: the run's census item
 * ends in "census review", and its button takes over that pull on the
 * profile page and opens the review of the proposed values. */
export const CensusReviewFromAeatSync: Story = {
  name: "Census review from AEAT sync",
  play: async ({ canvasElement }) => {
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
    const confirm = await waitFor(() => {
      const found =
        canvasElement.ownerDocument.querySelector<HTMLButtonElement>(
          "button.aeat-sync-confirm",
        );
      expect(found).not.toBeNull();
      return found!;
    });
    await waitFor(() => expect(confirm).toBeEnabled());
    await userEvent.click(confirm);
    const results = await canvas.findByTestId(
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
