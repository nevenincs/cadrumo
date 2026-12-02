import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { label } from "../support/strings";
import { seedLayout } from "../support/layout";
import { MODELO_FIXTURES } from "../support/windowFixtures";

// A Modelo 303 whose IVA balance holds its calculation. The form read says so
// in To do before anything is tried, with the door the refusal serves; a
// calculation tried anyway, after the filing answers are given, closes the
// dialog and shows the refusal's own sentence and door; and a declaration
// whose calculation recorded the answers is not asked them again. Every
// sentence here is the backend's; the window words none of them.

type Period = { filing_year: number; code: string };
const SEEDED = JSON.parse(
  readFileSync(new URL("iva-wallet-seed.json", MODELO_FIXTURES), "utf8"),
) as { period: Period };
const HOLD = "Fixture: the carry from the last quarter has no opening balance.";
const DOOR = "Fixture: record the opening balance the carry reads";
const walletWords = (key: string) =>
  label(`workspace.modelo.iva_wallet.${key}`);

declare global {
  interface Window {
    __calculations?: { evidence: unknown }[];
  }
}

/** Serves the scenario's 303 as the backend would for a held carry: the form
 * names the hold, asks the filing answers unless `answered`, and a
 * calculation is refused with the same sentence and step. */
async function serveHeldCarry(page: Page, answered = false) {
  await page.addInitScript(
    ({ period, hold, door, answered }) => {
      const step = {
        kind: "open_iva_wallet_opening_balance" as const,
        modelo: "303",
        filing_year: period.filing_year,
        period_code: period.code,
        words: door,
      };
      const install = () => {
        const port = window.__fixtureModelo;
        if (!port) return void setTimeout(install, 10);
        const form = port.form;
        port.form = async (...args) => ({
          ...(await form(...args)),
          asks_m303_evidence: !answered,
          iva_wallet_hold: { words: hold, next_step: step },
        });
        const submit = port.submit;
        port.submit = async (...args) => {
          if (args[0] !== "modelo.work.calculate") return submit(...args);
          (window.__calculations ??= []).push({
            evidence:
              (args[1] as { ordinary_m303_filing_evidence?: unknown })
                .ordinary_m303_filing_evidence ?? null,
          });
          return {
            kind: "refused",
            operation_id: "carry-held",
            revision: 3,
            reason: "REFUSED_MODELO_IVA_WALLET_RECONCILIATION_BLOCKED",
            detail: {
              detail_version: 1,
              kind: "registered_error",
              error_code: "REFUSED_MODELO_IVA_WALLET_RECONCILIATION_BLOCKED",
              refusal_words: hold,
              refusal_words_language: "en",
              next_step: step,
            },
          } as never;
        };
      };
      install();
    },
    { period: SEEDED.period, hold: HOLD, door: DOOR, answered },
  );
}

async function openForm(page: Page) {
  await seedLayout(page, {
    layout: { agentShown: false, docsShown: true, page: "docs" },
  });
  await page.goto(
    "/scenarios.html?scenario=ledger&latency=0&bar=off&lang=en&modelo=wallet",
  );
  // The rail buttons toggle, and a reloaded window keeps the layout it was left in.
  const rail = page.locator("[data-rail=declarations]");
  await expect(rail).toBeVisible();
  if ((await rail.getAttribute("aria-pressed")) !== "true") await rail.click();
  const grid = page.getByRole("grid", {
    name: label("workspace.declarations.destination.overview"),
  });
  await expect(grid.getByRole("row").nth(1)).toBeVisible({ timeout: 15_000 });
  await page
    .getByRole("searchbox", {
      name: label("desktop.declarations.search.label"),
    })
    .fill("303");
  await grid
    .getByRole("row")
    .filter({ has: page.getByRole("gridcell", { name: "303", exact: true }) })
    .first()
    .dblclick();
  await expect(
    page.getByRole("tab", {
      name: new RegExp(`^${label("desktop.modelo.view.form")}`),
    }),
  ).toBeVisible();
}

async function calculate(page: Page) {
  await page
    .getByRole("button", {
      name: label("workspace.modelo.next_button.calculate"),
    })
    .click();
  const proceed = page.getByRole("button", {
    name: label("workspace.modelo.calculate.at_risk_proceed"),
  });
  if (await proceed.isVisible()) await proceed.click();
}

test("To do names what the IVA balance holds calculating for, and its door opens the entry", async ({
  page,
}) => {
  await serveHeldCarry(page);
  await openForm(page);
  const line = page.locator("[data-todo-iva-wallet]");
  await expect(line).toContainText(HOLD);
  await expect(page.getByText(label("workspace.modelo.todo.none"))).toHaveCount(
    0,
  );
  await line.getByRole("button", { name: DOOR }).click();
  const entry = page.getByRole("dialog", { name: walletWords("title") });
  await expect(entry).toBeVisible();
  await expect(
    entry.getByLabel(walletWords("amount"), { exact: true }),
  ).toBeVisible();
});

test("a refused calculation shows the served sentence and door after the filing answers", async ({
  page,
}) => {
  await serveHeldCarry(page);
  await openForm(page);
  await calculate(page);
  const answers = page.getByRole("dialog", {
    name: label("workspace.modelo.calculate.evidence.title"),
  });
  await expect(answers).toBeVisible();
  // The dialog says the answers are kept only with a calculation.
  await expect(answers).toContainText(
    label("workspace.modelo.calculate.evidence.recorded_with_calculation"),
  );
  await answers
    .getByRole("radio", {
      name: label("workspace.modelo.calculate.evidence.no"),
    })
    .click();
  await answers
    .getByRole("button", {
      name: label("workspace.modelo.calculate.evidence.calculate"),
    })
    .click();
  await expect(answers).toBeHidden();
  const refusal = page.getByRole("status").filter({ hasText: HOLD });
  await expect(refusal).toBeVisible();
  expect(await page.evaluate(() => window.__calculations)).toEqual([
    { evidence: { joint_return_elected: false } },
  ]);
  await refusal.getByRole("button", { name: DOOR, exact: true }).click();
  await expect(
    page.getByRole("dialog", { name: walletWords("title") }),
  ).toBeVisible();

  // The refusal's words belong to the attempt; reopened, the declaration
  // still names the hold in To do from its own read.
  await openForm(page);
  await expect(page.locator("[data-todo-iva-wallet]")).toContainText(HOLD);
  await expect(page.getByText(label("workspace.modelo.todo.none"))).toHaveCount(
    0,
  );
});

test("a declaration whose calculation recorded the answers calculates again without asking them", async ({
  page,
}) => {
  await serveHeldCarry(page, true);
  await openForm(page);
  await calculate(page);
  await expect(
    page.getByRole("status").filter({ hasText: HOLD }),
  ).toBeVisible();
  await expect(
    page.getByRole("dialog", {
      name: label("workspace.modelo.calculate.evidence.title"),
    }),
  ).toHaveCount(0);
  // Nothing is sent from the window: the head's recorded answers are replayed.
  expect(await page.evaluate(() => window.__calculations)).toEqual([
    { evidence: null },
  ]);
});
