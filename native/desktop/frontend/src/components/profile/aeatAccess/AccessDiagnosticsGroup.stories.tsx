import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ComponentProps } from "react";
import { screen, userEvent, within } from "storybook/test";
import { DIAGNOSTICS } from "@/dev/aeatAccessFixture";
import { fixtureInstant } from "@/dev/fixtureDates";
import { translator } from "../../../shell/strings";
import { AccessDiagnosticsGroup } from "./AccessDiagnosticsGroup";

// Appearance only: the sign-in diagnostics of a made-up profile, and how a
// phone-state report can end. Nothing is recorded or sent anywhere.

type Args = ComponentProps<typeof AccessDiagnosticsGroup>;

const NOOP = () => undefined;
const NEWEST = DIAGNOSTICS[0]?.diagnostic_id ?? "";

const meta = {
  title: "Pages/Profile/AEAT access/Diagnostics",
  id: "profile-aeat-access-diagnostics",
  args: {
    diagnostics: { kind: "known", value: DIAGNOSTICS },
    onReport: NOOP,
    onRefresh: NOOP,
  },
  render: (args: Args) => (
    <div className="max-w-3xl p-4">
      <AccessDiagnosticsGroup {...args} />
    </div>
  ),
} satisfies Meta<Args>;
export default meta;
type Story = StoryObj<typeof meta>;

export const NoRecords: Story = {
  name: "No records",
  args: { diagnostics: { kind: "known", value: [] } },
};

export const Records: Story = {
  name: "Records kept",
};

export const Reporting: Story = {
  name: "Telling what the phone showed",
  play: async ({ globals }) => {
    const t = translator(String(globals.locale ?? "en"));
    const [newest] = await screen.findAllByRole("listitem");
    if (!newest) throw new Error("no diagnostic row");
    await userEvent.click(
      within(newest).getByRole("button", {
        name: t("desktop.profile.aeat.diagnostics.report"),
      }),
    );
    await userEvent.click(
      within(newest).getByRole("radio", {
        name: t(
          "desktop.profile.aeat.diagnostics.phone.app_prompted_not_accepted",
        ),
      }),
    );
  },
};

export const Recording: Story = {
  name: "Recording (busy)",
  args: { busy: NEWEST },
};

export const Recorded: Story = {
  name: "Recorded",
  args: {
    outcome: {
      diagnostic_id: NEWEST,
      outcome: {
        kind: "completed",
        result: {
          diagnostic_id: NEWEST,
          phone_state: "app_did_not_prompt",
          reported_at: fixtureInstant(10, 14, "09:01:00Z"),
        },
      },
    },
  },
};

export const Refused: Story = {
  name: "Refused with a served reason",
  args: {
    outcome: {
      diagnostic_id: NEWEST,
      outcome: {
        kind: "refused",
        code: "REFUSED_AUTH_DIAGNOSTIC_NOT_FOUND",
        words: `Auth diagnostic not found: ${NEWEST}.`,
      },
    },
  },
};

export const Unknown: Story = {
  name: "Outcome unknown",
  args: {
    outcome: { diagnostic_id: NEWEST, outcome: { kind: "unknown" } },
  },
};

export const Unreadable: Story = {
  name: "Records can't be read",
  args: { diagnostics: { kind: "unavailable", code: "unavailable" } },
};
