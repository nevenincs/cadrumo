import { expect, type Page, test } from "@playwright/test";
import { openDeclaration, openFormNotes } from "../support/scenarioModelo";
import { stage, TYPED_06 } from "../support/scenarioModeloWrites";
import { label } from "../support/strings";

// Whatever the form view says comes and goes without moving its boxes: an
// operation in progress, its refusal, its settling, a write whose outcome is
// unknown, edits staged and the form's notes are said in places of fixed
// height (the toolbar's status place, the notes over the pages, the staged
// bar over the pages' foot), so the boxes' region keeps its top edge and its
// height throughout. Every sentence below is fixture text standing in for
// what the backend serves.

const OFFER = "Fixture: work it out again with your current records.";
const REFUSED = "Fixture: the calculation is refused for a reason served here.";

declare global {
  interface Window {
    __steady?: {
      answer: "refuse" | "settle" | "fail";
      release?: () => void;
    };
  }
}

/** Serves the declaration with a calculation offered again, and holds each
 * calculation until the test releases it, answering as `answer` says. */
async function serveHeldCalculation(target: Page) {
  await target.addInitScript(
    ({ offer, refused }) => {
      window.__steady = { answer: "refuse" };
      const wrap = (port: NonNullable<Window["__fixtureModelo"]>) => {
        const form = port.form;
        port.form = async (...args) => ({
          ...(await form(...args)),
          recalculation: { action: "recalculate", words: offer },
        });
        const submit = port.submit;
        port.submit = async (...args) => {
          if (args[0] !== "modelo.work.calculate") return submit(...args);
          await new Promise<void>((release) => {
            window.__steady!.release = release;
          });
          const answer = window.__steady!.answer;
          if (answer === "settle") return submit(...args);
          if (answer === "fail")
            throw Object.assign(new Error("fixture outcome unknown"), {
              code: "unknown",
              operation_id: "steady-unknown",
            });
          return {
            kind: "refused",
            operation_id: "steady-refused",
            revision: 3,
            reason: "REFUSED_FIXTURE",
            detail: {
              detail_version: 1,
              kind: "registered_error",
              error_code: "REFUSED_FIXTURE",
              refusal_words: refused,
              refusal_words_language: "en",
            },
          } as never;
        };
      };
      let current: Window["__fixtureModelo"];
      Object.defineProperty(window, "__fixtureModelo", {
        configurable: true,
        get: () => current,
        set: (port: Window["__fixtureModelo"]) => {
          if (port && port !== current) wrap(port);
          current = port;
        },
      });
    },
    { offer: OFFER, refused: REFUSED },
  );
}

const workspace = (target: Page) => target.locator(".declarations-workspace");
const boxes = (target: Page) => workspace(target).locator("[data-modelo-form]");
const region = (target: Page) =>
  boxes(target).evaluate((element) => {
    const { top, height } = element.getBoundingClientRect();
    return { top: Math.round(top), height: Math.round(height) };
  });
const recalculate = (target: Page) =>
  workspace(target)
    .locator("header")
    .first()
    .locator("[data-header-recalculate]");

async function run(target: Page, answer: "refuse" | "settle" | "fail") {
  await target.evaluate((next) => {
    window.__steady!.answer = next;
  }, answer);
  await recalculate(target).click();
  await expect
    .poll(() => target.evaluate(() => typeof window.__steady!.release))
    .toBe("function");
}

const release = (target: Page) =>
  target.evaluate(() => {
    const open = window.__steady!.release;
    window.__steady!.release = undefined;
    open?.();
  });

for (const size of [
  { width: 1440, height: 1050 },
  { width: 1024, height: 700 },
]) {
  test(`at ${size.width} by ${size.height} statuses come and go without moving or shrinking the boxes`, async ({
    page: target,
  }) => {
    await target.setViewportSize(size);
    await serveHeldCalculation(target);
    await openDeclaration(target, "130", { shape: "edit" });
    await expect(boxes(target)).toBeVisible();
    await expect(recalculate(target)).toBeVisible();
    const steady = await region(target);
    // In the default arrangement the boxes run to the window's bottom.
    expect(
      Math.abs(steady.top + steady.height - size.height),
    ).toBeLessThanOrEqual(1);
    const unmoved = async (what: string) =>
      expect(await region(target), what).toEqual(steady);

    // In progress.
    await run(target, "refuse");
    await expect(recalculate(target)).toBeDisabled();
    await unmoved("while the calculation runs");
    // Refused: the served words are said in the status place.
    await release(target);
    const status = workspace(target).locator("[data-form-status]");
    await expect(status).toContainText(REFUSED);
    await unmoved("with the refusal said");
    // The whole of it opens over the pages and folds again.
    const more = status.locator("[data-form-status-more]");
    if ((await more.count()) > 0) {
      await more.click();
      await expect(status.getByText(REFUSED)).toBeVisible();
      await unmoved("with the whole refusal open");
      await more.click();
    }
    // A write whose outcome is unknown holds the form and says so.
    await run(target, "fail");
    await release(target);
    await expect(status.locator(".modelo-write-hold")).toHaveCount(1);
    await unmoved("with the write's outcome unknown");
  });
}

test("a settled calculation, staged edits and the form's notes leave the boxes where they are", async ({
  page: target,
}) => {
  await target.setViewportSize({ width: 1440, height: 1050 });
  await serveHeldCalculation(target);
  await openDeclaration(target, "130", { shape: "edit" });
  await expect(boxes(target)).toBeVisible();
  const steady = await region(target);
  const unmoved = async (what: string) =>
    expect(await region(target), what).toEqual(steady);

  await run(target, "settle");
  await release(target);
  await expect(recalculate(target)).toBeEnabled();
  await unmoved("after the calculation settled");

  await stage(target, "06", TYPED_06);
  await expect(
    workspace(target).getByRole("button", {
      name: label("workspace.modelo.review.discard"),
    }),
  ).toBeVisible();
  await unmoved("with an edit staged");
  await workspace(target)
    .getByRole("button", { name: label("workspace.modelo.review.discard") })
    .click();
  await unmoved("with the staged edit discarded");

  if ((await workspace(target).locator("[data-form-notes-door]").count()) > 0) {
    await openFormNotes(target);
    await unmoved("with the form's notes open");
    await target.keyboard.press("Escape");
  }
  await unmoved("with the form's notes closed");
});
