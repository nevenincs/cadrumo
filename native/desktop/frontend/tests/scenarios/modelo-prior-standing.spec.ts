import { expect, type Page, test } from "@playwright/test";
import { PRIOR_WORDS } from "../../src/dev/modeloPriorValuesFixture";
import { openFormNotes, openFromDialog } from "../support/scenarioModelo";

// A figure stated for an earlier return says, in the words the form serves
// beside it, whether it decides the carry: it applies while the earlier
// return is not presented here, and is no longer used once that return is
// held. The window draws the served words and adds none; whether a figure
// applies is the served `admitted`, the predicate the calculation reads.

const entries = (target: Page) => target.locator("li[data-prior-entry]");

test("a stated figure says it applies while its earlier return is not presented, and is superseded once held", async ({
  page: target,
}) => {
  await openFromDialog(target, "100", "en", "prior-standing");
  await openFormNotes(target);
  await expect(entries(target)).toHaveCount(2);
  const applies = entries(target).nth(0);
  const superseded = entries(target).nth(1);

  await expect(applies).toHaveAttribute("data-admitted", "true");
  await expect(applies.locator("[data-prior-standing]")).toHaveText(
    PRIOR_WORDS.applies,
  );
  await expect(applies.getByRole("alert")).toHaveCount(0);

  await expect(superseded).toHaveAttribute("data-admitted", "false");
  await expect(superseded.locator("[data-prior-standing]")).toHaveText(
    PRIOR_WORDS.superseded,
  );
  // The held return's words, with the way to it, stay beside the figure.
  await expect(superseded).toContainText(PRIOR_WORDS.refusal);
});

// A carry its held return decides, with nothing stated over it, is told as a
// quiet note; only a stated figure that return supersedes is an alert.
test("a held return with nothing stated over it is a note, not an alert", async ({
  page: target,
}) => {
  await openFromDialog(target, "100", "en", "prior-held");
  await openFormNotes(target);
  const held = entries(target).nth(1);
  await expect(held).toHaveAttribute("data-admitted", "false");
  await expect(held.locator("[data-prior-held]")).toHaveText(
    PRIOR_WORDS.refusal,
  );
  await expect(held.getByRole("alert")).toHaveCount(0);
});

test("a stated figure the held return supersedes stays an alert", async ({
  page: target,
}) => {
  await openFromDialog(target, "100", "en", "prior-standing");
  await openFormNotes(target);
  await expect(entries(target).nth(1).getByRole("alert")).toHaveCount(1);
});
