import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ComponentProps } from "react";
import { screen, userEvent } from "storybook/test";
import {
  APODERADO_CONFIGURED,
  APODERADO_NONE,
  APODERADO_SCOPES,
} from "@/dev/aeatAccessFixture";
import { translator } from "../../../shell/strings";
import { ApoderadoGroup } from "./ApoderadoGroup";

// Appearance only: a made-up profile's apoderado representation, before and
// after it is set up, and how each action can end. The represented NIF is
// synthetic, nothing is stored, and nothing reaches the AEAT.

type Args = ComponentProps<typeof ApoderadoGroup>;

const NOOP = () => undefined;

const meta = {
  title: "Pages/Profile/AEAT access/Apoderado",
  id: "profile-aeat-access-apoderado",
  args: {
    status: { kind: "known", value: APODERADO_CONFIGURED },
    scopes: { kind: "known", value: APODERADO_SCOPES },
    onConfigure: NOOP,
    onClear: NOOP,
    onCheck: NOOP,
    onRefresh: NOOP,
  },
  render: (args: Args) => (
    <div className="max-w-3xl p-4">
      <ApoderadoGroup {...args} />
    </div>
  ),
} satisfies Meta<Args>;
export default meta;
type Story = StoryObj<typeof meta>;

const words = (globals: Record<string, unknown>) =>
  translator(String(globals.locale ?? "en"));

export const NotConfigured: Story = {
  name: "Not set up",
  args: { status: { kind: "known", value: APODERADO_NONE } },
};

export const Configuring: Story = {
  name: "Setting it up (masked NIF)",
  args: { status: { kind: "known", value: APODERADO_NONE } },
  play: async ({ globals }) => {
    const t = words(globals);
    await userEvent.click(
      await screen.findByRole("button", {
        name: t("desktop.profile.aeat.apoderado.configure"),
      }),
    );
    await userEvent.type(
      await screen.findByLabelText(t("desktop.profile.aeat.apoderado.nif")),
      "12345678Z",
    );
    await userEvent.click(
      await screen.findByRole("checkbox", {
        name: APODERADO_SCOPES.scopes[1]?.label ?? "",
      }),
    );
  },
};

export const ScopesUnavailable: Story = {
  name: "Setting it up, scopes can't be read",
  args: {
    status: { kind: "known", value: APODERADO_NONE },
    scopes: { kind: "unavailable", code: "unavailable" },
  },
  play: async ({ globals }) => {
    const t = words(globals);
    await userEvent.click(
      await screen.findByRole("button", {
        name: t("desktop.profile.aeat.apoderado.configure"),
      }),
    );
  },
};

export const Configured: Story = {
  name: "Set up",
};

export const Saving: Story = {
  name: "Saving (busy)",
  args: { busy: "configure" },
};

export const Saved: Story = {
  name: "Saved",
  args: {
    outcome: {
      action: "configure",
      outcome: {
        kind: "completed",
        result: {
          represented_nif_display: APODERADO_CONFIGURED.represented_nif_display,
          granted_scopes: ["IVA", "PAGOSF"],
          configured_at: APODERADO_CONFIGURED.configured_at ?? "",
        },
      },
    },
  },
};

export const CheckNotAvailable: Story = {
  name: "Check with the AEAT: not available yet",
  args: {
    outcome: {
      action: "check",
      outcome: {
        kind: "refused",
        code: "REFUSED_APODERADO_LIVE_CHECK_UNAVAILABLE",
        words:
          "The live check of representatives is unavailable, or contact with the AEAT failed.",
      },
    },
  },
};

export const ClearConfirm: Story = {
  name: "Removing asks first",
  play: async ({ globals }) => {
    const t = words(globals);
    await userEvent.click(
      await screen.findByRole("button", {
        name: t("desktop.profile.aeat.apoderado.clear"),
      }),
    );
    await screen.findByRole("dialog");
  },
};

export const Refused: Story = {
  name: "Refused with a served reason",
  args: {
    status: { kind: "known", value: APODERADO_NONE },
    outcome: {
      action: "configure",
      outcome: {
        kind: "refused",
        code: "REFUSED_APODERADO_INVALID_REPRESENTED_NIF",
        words:
          "The represented party's tax identifier is not a valid NIF, NIE, or CIF.",
      },
    },
  },
};

export const Unknown: Story = {
  name: "Outcome unknown",
  args: { outcome: { action: "clear", outcome: { kind: "unknown" } } },
};
