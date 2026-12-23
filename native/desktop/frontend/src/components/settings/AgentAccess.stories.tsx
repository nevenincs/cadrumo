import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ComponentProps } from "react";
import { userEvent, within } from "storybook/test";
import { DoorOffSignedOut, ExternalApplications } from "./AgentAccess";
import type { AgentKey, DoorSwitch } from "../../shell/agentAccessContract";
import {
  clientConfigurations,
  DOOR_DEFAULT_PORT,
} from "@/dev/agentAccessFixture";
import { fixtureInstant } from "@/dev/fixtureDates";

// Appearance only, in the host's own wire shapes: the switch as it is served,
// a made-up profile's keys, and a made-up key with the settings texts the
// product renders. Nothing here reaches a host or keeps a key.

type Args = ComponentProps<typeof ExternalApplications>;

const NOOP = () => undefined;

const DEFAULT_DOOR: DoorSwitch = {
  on: true,
  bind: "all_interfaces",
  address: null,
  port: DOOR_DEFAULT_PORT,
  revision: 0,
};

/** The instant every story judges a key's standing at. */
const NOW = fixtureInstant(10, 20, "12:00:00Z");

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

const MORE_KEYS: AgentKey[] = [
  ...KEYS,
  {
    key_id: "0c51e7a4-2b9d-4e36-9f18-7d4a6c2e1b95",
    label: "Desktop Cursor",
    created_at: fixtureInstant(10, 15, "08:00:00Z"),
    expires_at: fixtureInstant(10, 24, "08:00:00Z"),
    all_eligible: true,
    operations: [],
  },
  {
    key_id: "5e2a9f71-8c34-4b0d-a6e2-3f19b7d4c058",
    label: "Old test key",
    created_at: fixtureInstant(8, 1, "10:30:00Z"),
    expires_at: fixtureInstant(9, 1, "10:30:00Z"),
    all_eligible: true,
    operations: [],
  },
  {
    key_id: "9a7d3c15-4e62-4f8b-b0a1-2c6e8d5f7a34",
    label: "Home server Claude Code",
    created_at: fixtureInstant(10, 10, "19:05:00Z"),
    expires_at: fixtureInstant(10, 10, "19:05:00Z", 1),
    all_eligible: false,
    operations: ["ledger.read"],
  },
  {
    key_id: "d4b8e2f6-1a7c-4d93-8e05-6b2f9c1a3e78",
    label: "Tablet Codex",
    created_at: fixtureInstant(10, 18, "07:45:00Z"),
    expires_at: fixtureInstant(11, 17, "07:45:00Z"),
    all_eligible: true,
    operations: [],
  },
];

/** A made-up key in the served form: the same text in every story. */
const MADE_UP_KEY = `cadrumo-api-v2.${KEYS[0]!.key_id}.Xq3vR8mT2kLp9wN4cB7yF1hJ6dG0sZ5aE-uQ_iOxVnM`;

const SHOWN_SECRET = {
  configurations: clientConfigurations(
    MADE_UP_KEY,
    "127.0.0.1",
    DOOR_DEFAULT_PORT,
  ),
  key: MADE_UP_KEY,
  key_id: KEYS[0]!.key_id,
  kind: "api_key",
} as const;

const meta = {
  title: "Pages/Settings/External applications",
  id: "shell-settings-external-applications",
  parameters: { surface: "chrome" },
  args: {
    door: { kind: "known", value: DEFAULT_DOOR },
    keys: { kind: "known", value: { keys: KEYS } },
    locale: "en",
    now: NOW,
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

export const PortInUse: Story = {
  name: "On, with its port held by another program",
  args: { listening: { state: "port_in_use", port: DOOR_DEFAULT_PORT } },
};

export const NoKeys: Story = {
  name: "On, no keys yet",
  args: { keys: { kind: "known", value: { keys: [] } } },
};

export const ManyKeys: Story = {
  name: "Many keys, searchable and scrolling",
  args: { keys: { kind: "known", value: { keys: MORE_KEYS } } },
};

export const Searching: Story = {
  name: "Keys searched by name",
  args: { keys: { kind: "known", value: { keys: MORE_KEYS } } },
  play: async ({ canvasElement }) => {
    await userEvent.type(within(canvasElement).getByRole("searchbox"), "codex");
  },
};

export const AddForm: Story = {
  name: "Add a key",
  args: { adding: true },
};

export const AddFormNoExpiry: Story = {
  name: "Add a key that never expires",
  args: { adding: true },
  play: async ({ canvasElement }) => {
    const form = within(
      canvasElement.querySelector<HTMLElement>(
        '[data-settings-item="external-apps:add-form"]',
      )!,
    );
    await userEvent.type(form.getByRole("textbox"), "Laptop Claude Code");
    await userEvent.click(form.getAllByRole("radio").at(-1)!);
  },
};

export const KeyAdded: Story = {
  name: "Key shown at once after adding",
  args: {
    shown: {
      added: true,
      label: "Laptop Claude Code",
      address: "127.0.0.1",
      secret: SHOWN_SECRET,
    },
  },
};

export const AddRefused: Story = {
  name: "Adding refused, with its cause",
  args: {
    adding: true,
    notice: {
      act: "add",
      keyId: null,
      kind: "refused",
      code: "not_signed_in",
      words: null,
    },
  },
};

export const AddUnknown: Story = {
  name: "Adding unconfirmed, with its cause",
  args: {
    adding: true,
    notice: { act: "add", keyId: null, kind: "unknown" },
  },
};

export const RemoveUnknown: Story = {
  name: "A removal unconfirmed",
  args: {
    notice: { act: "remove", keyId: KEYS[1]!.key_id, kind: "unknown" },
  },
};

export const AdvancedOpen: Story = {
  name: "Advanced open",
  args: { advancedOpen: true },
};

export const SignedOut: StoryObj<typeof DoorOffSignedOut> = {
  name: "Nobody signed in",
  render: () => (
    <div className="w-settings max-w-full">
      <DoorOffSignedOut state={{ kind: "idle" }} onSwitchOff={NOOP} />
    </div>
  ),
};
