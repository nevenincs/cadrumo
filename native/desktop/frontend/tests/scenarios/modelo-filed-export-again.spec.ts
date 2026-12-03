import { expect, test } from "@playwright/test";
import { label } from "../support/strings";
import { form, openDeclaration, tab } from "../support/scenarioModelo";

// A declaration recorded as filed offers its file again only with the warning
// the read serves for it: the door and the sentence come from one served fact.
test("a recorded declaration's file is offered again with its warning, and only then", async ({
  page: target,
}) => {
  const filed = form("130-1T-filed", "es");
  const words = filed.export_offer?.export_again_words;
  if (!words) throw new Error("the filed 130 is not offered its file again");
  await openDeclaration(target, "130", { shape: "filed", language: "es" });
  await tab(target, "workspace.modelo.filing.title", "es").click();
  await expect(target.getByText(words, { exact: true })).toBeVisible();
  await expect(
    target.getByRole("button", {
      name: label(
        filed.header.file
          ? "workspace.modelo.filing.export_again"
          : "workspace.modelo.filing.export_file",
        {},
        "es",
      ),
    }),
  ).toBeVisible();
});

test("a declaration not yet recorded serves no warning about exporting again", async ({
  page: target,
}) => {
  const exported = form("130-1T-exported", "es");
  expect(exported.export_offer?.export_again_words ?? null).toBeNull();
  await openDeclaration(target, "130", { shape: "exported", language: "es" });
  await tab(target, "workspace.modelo.filing.title", "es").click();
  await expect(
    target.getByText(
      label("workspace.modelo.filing.export_again_warning", {}, "es"),
    ),
  ).toHaveCount(0);
});
