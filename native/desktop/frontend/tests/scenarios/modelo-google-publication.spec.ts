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

declare global {
  interface Window {
    __releasePublication?: () => void;
  }
}

const card = (target: Page) =>
  target.getByRole("region", { name: label("google_review.offer.title") });

const busy = (target: Page) =>
  target.getByText(label("desktop.navigation.in_progress"), { exact: true });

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

test("a running Google publication shows it is running and cannot be pressed again", async ({
  page: target,
}) => {
  const dialog = await review(target, "publishes");
  // The answer is held until the scenario lets it go, as the runtime holds
  // it while it writes to Google.
  await target.evaluate(() => {
    const port = window.__fixtureModelo!;
    const answer = port.answer;
    window.__releasePublication = () => undefined;
    const held = new Promise<void>((resolve) => {
      window.__releasePublication = resolve;
    });
    port.answer = async (...sent) => {
      await held;
      return answer(...sent);
    };
  });
  await dialog
    .getByRole("button", { name: label("google_review.publish") })
    .click();
  await expect(dialog).toBeHidden();
  const publish = card(target).getByRole("button", {
    name: label("google_review.publish"),
  });
  await expect(publish).toBeDisabled();
  await expect(publish).toHaveAttribute("aria-busy", "true");
  await expect(card(target).getByRole("status")).toContainText(
    label("desktop.navigation.in_progress"),
  );
  // Its own running publication is progress; the sentence that turns the
  // filer away is kept for another operation's hold.
  await expect(target.getByText(label("desktop.navigation.busy"))).toHaveCount(
    0,
  );
  await target.evaluate(() => window.__releasePublication!());
  await expect(
    target.getByText(label("google_review.publication.published")),
  ).toBeVisible();
  await expect(card(target).getByRole("status")).toHaveCount(0);
  await expect(publish).toBeEnabled();
});
