import type { Meta, StoryObj } from "@storybook/react-vite";
import { useCallback, useRef, useState } from "react";
import { expect, within } from "storybook/test";
import { findScenario } from "@/dev/scenarios";
import { scenarioHost } from "@/dev/scenarioHost";
import type { ProfileView } from "../../shell/layout";
import {
  DEFAULT_PANE_PREFERENCE,
  writePanePreference,
} from "../../shell/panePreference";
import { PROFILE_PANE_IDS, UserProfilePage } from "./UserProfilePage";

// The whole profile page over the development harness's made-up host: the
// summary header, the sections pane, the details at the page's measure and
// the status pane that holds every message about the profile's state. All
// values are synthetic fixture data; nothing reaches a backend.

type Args = {
  /** The harness scenario the host plays. */
  scenario: string;
  /** Whether each pane was shown or hidden by the person; null follows the
   * page's default. */
  sections: boolean | null;
  status: boolean | null;
  /** The person came here from a declaration, which the page offers back. */
  returning: boolean;
  /** The width the page is drawn in, as a share of the canvas: a narrow
   * window. */
  narrow: boolean;
};

const DEFAULT_VIEW: ProfileView = {
  show: "all",
  group: "section",
  sort: "form",
  collapsed: [],
};

function Page({
  scenario,
  sections,
  status,
  returning,
  narrow,
  language,
}: Args & { language: string }) {
  // The panes' kept state is written before the page reads it, so each
  // story opens them as it says.
  useState(() => {
    writePanePreference(PROFILE_PANE_IDS.sections, {
      ...DEFAULT_PANE_PREFERENCE,
      open: sections,
    });
    writePanePreference(PROFILE_PANE_IDS.status, {
      ...DEFAULT_PANE_PREFERENCE,
      open: status,
    });
  });
  const [host] = useState(() =>
    scenarioHost(findScenario(scenario), {
      docs: null,
      language,
      latencyMs: 0,
    }),
  );
  const page = useRef<HTMLElement>(null);
  const [view, setView] = useState(DEFAULT_VIEW);
  const [maximized, setMaximized] = useState(false);
  const handled = useCallback(() => {}, []);
  const contribute = useCallback(() => {}, []);
  return (
    <div
      className={
        narrow
          ? "flex h-full max-w-sheet flex-col border-r"
          : "flex h-full flex-col"
      }
    >
      <UserProfilePage
        host={host}
        reader="story"
        language={language}
        shown
        page={page}
        maximized={maximized}
        onToggleMaximize={() => setMaximized((now) => !now)}
        view={view}
        onViewChange={(update) => setView(update)}
        aeatAsked={false}
        onAeatHandled={handled}
        censoAsked={false}
        onCensoHandled={handled}
        onGetAeat={() => {}}
        profileStep={null}
        onProfileStepHandled={handled}
        profileReturn={
          returning ? { words: "Modelo 130, 1T", run: () => {} } : null
        }
        contribute={contribute}
        openMenu={() => {}}
        accountActions={() => []}
        onCopy={() => {}}
        onNotice={() => {}}
      />
    </div>
  );
}

const meta = {
  title: "Pages/Profile/Page",
  id: "shell-profile-user-profile-page",
  parameters: { fill: true, layout: "fullscreen" },
  args: {
    scenario: "censo-ready",
    sections: null,
    status: null,
    returning: false,
    narrow: false,
  },
  render: (args, { globals }) => (
    <Page
      {...args}
      language={typeof globals.locale === "string" ? globals.locale : "en"}
    />
  ),
} satisfies Meta<Args>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Both panes at their defaults beside the details. */
export const Default: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const toggles = await canvas.findAllByRole("button", { pressed: true });
    await expect(toggles.length).toBeGreaterThanOrEqual(2);
  },
};

/** A profile still being set up: missing required details, the Censo
 * pull waiting for its setup and the way back to a declaration, all in the
 * status pane; the details do not move for any of them. */
export const WarningsPresent: Story = {
  args: { scenario: "user-profile", returning: true },
};

/** Both panes hidden by the person: the details alone at the page's
 * measure, and the status control marking that something needs attention. */
export const SidebarsHidden: Story = {
  args: { scenario: "user-profile", sections: false, status: false },
};

/** A narrow window: the status pane starts hidden, the sections pane keeps
 * to its share and the details keep their least width. */
export const NarrowWindow: Story = {
  args: { scenario: "user-profile", narrow: true },
};
