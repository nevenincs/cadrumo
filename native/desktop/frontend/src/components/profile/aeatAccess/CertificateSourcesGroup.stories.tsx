import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ComponentProps } from "react";
import { screen, userEvent, within } from "storybook/test";
import {
  CERTIFICATE_CHECK,
  CERTIFICATE_SOURCES,
  NO_CERTIFICATES,
} from "@/dev/aeatAccessFixture";
import { translator } from "../../../shell/strings";
import { CertificateSourcesGroup } from "./CertificateSourcesGroup";

// Appearance only: the named certificates of a made-up profile, and how each
// action on them can end. No file is read, no password is kept, and nothing
// reaches the AEAT.

type Args = ComponentProps<typeof CertificateSourcesGroup>;

const NOOP = () => undefined;

const meta = {
  title: "Pages/Profile/AEAT access/Certificates",
  id: "profile-aeat-access-certificates",
  args: {
    sources: { kind: "known", value: CERTIFICATE_SOURCES },
    onPickFile: () =>
      Promise.resolve({ token: "fixture", name: "fnmt-nuevo.p12" }),
    onRegister: NOOP,
    onSelect: NOOP,
    onCheck: NOOP,
    onRemove: NOOP,
    onSetSecret: NOOP,
    onRemoveSecret: NOOP,
    onRefresh: NOOP,
  },
  render: (args: Args) => (
    <div className="max-w-3xl p-4">
      <CertificateSourcesGroup {...args} />
    </div>
  ),
} satisfies Meta<Args>;
export default meta;
type Story = StoryObj<typeof meta>;

const words = (globals: Record<string, unknown>) =>
  translator(String(globals.locale ?? "en"));

export const NoCertificates: Story = {
  name: "No certificates yet",
  args: { sources: { kind: "known", value: NO_CERTIFICATES } },
};

export const Registered: Story = {
  name: "Certificates, one in use",
};

export const Reading: Story = {
  name: "Reading the certificates",
  args: { sources: { kind: "loading" } },
};

export const Adding: Story = {
  name: "Adding a certificate file",
  args: { sources: { kind: "known", value: NO_CERTIFICATES } },
  play: async ({ globals }) => {
    const t = words(globals);
    await userEvent.click(
      await screen.findByRole("button", {
        name: t("desktop.profile.aeat.certificates.add"),
      }),
    );
    await userEvent.click(
      await screen.findByRole("button", {
        name: t("desktop.profile.aeat.certificate_choose"),
      }),
    );
    await userEvent.type(
      await screen.findByRole("textbox", {
        name: t("desktop.profile.aeat.certificates.name"),
      }),
      "nuevo",
    );
  },
};

export const SettingPassword: Story = {
  name: "Setting a password (masked)",
  play: async ({ globals }) => {
    const t = words(globals);
    const row = await screen.findByRole("listitem", {
      name: "Workshop representative",
    });
    await userEvent.click(
      within(row).getByRole("button", {
        name: t("desktop.profile.aeat.certificates.password_set"),
      }),
    );
    await userEvent.type(
      within(row).getByLabelText(
        t("desktop.profile.aeat.certificates.password_label", {
          name: "Workshop representative",
        }),
      ),
      "not-a-real-password",
    );
  },
};

export const Checking: Story = {
  name: "Checking (busy)",
  args: { busy: { action: "check", name: null } },
};

export const Checked: Story = {
  name: "Checked: the served result",
  args: {
    outcome: {
      action: "check",
      name: null,
      outcome: { kind: "completed", result: CERTIFICATE_CHECK },
    },
  },
};

export const Selected: Story = {
  name: "Another one put in use",
  args: {
    outcome: {
      action: "select",
      name: "personal",
      outcome: {
        kind: "completed",
        result: {
          name: "personal",
          certificate_path: "D:\\Certificados\\fnmt-personal.p12",
          active: true,
          removed: false,
        },
      },
    },
  },
};

export const RemoveConfirm: Story = {
  name: "Removing asks first",
  play: async ({ globals }) => {
    const t = words(globals);
    const row = await screen.findByRole("listitem", { name: "personal" });
    await userEvent.click(
      within(row).getByRole("button", {
        name: t("desktop.profile.aeat.certificates.remove"),
      }),
    );
    await screen.findByRole("dialog");
  },
};

export const PasswordRemoveConfirm: Story = {
  name: "Removing a password asks first",
  play: async ({ globals }) => {
    const t = words(globals);
    const row = await screen.findByRole("listitem", { name: "personal" });
    await userEvent.click(
      within(row).getByRole("button", {
        name: t("desktop.profile.aeat.certificates.password_remove"),
      }),
    );
    await screen.findByRole("dialog");
  },
};

export const PasswordStored: Story = {
  name: "Password stored",
  args: {
    outcome: {
      action: "set_secret",
      name: "personal",
      outcome: {
        kind: "completed",
        result: {
          name: "personal",
          has_secret: true,
          rotated: true,
          removed: false,
        },
      },
    },
  },
};

export const Refused: Story = {
  name: "Refused with a served reason",
  args: {
    outcome: {
      action: "select",
      name: "empresa",
      outcome: {
        kind: "refused",
        code: "REFUSED_AUTH_CERTIFICATE_SOURCE_NOT_FOUND",
        words: "The named certificate source is not registered.",
      },
    },
  },
};

export const Unknown: Story = {
  name: "Outcome unknown",
  args: {
    outcome: {
      action: "remove_secret",
      name: "personal",
      outcome: { kind: "unknown" },
    },
  },
};
