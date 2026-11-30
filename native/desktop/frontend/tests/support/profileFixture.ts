import { readFileSync } from "node:fs";
import { windowFixture } from "./windowFixtures";
import type { ProfileField, UserProfile } from "../../src/shell/userProfile";

/** The profile the scenario host serves, as dev.desktop_profile_fixture
 * projected the catalogue persona into the generated fixture. */
const profile = (
  JSON.parse(
    readFileSync(windowFixture("desktop-profile", "userProfile"), "utf8"),
  ) as { en: UserProfile }
).en;

/** What the served profile states at `path`, or an empty string. */
export function profileStated(path: string): string {
  const field = profile.sections
    .flatMap((section) => section.fields)
    .find((entry) => entry.path === path);
  return field?.value ?? "";
}

/** The taxpayer's surnames, which the profile page shows once it has read the profile. */
export const PROFILE_SURNAMES = profileStated("identity.surnames");

/** The name the product heads the profile with, which the page's summary shows. */
export const PROFILE_NAME = profile.name;

/** How many required details the served profile reports missing. */
export const PROFILE_REQUIRED_MISSING = profile.missing_required.length;

/** The details the served profile declares required and states, which the
 * product does not report missing. A repeatable section's details count only
 * within an entry. */
export const PROFILE_REQUIRED_STATED = profile.sections
  .flatMap((section) =>
    section.repeatable
      ? section.fields.filter((field) => field.row_index !== null)
      : section.fields,
  )
  .filter(
    (field) =>
      field.required &&
      field.value !== null &&
      field.value !== "" &&
      !profile.missing_required.includes(field.path),
  )
  .map((field) => field.path);

/** How many required details the served profile has, stated or missing. */
export const PROFILE_REQUIRED_DETAILS =
  PROFILE_REQUIRED_MISSING + PROFILE_REQUIRED_STATED.length;

/** How many are still missing once the Censo setup has stated the tax ID. */
export const PROFILE_REQUIRED_MISSING_AFTER_CENSO =
  profile.missing_required.filter((path) => path !== "identity.tax_id").length;

/** The titles of the sections the profile schema declares, in order. */
export const PROFILE_SECTION_TITLES = profile.sections.map(
  (section) => section.title,
);

/** The field the served profile holds at `path`, as served. */
export function profileServedField(path: string): ProfileField {
  const field = profile.sections
    .flatMap((section) => section.fields)
    .find((entry) => entry.path === path);
  if (!field) throw new Error(`the served profile holds no field ${path}`);
  return field;
}

/** The label the served profile gives the field at `path`, or an empty string. */
export function profileFieldLabel(path: string): string {
  return (
    profile.sections
      .flatMap((section) => section.fields)
      .find((field) => field.path === path)?.label ?? ""
  );
}

/** The title the served profile gives the section `key`, or an empty string. */
export function profileSectionTitle(key: string): string {
  return profile.sections.find((section) => section.key === key)?.title ?? "";
}
