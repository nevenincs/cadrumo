import type { Meta, StoryObj } from "@storybook/react-vite";
import { useMemo } from "react";
import {
  installationFixture,
  type InstallationMode,
} from "../../dev/installationFixture";
import { InstallationDialog } from "./InstallationDialog";

// The Instalación dialog over the made-up runtime: every act, form and word
// is what the command line served (dev.desktop_installation_fixture). Nothing
// runs; an act answers with a served outcome.
const noop = () => undefined;

type Args = { mode: InstallationMode; language: string };

function Screen({ mode, language }: Args) {
  const installation = useMemo(
    () => installationFixture({ mode, say: noop }),
    [mode],
  );
  return (
    <InstallationDialog
      open
      onOpenChange={noop}
      installation={installation}
      language={language}
    />
  );
}

const meta = {
  title: "Shell/Installation",
  component: Screen,
  args: { mode: "ready", language: "es" },
  argTypes: {
    mode: { control: "radio", options: ["ready", "invalid", "unavailable"] },
    language: { control: "radio", options: ["es", "en", "ca", "hu"] },
  },
} satisfies Meta<typeof Screen>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Acts: Story = {};
export const English: Story = { args: { language: "en" } };
export const InvalidForm: Story = { args: { mode: "invalid" } };
export const Unavailable: Story = { args: { mode: "unavailable" } };
