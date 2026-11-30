import { expect, test } from "@playwright/test";
import { profileServedField } from "../support/profileFixture";
import { editButton, open, row, save } from "../support/userProfilePage";

// A detail that holds several answers of a closed set: the IRPF income
// categories. The page states them in the words the backend serves and edits
// them by picking each by name, storing the values the backend reads. Every
// word and value here is the served profile's; the spec states none.

const PATH = "taxpayer_type.irpf_income_categories";

test("a detail holding several answers is shown and picked by their words", async ({
  page,
}) => {
  const field = profileServedField(PATH);
  expect(field.multiple).toBe(true);
  const stated = (field.value ?? "").split(",").filter(Boolean);
  expect(stated.length).toBeGreaterThan(0);
  const named = (value: string) =>
    field.choices.find((choice) => choice.value === value)!.label;
  const added = field.choices.find((choice) => !stated.includes(choice.value))!;

  const profile = await open(page);
  // The detail reads as the words of its answers, never their values.
  for (const value of stated) {
    await expect(row(profile, PATH)).toContainText(named(value));
    if (named(value) !== value)
      await expect(row(profile, PATH)).not.toContainText(value);
  }

  await editButton(profile, field.label).click();
  const dialog = page.getByRole("dialog", { name: field.label, exact: true });
  const group = dialog.getByRole("group", { name: field.label, exact: true });
  // One box per served answer, the stated ones ticked; no text to type into.
  await expect(group.getByRole("checkbox")).toHaveCount(field.choices.length);
  await expect(dialog.getByRole("textbox")).toHaveCount(0);
  for (const choice of field.choices)
    await expect(
      group.getByRole("checkbox", { name: choice.label, exact: true }),
    ).toBeChecked({ checked: stated.includes(choice.value) });

  await group.getByRole("checkbox", { name: added.label, exact: true }).check();
  await save(dialog).click();
  await expect(dialog).toBeHidden();
  // What was saved is read back as both answers' words.
  await expect(row(profile, PATH)).toContainText(named(stated[0]!));
  await expect(row(profile, PATH)).toContainText(added.label);
  if (added.label !== added.value)
    await expect(row(profile, PATH)).not.toContainText(added.value);
});
