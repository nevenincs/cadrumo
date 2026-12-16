import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ComponentProps } from "react";
import { screen, userEvent } from "storybook/test";
import { AEAT_METHOD_LABEL } from "@/dev/aeatAccessFixture";
import { translator } from "../../../shell/strings";
import { AeatSessionGroup } from "./AeatSessionGroup";

// Appearance only: the AEAT session of a made-up profile in each state the
// local probe serves, and how each action can end. Nothing is signed out or
// removed here, and nothing reaches the AEAT.

type Args = ComponentProps<typeof AeatSessionGroup>;

const NOOP = () => undefined;

const meta = {
  title: "Pages/Profile/AEAT access/Session",
  id: "profile-aeat-access-session",
  args: {
    session: {
      kind: "known",
      value: { provider: "certificate", persisted_session_state: "live" },
    },
    methodLabel: AEAT_METHOD_LABEL,
    onSignOut: NOOP,
    onReset: NOOP,
    onRefresh: NOOP,
  },
  render: (args: Args) => (
    <div className="max-w-3xl p-4">
      <AeatSessionGroup {...args} />
    </div>
  ),
} satisfies Meta<Args>;
export default meta;
type Story = StoryObj<typeof meta>;

export const NeverConfigured: Story = {
  name: "No sign-in method yet",
  args: {
    session: {
      kind: "known",
      value: { provider: "", persisted_session_state: "no_provider" },
    },
    methodLabel: "",
  },
};

export const NotSignedIn: Story = {
  name: "Method chosen, not signed in",
  args: {
    session: {
      kind: "known",
      value: { provider: "certificate", persisted_session_state: "no_session" },
    },
  },
};

export const SignedIn: Story = {
  name: "Signed in",
};

export const Expired: Story = {
  name: "Sign-in expired",
  args: {
    session: {
      kind: "known",
      value: { provider: "certificate", persisted_session_state: "expired" },
    },
  },
};

export const Reading: Story = {
  name: "Reading the session",
  args: { session: { kind: "loading" } },
};

export const Unreadable: Story = {
  name: "Session can't be read",
  args: { session: { kind: "unavailable", code: "not_signed_in" } },
};

export const SigningOut: Story = {
  name: "Signing out (busy)",
  args: { busy: "sign_out" },
};

export const SignedOut: Story = {
  name: "Signed out",
  args: {
    session: {
      kind: "known",
      value: { provider: "certificate", persisted_session_state: "no_session" },
    },
    outcome: {
      action: "sign_out",
      outcome: {
        kind: "completed",
        result: {
          providers: ["certificate"],
          removed_sessions: 1,
          cleared_session_state: true,
        },
      },
    },
  },
};

export const ResetConfirm: Story = {
  name: "Reset asks first",
  play: async ({ globals }) => {
    const t = translator(String(globals.locale ?? "en"));
    await userEvent.click(
      await screen.findByRole("button", {
        name: t("desktop.profile.aeat.session.reset"),
      }),
    );
    await screen.findByRole("dialog");
  },
};

export const ResetDone: Story = {
  name: "Reset done",
  args: {
    session: {
      kind: "known",
      value: { provider: "", persisted_session_state: "no_provider" },
    },
    methodLabel: "",
    outcome: {
      action: "reset",
      outcome: {
        kind: "completed",
        result: {
          providers: ["certificate"],
          removed_sessions: 1,
          cleared_provider_configuration: true,
          cleared_locks: 1,
          removed_certificate_sources: 2,
          removed_certificate_secrets: 1,
        },
      },
    },
  },
};

export const Refused: Story = {
  name: "Refused with a served reason",
  args: {
    outcome: {
      action: "reset",
      outcome: {
        kind: "refused",
        code: "LOCKED_AUTH_CLEANUP_IN_PROGRESS",
        words:
          "An authentication logout or reset is still being recovered for this profile. Resume that operation before changing authentication configuration.",
      },
    },
  },
};

export const Unknown: Story = {
  name: "Outcome unknown",
  args: { outcome: { action: "sign_out", outcome: { kind: "unknown" } } },
};
