import { expect, type Page, test } from "@playwright/test";
import { label } from "../support/strings";
import { calls, filing } from "../support/scenarioModeloWrites";

/** Opens the exported 130's filing view with the publication answering as
 * `answer`, and asks to publish it, up to its review. */
async function review(target: Page, answer: "publishes" | "refuses") {
  await filing(target, "exported");
  await target.evaluate((answer) => {
    window.__googlePublication = answer;
  }, answer);
  await card(target)
    .getByRole("button", { name: label("google_review.publish") })
    .click();
  return target.getByRole("dialog");
}

const card = (target: Page) =>
  target.getByRole("region", { name: label("google_review.offer.title") });

const busy = (target: Page) =>
  target.getByText(label("desktop.navigation.busy"), { exact: true });

test("a confirmed Google publication is sent and its outcome ends the wait", async ({
  page: target,
}) => {
  const dialog = await review(target, "publishes");
  await dialog
    .getByRole("button", { name: label("google_review.publish") })
    .click();
  await expect(dialog).toBeHidden();
  await expect(
    target.getByText(label("google_review.publication.published")),
  ).toBeVisible();
  expect(
    await calls(target, "modelo submit export.google-review"),
  ).toHaveLength(1);
  expect(await calls(target, "modelo answer apply")).toHaveLength(1);
  // Nothing is running any more: the view does not say it is busy, and the
  // publication can be asked for again.
  await expect(busy(target)).toHaveCount(0);
  await expect(
    card(target).getByRole("button", { name: label("google_review.publish") }),
  ).toBeEnabled();
});

test("a refused Google publication says so and ends the wait", async ({
  page: target,
}) => {
  const dialog = await review(target, "refuses");
  await dialog
    .getByRole("button", { name: label("google_review.publish") })
    .click();
  await expect(
    target.getByText(label("workspace.modelo.outcome.not_done")),
  ).toBeVisible();
  await expect(busy(target)).toHaveCount(0);
  await expect(
    card(target).getByRole("button", { name: label("google_review.publish") }),
  ).toBeEnabled();
});

test("a cancelled Google publication sends the cancellation and ends the wait", async ({
  page: target,
}) => {
  const dialog = await review(target, "publishes");
  await dialog
    .getByRole("button", { name: label("google_review.cancel") })
    .first()
    .click();
  await expect(dialog).toBeHidden();
  expect(await calls(target, "modelo answer reject")).toHaveLength(1);
  await expect(busy(target)).toHaveCount(0);
  await expect(
    card(target).getByRole("button", { name: label("google_review.publish") }),
  ).toBeEnabled();
});

test("the review names the Drive folder the backend serves", async ({
  page: target,
}) => {
  const dialog = await review(target, "publishes");
  await expect(
    dialog.getByText(label("google_review.destination.managed_google_folder")),
  ).toBeVisible();
  await expect(
    dialog.getByText("Cadrumo - Perfil de prueba", { exact: true }),
  ).toBeVisible();
});

for (const code of ["review_changed", "unknown", "unavailable"])
  test(`a publication answer that fails as ${code} ends the wait`, async ({
    page: target,
  }) => {
    const dialog = await review(target, "publishes");
    await target.evaluate((code) => {
      const port = window.__fixtureModelo!;
      port.answer = async (operation) => {
        throw { code, operation_id: code === "unknown" ? operation : null };
      };
    }, code);
    await dialog
      .getByRole("button", { name: label("google_review.publish") })
      .click();
    await expect(dialog).toBeHidden();
    await expect(busy(target)).toHaveCount(0);
  });
