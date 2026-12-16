import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ComponentProps } from "react";
import { expect, screen, userEvent, waitFor } from "storybook/test";
import profiles from "@fixtures/desktop-profile/userProfile.json" with { type: "json" };
import type {
  ProfileField,
  ProfileSection,
  UserProfile,
} from "../../shell/userProfile";
import { translator } from "../../shell/strings";
import { ProfileEditor, type ProfileDraft } from "./ProfileEditor";
import { fixtureDay } from "@/dev/fixtureDates";

// Appearance and entry only: a made-up activity entry with a detail of each
// kind the profile edits. Each detail is the profile's own, worded as the
// backend serves it in the window's language. Saving does nothing here.

const ROW = "main";

type Served = Record<string, UserProfile>;

/** The detail the profile serves at `source`, in `locale`, held at `value` as
 * an entry of the activities row, or as a lone detail where `row` is false. */
const detail = (
  locale: string,
  source: string,
  key: string,
  value: string | null,
  { row = true }: { row?: boolean } = {},
): ProfileField => {
  const served = (profiles as unknown as Served)[locale] ?? profiles.en;
  const found = served.sections
    .flatMap((section) => section.fields)
    .find((field) => field.path === source);
  if (!found) throw new Error(`the profile serves no detail ${source}`);
  return {
    ...found,
    path: row ? `activities.${ROW}.${key}` : source,
    value,
    row_index: row ? ROW : null,
  };
};

/** The first detail the profile serves that `holds`, looked for in the
 * activities section first, held at `value` as an entry of the activities
 * row. Picked by what it holds, not by its id, so the entry follows the
 * profile as its details are renamed or moved. */
const servedAs = (
  locale: string,
  what: string,
  holds: (field: ProfileField) => boolean,
  key: string,
  value: (field: ProfileField) => string | null,
): ProfileField => {
  const served = (profiles as unknown as Served)[locale] ?? profiles.en;
  const sections = [...served.sections].sort(
    (a, b) => Number(b.key === "activities") - Number(a.key === "activities"),
  );
  const found = sections
    .flatMap((section) => section.fields)
    .find((field) => holds(field));
  if (!found) throw new Error(`the profile serves no detail holding ${what}`);
  return {
    ...found,
    path: `activities.${ROW}.${key}`,
    value: value(found),
    row_index: ROW,
  };
};

/** A detail typed in, of the served type, neither masked nor chosen. */
const typed =
  (fieldType: string) =>
  (field: ProfileField): boolean =>
    field.field_type === fieldType &&
    !field.masked &&
    !field.choices.length &&
    !field.country_options?.length;

/** One detail of each kind, and a masked one, as an activities entry holds. */
const fieldsIn = (locale: string): ProfileField[] => [
  servedAs(locale, "text", typed("string"), "description", () => "Carpentry"),
  servedAs(
    locale,
    "an email",
    typed("email"),
    "contact_email",
    () => "taller@example.com",
  ),
  servedAs(locale, "a date", typed("date"), "start_date", () =>
    fixtureDay(3, 15),
  ),
  servedAs(locale, "a whole number", typed("integer"), "employees", () => "4"),
  servedAs(locale, "a decimal", typed("decimal"), "weekly_hours", () => "37.5"),
  servedAs(
    locale,
    "an amount",
    typed("money"),
    "annual_income",
    () => "12500.5",
  ),
  servedAs(
    locale,
    "a choice",
    (field) =>
      field.field_type === "enum" &&
      !field.multiple &&
      field.choices.length > 1,
    "regime",
    (field) => field.choices[0]?.value ?? null,
  ),
  servedAs(
    locale,
    "a masked value",
    (field) => field.masked && field.field_type === "string",
    "access_code",
    () => null,
  ),
];

const sectionIn = (locale: string, fields: ProfileField[]): ProfileSection => ({
  ...((profiles as unknown as Served)[locale] ?? profiles.en).sections.find(
    (section) => section.key === "activities",
  )!,
  fields,
});

const baseIn = (section: ProfileSection): UserProfile => ({
  profile_id: "story",
  name: "",
  record_revision: 1,
  content_digest: "0".repeat(64),
  setup_state: "complete",
  valid: true,
  sections: [section],
  missing_required: [],
  notices: [],
  pages: 1,
});

type Args = Omit<ComponentProps<typeof ProfileEditor>, "draft"> & {
  /** What the editor opens for. */
  kind: ProfileDraft["kind"];
  /** Only the start date, where the story is about that one detail. */
  startDateOnly?: boolean;
  /** Only the detail the profile serves at this path, as a lone detail. */
  onlyPath?: string;
  /** The lone detail's stored value, where the story is about it. */
  onlyValue?: string;
};

/** A description long enough to be edited over several lines. */
const LONG_DESCRIPTION =
  "Carpentry and joinery workshop: made-to-measure furniture, kitchen and " +
  "wardrobe fitting, repairs and restoration of wooden doors and windows " +
  "for private homes and small businesses in the district.";

const draftOf = (
  {
    kind,
    startDateOnly,
    onlyPath,
    onlyValue,
  }: Pick<Args, "kind" | "startDateOnly" | "onlyPath" | "onlyValue">,
  locale: string,
): ProfileDraft => {
  const fields = onlyPath
    ? [
        detail(locale, onlyPath, "choice", onlyValue ?? null, {
          row: false,
        }),
      ]
    : startDateOnly
      ? [
          detail(
            locale,
            "censo.activity_start_date",
            "start_date",
            fixtureDay(3, 15),
            {
              row: false,
            },
          ),
        ]
      : fieldsIn(locale);
  const section = sectionIn(locale, fields);
  return { base: baseIn(section), fields, section, kind };
};

const meta = {
  title: "Pages/Profile/Value editor",
  id: "shell-profile-profile-editor",
  render: (
    { kind, startDateOnly, onlyPath, onlyValue, ...args },
    { globals },
  ) => (
    <ProfileEditor
      {...args}
      draft={draftOf(
        { kind, startDateOnly, onlyPath, onlyValue },
        String(globals.locale ?? "en"),
      )}
    />
  ),
  parameters: { surface: "chrome" },
  args: {
    kind: "update_row",
    busy: false,
    changed: false,
    blocked: false,
    error: null,
    onRefresh: () => undefined,
    onSave: async () => false,
    onClose: () => undefined,
  },
} satisfies Meta<Args>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Entry: Story = { name: "An entry of every kind" };

export const NewEntry: Story = {
  name: "A new entry",
  args: { kind: "add_row" },
};

export const SingleDate: Story = {
  name: "One date",
  args: { kind: "field", startDateOnly: true },
};

export const UnfinishedDate: Story = {
  name: "A date left unfinished",
  args: { kind: "field", startDateOnly: true },
  play: async ({ globals }) => {
    const locale = String(globals.locale ?? "en");
    const date = detail(
      locale,
      "censo.activity_start_date",
      "start_date",
      null,
    );
    const field = await screen.findByRole("textbox", { name: date.label });
    await userEvent.clear(field);
    await userEvent.type(field, "15/03");
    await userEvent.click(
      screen.getByRole("button", {
        name: translator(locale)("desktop.profile.save"),
      }),
    );
    await waitFor(() => screen.getByRole("alert"));
  },
};

export const ServedChoices: Story = {
  name: "A detail the profile serves as a choice: the declaration type, its answers as served",
  args: { kind: "field", onlyPath: "renta_filing.declaration_type" },
  play: async ({ globals }) => {
    const locale = String(globals.locale ?? "en");
    const served = detail(
      locale,
      "renta_filing.declaration_type",
      "choice",
      null,
      { row: false },
    );
    // The profile serves the answers; the editor offers exactly those.
    if (served.choices.length === 0)
      throw new Error("the profile serves no answers for the declaration type");
    const offered = (await screen.findAllByRole("option")).map(
      (option) => option.textContent,
    );
    for (const choice of served.choices)
      expect(offered).toContain(choice.label);
  },
};

export const ShortText: Story = {
  name: "Short text: a narrow editor",
  args: {
    kind: "field",
    onlyPath: "identity.email",
    onlyValue: "taller@example.com",
  },
};

export const LongText: Story = {
  name: "Long text: a wide editor over several lines",
  args: {
    kind: "field",
    onlyPath: "activities.description",
    onlyValue: LONG_DESCRIPTION,
  },
};

export const Amount: Story = {
  name: "A number: the narrowest editor",
  args: { kind: "field", onlyPath: "irpf.pagadores_count", onlyValue: "4" },
};

export const Country: Story = {
  name: "A country, picked from those the profile offers",
  args: {
    kind: "field",
    onlyPath: "taxpayer_type.country_of_fiscal_residence",
    onlyValue: "ES",
  },
};

export const SeveralChoices: Story = {
  name: "Several choices, each ticked or not",
  args: {
    kind: "field",
    onlyPath: "taxpayer_type.irpf_income_categories",
  },
};

export const Removal: Story = {
  name: "Removing an entry",
  args: { kind: "remove_row" },
};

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

export const Conflict: Story = { args: { changed: true } };
