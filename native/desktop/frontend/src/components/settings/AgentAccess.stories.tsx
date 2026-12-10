import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ComponentProps } from "react";
import { DoorOffSignedOut, ExternalApplications } from "./AgentAccess";
import type { AgentKey, DoorSwitch } from "../../shell/agentAccessContract";
import {
  clientConfigurations,
  DOOR_DEFAULT_PORT,
} from "@/dev/agentAccessFixture";
import { fixtureInstant } from "@/dev/fixtureDates";

// Appearance only, in the host's own wire shapes: the door's switch as it is
// served, a made-up profile's keys, and a made-up key with the configuration
// texts the product renders. Nothing here reaches a host or keeps a key.

type Args = ComponentProps<typeof ExternalApplications>;

const NOOP = () => undefined;

const DEFAULT_DOOR: DoorSwitch = {
  on: true,
  bind: "all_interfaces",
  address: null,
  port: DOOR_DEFAULT_PORT,
  revision: 0,
};

const KEYS: AgentKey[] = [
  {
    key_id: "3f9a1c2e-71b4-4d58-a9c0-6e2d8b14f7a3",
    label: "Laptop Claude Code",
    created_at: fixtureInstant(10, 2, "09:12:00Z"),
    expires_at: fixtureInstant(11, 1, "09:12:00Z"),
    all_eligible: true,
    operations: [],
  },
  {
    key_id: "b7c4e2d9-0a13-4f6b-8e75-1c9d3a5f2b60",
    label: "Office Codex",
    created_at: fixtureInstant(9, 14, "16:40:00Z"),
    expires_at: null,
    all_eligible: true,
    operations: [],
  },
];

/** A made-up key in the served form: the same text in every story. */
const MADE_UP_KEY = `cadrumo-api-v2.${KEYS[0]!.key_id}.Xq3vR8mT2kLp9wN4cB7yF1hJ6dG0sZ5aE-uQ_iOxVnM`;

const meta = {
  title: "Shell/Settings/External applications",
  parameters: { surface: "chrome" },
  args: {
    door: { kind: "known", value: DEFAULT_DOOR },
    keys: { kind: "known", value: { keys: KEYS } },
    locale: "en",
    defaultAddress: "127.0.0.1",
    onSetDoor: NOOP,
    onAdding: NOOP,
    onAdd: NOOP,
    onDisplay: NOOP,
    onRemove: NOOP,
    onCloseShown: NOOP,
    onCopy: NOOP,
    onRefresh: NOOP,
  },
  render: (args: Args, { globals }) => (
    <div className="w-settings max-w-full">
      <ExternalApplications {...args} locale={String(globals.locale)} />
    </div>
  ),
} satisfies Meta<Args>;
export default meta;
type Story = StoryObj<typeof meta>;

export const SwitchOff: Story = {
  name: "Switch off",
  args: {
    door: { kind: "known", value: { ...DEFAULT_DOOR, on: false, revision: 1 } },
  },
};

export const ListeningOnLoopback: Story = {
  name: "Listening on this computer only",
  args: {
    door: {
      kind: "known",
      value: { ...DEFAULT_DOOR, bind: "this_computer_only", revision: 3 },
    },
  },
};

export const ListeningOnAllInterfaces: Story = {
  name: "Listening on all interfaces, with the warning",
  args: {
    door: { kind: "known", value: { ...DEFAULT_DOOR, revision: 4 } },
  },
};

export const AddDialog: Story = {
  name: "Add a key",
  args: { adding: true },
};

export const DisplayDialog: Story = {
  name: "A key shown with its configurations",
  args: {
    shown: {
      added: false,
      label: "Laptop Claude Code",
      address: "127.0.0.1",
      secret: {
        configurations: clientConfigurations(
          MADE_UP_KEY,
          "127.0.0.1",
          DOOR_DEFAULT_PORT,
        ),
        key: MADE_UP_KEY,
        key_id: KEYS[0]!.key_id,
        kind: "api_key",
      },
    },
  },
};

export const NoKeys: Story = {
  name: "No keys yet",
  args: { keys: { kind: "known", value: { keys: [] } } },
};

export const Refused: Story = {
  name: "A change refused",
  args: {
    notice: {
      act: "switch",
      keyId: null,
      kind: "refused",
      code: "changed",
      words: null,
    },
  },
};

export const RemoveUnknown: Story = {
  name: "A removal whose end is unknown",
  args: {
    notice: { act: "remove", keyId: KEYS[1]!.key_id, kind: "unknown" },
  },
};

export const SignedOut: StoryObj<typeof DoorOffSignedOut> = {
  name: "Nobody signed in",
  render: () => (
    <div className="w-settings max-w-full">
      <DoorOffSignedOut state={{ kind: "idle" }} onSwitchOff={NOOP} />
    </div>
  ),
};
