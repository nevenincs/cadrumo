import type { Meta, StoryObj } from "@storybook/react-vite";
import { type ComponentProps, useState } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import type { CensoSnapshot } from "../../shell/profileCenso";
import { rowsOf } from "../../shell/profileRows";
import type {
  ProfileField,
  ProfileSection,
  UserProfile,
} from "../../shell/userProfile";
import { ProfileDetails } from "./ProfileDetails";
import { fixtureDay } from "@/dev/fixtureDates";

// The profile's rows as the page lists them, over a made-up profile: every
// label and value here is plainly invented fixture text; the element adds
// only its chrome and its words. A row is filled, optional and empty,
// required and missing, or long; the activities section holds entries, one
// of them missing a required detail.

const field = (
  path: string,
  label: string,
  value: string | null,
  {
    required = false,
    row = null,
  }: { required?: boolean; row?: string | null } = {},
): ProfileField => ({
  path,
  label,
  value,
  masked: false,
  required,
  field_type: "text",
  choices: [],
  help: null,
  about: "",
  row_index: row,
});

const section = (
  key: string,
  title: string,
  fields: ProfileField[],
  repeatable = false,
): ProfileSection => ({ key, title, summary: "", repeatable, fields });

const LONG =
  "Calle de la Fixture Inventada 123, Escalera B, Planta 4, Puerta 2, Urbanización Ejemplo del Valle, 28000 Ciudad de Muestra";

const PROFILE: UserProfile = {
  profile_id: "story",
  name: "Fixture Person",
  record_revision: 1,
  content_digest: "0".repeat(64),
  setup_state: "incomplete",
  valid: false,
  sections: [
    section("identity", "Identity", [
      field("identity.name", "Full name", "Fixture Person", { required: true }),
      field("identity.tax_id", "Tax ID", null, { required: true }),
      field("identity.email", "Email", "person@example.com"),
      field("identity.phone", "Phone", null),
      field("identity.address", "Tax address", LONG, { required: true }),
    ]),
    section("situation", "Tax situation", [
      field("situation.regime", "Income tax regime", null, { required: true }),
      field("situation.start", "Activity start", fixtureDay(3, 15), {
        required: true,
      }),
      field("situation.note", "Note for the adviser", null),
    ]),
    section(
      "activities",
      "Activities",
      [
        field("activities.a.description", "Description", "Carpentry", {
          row: "a",
        }),
        field("activities.a.code", "Activity code", "505.1", {
          required: true,
          row: "a",
        }),
        field("activities.b.description", "Description", "Furniture repair", {
          row: "b",
        }),
        field("activities.b.code", "Activity code", null, {
          required: true,
          row: "b",
        }),
      ],
      true,
    ),
  ],
  missing_required: [
    "identity.tax_id",
    "situation.regime",
    "activities.b.code",
  ],
  notices: [],
  pages: 1,
};

type Props = ComponentProps<typeof ProfileDetails>;
type Args = Pick<
  Props,
  "group" | "writable" | "onEditRow" | "onEditEntry" | "onRemoveEntry"
>;

const none = new Map<string, CensoSnapshot["fields"][number]>();

/** Owns what the page owns: which cards are folded, which detail is focused. */
function Owner(args: Args) {
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());
  const [active, setActive] = useState<string | null>(null);
  return (
    <div className="@container/profile mx-auto flex max-w-3xl flex-col gap-3 p-4">
      <ProfileDetails
        {...args}
        data={PROFILE}
        visible={rowsOf(PROFILE)}
        needle=""
        listsEntries
        collapsed={collapsed}
        onToggle={(key) =>
          setCollapsed((now) => {
            const next = new Set(now);
            if (!next.delete(key)) next.add(key);
            return next;
          })
        }
        missing={new Set(PROFILE.missing_required)}
        incoming={none}
        fromAeat={new Set(["identity.name"])}
        maximized={false}
        active={active}
        onActive={setActive}
        onMenu={() => {}}
      />
    </div>
  );
}

const meta = {
  title: "Pages/Profile/Details",
  id: "shell-profile-profile-details",
  render: (args) => <Owner {...args} />,
  args: {
    group: "section",
    writable: true,
    onEditRow: fn(),
    onEditEntry: fn(),
    onRemoveEntry: fn(),
  },
  argTypes: {
    group: { control: "inline-radio", options: ["section", "status", "none"] },
  },
  parameters: { layout: "fullscreen" },
} satisfies Meta<Args>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Filled, optional-empty, required-missing and long rows, and entries. */
export const BySection: Story = {};

/** Grouped by status: what is still required comes first. */
export const ByStatus: Story = { args: { group: "status" } };

/** Read-only: missing values stay marked, nothing offers an edit. */
export const ReadOnly: Story = { args: { writable: false } };

/** A double-click on a row or an entry opens the same editor as its pencil. */
export const DoubleClickEdits: Story = {
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await userEvent.dblClick(canvas.getByText("Income tax regime"));
    await expect(args.onEditRow).toHaveBeenCalledTimes(1);
    await expect(args.onEditRow).toHaveBeenCalledWith(
      expect.objectContaining({ id: "situation.regime" }),
    );
    await userEvent.dblClick(canvas.getByText("Furniture repair"));
    await expect(args.onEditEntry).toHaveBeenCalledTimes(1);
    await expect(args.onEditEntry).toHaveBeenCalledWith(
      expect.objectContaining({ key: "activities" }),
      "b",
    );
  },
};
