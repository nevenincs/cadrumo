import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ComponentProps } from "react";
import { userProfileFixture } from "@/dev/userProfileFixture";
import type { UserProfile } from "../../shell/userProfile";
import { AeatAccessEditor } from "./AeatAccessEditor";

// Appearance only: the made-up profile of the desktop fixture, its AEAT access
// as the host serves it. Saving does nothing here.

type Args = Omit<
  ComponentProps<typeof AeatAccessEditor>,
  "base" | "current" | "port" | "censo" | "latest"
>;

const fixture = userProfileFixture("nie");

const meta = {
  title: "Pages/Profile/AEAT access editor",
  id: "shell-profile-aeat-access-editor",
  loaders: [
    async ({ globals }) => ({
      base: await fixture.read(String(globals.locale ?? "en")),
    }),
  ],
  render: (args, { loaded }) => {
    const base = loaded.base as UserProfile;
    return (
      <AeatAccessEditor
        {...args}
        base={base}
        current={base}
        port={fixture.aeat}
        censo={{ readiness: fixture.readiness }}
        latest={() => base}
      />
    );
  },
  parameters: { surface: "chrome" },
  args: {
    busy: false,
    blocked: false,
    error: null,
    onRefresh: () => undefined,
    onSave: async () => false,
    onSettled: () => undefined,
    onSaved: () => undefined,
    onClose: () => undefined,
  },
} satisfies Meta<Args>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = { name: "Cl@ve Móvil with its document facts" };

export const Busy: Story = {
  name: "Saving: the editor stays open, its actions held",
  args: { busy: true },
};

export const SaveFailed: Story = {
  name: "A save that failed, told in the footer",
  args: {
    error:
      "The profile could not be saved: the stored copy is locked by another " +
      "window. Close the other window and save again.",
  },
};
