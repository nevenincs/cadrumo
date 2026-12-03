import { expect, test, type Page } from "@playwright/test";
import { label } from "../support/strings";
import {
  declarations,
  FILING_FILE,
  list,
  openList,
  rowsOf,
  tab,
  views,
} from "../support/scenarioModelo";
import { calls } from "../support/scenarioModeloWrites";

declare global {
  interface Window {
    __modeloExportRequests?: unknown[];
  }
}

// Pressing the export button must always end in a file or in words: a
// cancelled or lost save dialog, a request that never settles and a read model
// that offers nothing to save each say so, and a wait shows that it is waiting.

const EXPORT = () => label("workspace.modelo.filing.export_again", {}, "en");
const BUSY = () => label("desktop.navigation.in_progress");
const NOT_DONE = () => label("workspace.modelo.outcome.not_done");
/** Why a save dialog's answer led to nothing being sent. */
const CHOICE = (cause: string) =>
  label(`workspace.modelo.outcome.choice_${cause}`);
/** The view's busy notice; the record button's words repeat the same sentence. */
const busyNotice = (target: Page) =>
  target.locator('[data-slot="alert"]').filter({ hasText: BUSY() });

/** Opens the Export and record view of the 130 after `patch` has run on the
 * scenario's modelo port, which the first list read has already created. */
async function openFiling(target: Page, patch: () => void) {
  const grid = await openList(target, { shape: "exported" });
  await target.evaluate(patch);
  const local = list().rows.find(
    (row) => row.modelo === "130" && row.opens_local_work,
  );
  if (!local) throw new Error("no local declaration of 130 is listed");
  await target
    .getByRole("searchbox", {
      name: label("desktop.declarations.search.label", {}, "en"),
    })
    .fill("130");
  await rowsOf(declarations(target, "en"), "130")
    .filter({ hasText: local.period_words ?? local.modelo_title })
    .filter({ hasText: local.state_words })
    .first()
    .dblclick();
  await expect(views(target, "en")).toBeVisible();
  await tab(target, "workspace.modelo.filing.title").click();
  void grid;
}

const exportButton = (target: Page) =>
  target.getByRole("button", { name: EXPORT() });

test("a save dialog closed without a choice says nothing was done, and why", async ({
  page: target,
}) => {
  await openFiling(target, () => {
    window.__fixtureModelo!.saveFile = async () => ({ files: [], refused: 0 });
  });
  await exportButton(target).click();
  await expect(target.getByText(CHOICE("not_made"))).toBeVisible();
  await expect(target.getByText(NOT_DONE())).toHaveCount(0);
  expect(await calls(target, "modelo submit modelo.export")).toHaveLength(0);
});

test("a save dialog whose file is not of the kind saved says nothing was done, and why", async ({
  page: target,
}) => {
  await openFiling(target, () => {
    window.__fixtureModelo!.saveFile = async () => ({ files: [], refused: 1 });
  });
  await exportButton(target).click();
  await expect(target.getByText(CHOICE("wrong_kind"))).toBeVisible();
  await expect(target.getByText(NOT_DONE())).toHaveCount(0);
  expect(await calls(target, "modelo submit modelo.export")).toHaveLength(0);
});

test("a save dialog answer the host cannot use says nothing was done, and why", async ({
  page: target,
}) => {
  await openFiling(target, () => {
    window.__fixtureModelo!.saveFile = async () => {
      throw new Error("the host has no dialog");
    };
  });
  await exportButton(target).click();
  await expect(target.getByText(CHOICE("refused"))).toBeVisible();
  await expect(target.getByText(NOT_DONE())).toHaveCount(0);
  expect(await calls(target, "modelo submit modelo.export")).toHaveLength(0);
});

test("exporting again writes over the file the save dialog named, each time", async ({
  page: target,
}) => {
  await openFiling(target, () => {
    const port = window.__fixtureModelo!;
    const sent: unknown[] = (window.__modeloExportRequests = []);
    const submit = port.submit;
    port.submit = async (definition, payload, ...workUnit) => {
      if (definition === "modelo.export") sent.push(payload);
      return submit(definition, payload, ...workUnit);
    };
  });
  const saved = target.getByText(
    label("workspace.modelo.filing.saved", { name: FILING_FILE }),
  );
  for (let time = 1; time <= 2; time++) {
    await expect(exportButton(target)).toBeEnabled();
    await exportButton(target).click();
    await expect
      .poll(() => calls(target, "modelo submit modelo.export"))
      .toHaveLength(time);
    await expect(saved).toBeVisible();
  }
  await expect(target.getByText(NOT_DONE())).toHaveCount(0);
  // The save dialog asked before replacing a file it named, so each export
  // asks the backend to write over the earlier one rather than refuse it.
  const requests = await target.evaluate(() => window.__modeloExportRequests);
  expect(requests).toHaveLength(2);
  for (const request of requests ?? [])
    expect(request).toMatchObject({ replace_existing: true });
});

test("a save dialog that has not answered shows that it is waiting", async ({
  page: target,
}) => {
  await openFiling(target, () => {
    window.__fixtureModelo!.saveFile = () => new Promise(() => undefined);
  });
  await exportButton(target).click();
  await expect(exportButton(target)).toBeDisabled();
  await expect(busyNotice(target)).toBeVisible();
  await expect(
    exportButton(target).locator('[data-slot="spinner"], [role="progressbar"]'),
  ).not.toHaveCount(0);
});

test("an export that is still running shows that it is waiting", async ({
  page: target,
}) => {
  await openFiling(target, () => {
    const port = window.__fixtureModelo!;
    const running = {
      kind: "running" as const,
      operation_id: "operation-export-running",
      revision: 1,
      cancellable: false,
    };
    const submit = port.submit;
    port.submit = async (...args) => {
      await submit(...args);
      return running;
    };
    port.observe = async () => running;
  });
  await exportButton(target).click();
  await expect(busyNotice(target)).toBeVisible();
  await expect(exportButton(target)).toBeDisabled();
  await expect(
    exportButton(target).locator('[data-slot="spinner"], [role="progressbar"]'),
  ).not.toHaveCount(0);
});

test("a read model that names no file kind to save says nothing was done", async ({
  page: target,
}) => {
  await openFiling(target, () => {
    const port = window.__fixtureModelo!;
    const form = port.form;
    port.form = async (...args) => {
      const read = await form(...args);
      for (const option of read.export_offer?.artefacts ?? [])
        option.save_format = null;
      return read;
    };
  });
  await exportButton(target).click();
  await expect(target.getByText(NOT_DONE())).toBeVisible();
  expect(await calls(target, "modelo saveFile")).toHaveLength(0);
});

test("a read model with no calculation to export says nothing was done", async ({
  page: target,
}) => {
  await openFiling(target, () => {
    const port = window.__fixtureModelo!;
    const form = port.form;
    port.form = async (...args) => {
      const read = await form(...args);
      read.calculation_revision_id = null;
      return read;
    };
  });
  await exportButton(target).click();
  await expect(target.getByText(NOT_DONE())).toBeVisible();
  expect(await calls(target, "modelo saveFile")).toHaveLength(0);
});
