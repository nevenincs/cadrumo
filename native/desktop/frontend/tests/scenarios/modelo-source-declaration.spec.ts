import { expect, type Page, test } from "@playwright/test";
import type { ModeloHelpOutsideFigureV1 } from "../../src/shell/modeloContract/modeloWorkCasillaHelp";
import { label } from "../support/strings";
import {
  boxRow,
  declarations,
  list,
  openDeclaration,
  views,
} from "../support/scenarioModelo";

// A box whose figure is kept in another declaration opens that declaration
// from its details: the one the help card names by its work unit, never the
// list of declarations. Where the card names none, the door opens the list,
// where the filer finds or creates it. The window computes no target; it
// opens what the served card names. The figure is a synthetic placeholder in
// the served shape; the declaration it names is one the seeded list holds.

declare global {
  interface Window {
    __sourceFormReads?: string[];
  }
}

const BOX = "03";
const SYNTHETIC_LABEL = "Synthetic figure kept in an earlier return";

/** Serves box 03's card with one outside figure kept in another return,
 * naming `source` as its declaration (or none), and records every form read. */
async function serveOutsideFigure(target: Page, source: string | null) {
  await target.evaluate(
    ({ box, figureLabel, source }) => {
      const port = window.__fixtureModelo!;
      const help = port.casillaHelp.bind(port);
      const form = port.form.bind(port);
      window.__sourceFormReads = [];
      port.form = async (workUnitId, language) => {
        window.__sourceFormReads!.push(workUnitId);
        return form(workUnitId, language);
      };
      port.casillaHelp = async (request) => {
        const read = await help(request);
        if (request.casillaId !== box) return read;
        const figure: ModeloHelpOutsideFigureV1 = {
          label: figureLabel,
          surface: "declarations",
          casilla_id: null,
          binding_id: "synthetic-earlier-return",
          source_work_unit_id: source,
        };
        return {
          ...read,
          card: {
            ...read.card,
            outside_figures: [...read.card.outside_figures, figure],
          },
        };
      };
    },
    { box: BOX, figureLabel: SYNTHETIC_LABEL, source },
  );
}

async function openFigureDoor(target: Page) {
  await boxRow(target, BOX).click();
  const details = target.locator("[data-modelo-details]:visible");
  const figure = details.locator("li").filter({ hasText: SYNTHETIC_LABEL });
  await figure
    .getByRole("button", {
      name: label("workspace.modelo.surface.open.declarations"),
    })
    .click();
}

test("a figure kept in another declaration opens that declaration, not the list", async ({
  page: target,
}) => {
  const source = list().rows.find(
    (row) => row.modelo === "303" && row.opens_local_work,
  )?.work_unit_id;
  if (!source) throw new Error("the seeded list holds no local 303");
  await openDeclaration(target, "130");
  await serveOutsideFigure(target, source);

  await openFigureDoor(target);

  await expect
    .poll(() => target.evaluate(() => window.__sourceFormReads!.at(-1)))
    .toBe(source);
  await expect(views(target)).toBeVisible();
  await expect(declarations(target, "en")).toHaveCount(0);
});

test("a figure whose declaration the card does not name opens the list", async ({
  page: target,
}) => {
  await openDeclaration(target, "130");
  await serveOutsideFigure(target, null);

  await openFigureDoor(target);

  await expect(declarations(target, "en")).toBeVisible();
  expect(await target.evaluate(() => window.__sourceFormReads!.length)).toBe(0);
});
