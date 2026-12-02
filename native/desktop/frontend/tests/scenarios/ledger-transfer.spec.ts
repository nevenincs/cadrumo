import { expect, test, type Locator, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { label } from "../support/strings";
import { SERVED } from "../support/servedVocabulary";
import { servedPeriodLabel } from "../support/servedPeriods";
import { fixtureYear } from "../../src/dev/fixtureDates";

declare global {
  interface Window {
    __transferGate?: {
      release?: () => void;
      tokens: string[];
      forgotten: string[];
      sends: number;
    };
  }
}

// The Ledger page's Import and Export dialogs over the scenario host's
// made-up ledger: a bank statement previewed and applied exactly as read,
// an invoice book, documents, and an export whose file is chosen last.

const engine = readFileSync(
  fileURLToPath(
    new URL("../../node_modules/axe-core/axe.min.js", import.meta.url),
  ),
  "utf8",
);

const STUDIO = "extracto-cuenta-estudio-2026-10.csv";
const PERSONAL = "extracto-cuenta-personal-2026-10.ofx";
const CARD = "movimientos-tarjeta.pdf";
/** A statement naming an account no own account has, one of a format this
 * installation cannot read, and one whose read the ledger stops. */
const BBVA = "extracto-bbva-2026-10.csv";
const OLD = "extracto-antiguo-2026-10.xls";
const BROKEN = "extracto-roto-2026-10.csv";
/** What an absolute path looks like on any platform. */
const PATH = /(?<![A-Za-z0-9])[A-Za-z]:[\\/](?![\\/])|\/(?:Users|home)\//;

/** The export's own button, with its count or without. */
const SEND = new RegExp(
  `^${label("desktop.ledger.export.send_unknown")}( \\(\\d+\\))?$`,
);
const head = (target: Page) => target.locator(".pane-docs .pane-head");
const importDialog = (target: Page) =>
  target.getByRole("dialog", { name: label("desktop.ledger.import.title") });
const exportDialog = (target: Page) =>
  target.getByRole("dialog", { name: label("desktop.ledger.export.title") });
const button = (scope: Page | Locator, key: string, values = {}) =>
  scope.getByRole("button", { name: label(key, values), exact: true });

/** The ledger with no own account, on the scenario host. */
async function openEmptyLedger(target: Page) {
  await target.goto(
    "/scenarios.html?scenario=ledger&ledger=empty&latency=0&bar=off",
  );
  await target.locator("[data-rail=ledger]").click();
  await expect(target.locator(".ledger-page")).toBeVisible();
}

async function openLedger(target: Page, scheme?: "light" | "dark") {
  if (scheme)
    await target.addInitScript((appearance) => {
      localStorage.setItem(
        "cadrumo-shell-layout",
        JSON.stringify({ prefs: { appearance } }),
      );
    }, scheme);
  await target.goto("/scenarios.html?scenario=ledger&latency=0&bar=off");
  await target.locator("[data-rail=ledger]").click();
  await expect(target.locator(".ledger-page")).toBeVisible();
  await expect(target.locator(".ledger-movements")).toBeVisible();
}

async function openImport(target: Page) {
  await button(head(target), "desktop.ledger.action.import").click();
  const dialog = importDialog(target);
  await expect(dialog).toBeVisible();
  // Focus starts on the step's heading.
  await expect(
    dialog.getByRole("heading", {
      name: label("desktop.ledger.import.heading.what"),
    }),
  ).toBeFocused();
  return dialog;
}

async function chooseKind(dialog: Locator, kind: string) {
  await dialog
    .getByRole("radio", { name: label(`desktop.ledger.import.kind.${kind}`) })
    .click();
}

for (const kind of ["import", "export"] as const) {
  test(`closing ${kind} while its native picker waits releases late file tokens`, async ({
    page: target,
  }) => {
    await openLedger(target);
    await target.evaluate(() => {
      const gate = (window.__transferGate = {
        tokens: [] as string[],
        forgotten: [] as string[],
        sends: 0,
      } as NonNullable<Window["__transferGate"]>);
      window.__fixtureLedgerFiles = {
        forgotten: (tokens) => {
          gate.forgotten.push(...tokens);
        },
        picked: async (answer) => {
          gate.tokens.push(...answer.files.map((file) => file.token));
          await new Promise<void>((resolve) => {
            gate.release = resolve;
          });
          return answer;
        },
      };
    });
    await button(head(target), `desktop.ledger.action.${kind}`).click();
    const dialog =
      kind === "import" ? importDialog(target) : exportDialog(target);
    await button(
      dialog,
      `desktop.ledger.${kind}.${kind === "import" ? "choose_files" : "choose_file"}`,
    ).click();
    await expect
      .poll(() =>
        target.evaluate(() => Boolean(window.__transferGate?.release)),
      )
      .toBe(true);
    await button(dialog, `desktop.ledger.${kind}.cancel`).click();
    await expect(dialog).toHaveCount(0);
    await target.evaluate(() => window.__transferGate!.release!());
    await expect
      .poll(() =>
        target.evaluate(() => {
          const gate = window.__transferGate!;
          return (
            gate.tokens.length > 0 &&
            gate.tokens.every((token) => gate.forgotten.includes(token))
          );
        }),
      )
      .toBe(true);
    await button(head(target), `desktop.ledger.action.${kind}`).click();
    if (kind === "export")
      await expect(dialog.locator(".ledger-export-file")).toHaveText(
        label("desktop.ledger.export.no_file"),
      );
    else
      await expect(
        dialog
          .getByRole("list", { name: label("desktop.ledger.import.chosen") })
          .getByRole("listitem"),
      ).toHaveCount(0);
  });
}

for (const outcome of ["settled", "unknown"] as const) {
  test(`a pending ${outcome} export keeps its destination and cannot be dismissed`, async ({
    page: target,
  }) => {
    await openLedger(target);
    await target.evaluate((outcome) => {
      const port = window.__fixtureLedger!;
      const gate = (window.__transferGate = {
        tokens: [] as string[],
        forgotten: [] as string[],
        sends: 0,
      } as NonNullable<Window["__transferGate"]>);
      const submit = port.submit;
      window.__fixtureLedgerFiles = {
        forgotten: (tokens) => {
          gate.forgotten.push(...tokens);
        },
      };
      port.submit = async (definition, payload) => {
        if (definition === "ledger.export") {
          gate.sends++;
          await new Promise<void>((resolve) => {
            gate.release = resolve;
          });
        }
        return submit(definition, payload);
      };
      if (outcome === "unknown")
        window.__scenarioLedger!.nextWrites(["unknown"]);
    }, outcome);
    await button(head(target), "desktop.ledger.action.export").click();
    const dialog = exportDialog(target);
    await button(dialog, "desktop.ledger.export.choose_file").click();
    await expect(dialog.locator(".ledger-export-file")).toHaveText(/\.csv$/);
    const destination = await dialog.locator(".ledger-export-file").innerText();
    await dialog.locator(".ledger-export-send").click();
    await expect
      .poll(() => target.evaluate(() => window.__transferGate?.sends))
      .toBe(1);
    await expect(button(dialog, "desktop.ledger.export.cancel")).toBeDisabled();
    await expect(
      button(dialog, "desktop.ledger.export.change_file"),
    ).toBeDisabled();
    await target.keyboard.press("Escape");
    await expect(dialog).toBeVisible();
    await button(dialog, "desktop.ledger.export.close").click();
    await expect(dialog).toBeVisible();
    await expect(dialog.locator(".ledger-export-file")).toHaveText(destination);
    expect(
      await target.evaluate(() => window.__transferGate!.forgotten),
    ).toEqual([]);
    await target.evaluate(() => window.__transferGate!.release!());
    await expect(dialog).toContainText(
      label(
        `desktop.ledger.export.${outcome === "settled" ? "done" : "unknown"}`,
      ),
    );
    if (outcome === "unknown") {
      await button(dialog, "desktop.ledger.export.cancel").click();
      await expect(target.locator(".ledger-paused")).toBeVisible();
      expect(
        await target.evaluate(() => window.__transferGate!.forgotten),
      ).toEqual([]);
    }
  });
}

const fileRow = (dialog: Locator, name: string) =>
  dialog.getByRole("listitem").filter({ hasText: name });

async function previewStatements(target: Page) {
  const dialog = await openImport(target);
  await button(dialog, "desktop.ledger.import.choose_files").click();
  await expect(
    dialog.getByText(label("desktop.ledger.import.left_out", { count: 1 })),
  ).toBeVisible();
  await expect(
    dialog
      .getByRole("list", { name: label("desktop.ledger.import.chosen") })
      .getByRole("listitem"),
  ).toHaveCount(3);
  await button(dialog, "desktop.ledger.import.preview").click();
  await expect(
    dialog.getByRole("heading", {
      name: label("desktop.ledger.import.heading.preview"),
    }),
  ).toBeFocused();
  await expect(fileRow(dialog, STUDIO)).toContainText(
    label("desktop.ledger.import.file_counts", {
      rows: 14,
      fresh: 14,
      skipped: 0,
    }),
  );
  return dialog;
}

async function audit(target: Page) {
  await target.evaluate(engine);
  return target.evaluate(async () => {
    const axe = (
      window as unknown as {
        axe: {
          run(
            context: unknown,
            options: unknown,
          ): Promise<{
            violations: { id: string; nodes: { target: string[] }[] }[];
          }>;
        };
      }
    ).axe;
    const result = await axe.run(
      { exclude: [[".docs-frame"], [".xterm"]] },
      { resultTypes: ["violations"] },
    );
    return result.violations.map((violation) => ({
      id: violation.id,
      nodes: violation.nodes.map((node) => node.target.join(" ")),
    }));
  });
}

async function noPathShown(target: Page) {
  const shown = await target.evaluate(
    () => `${document.body.innerText}\n${document.body.outerHTML}`,
  );
  expect(shown).not.toMatch(PATH);
}

test("a bank statement is previewed per file, applied as previewed, and a changed file is refused", async ({
  page: target,
}) => {
  await openLedger(target);
  const dialog = await previewStatements(target);

  // The statement that names no account waits for a choice; the one whose
  // rows name a registered account says so; the unreadable one is refused.
  const studioAccount = fileRow(dialog, STUDIO).getByRole("combobox", {
    name: label("desktop.ledger.import.account"),
  });
  await expect(studioAccount).toHaveValue("");
  // A detected account is the same choice, made already and changeable.
  const personalAccount = fileRow(dialog, PERSONAL).getByRole("combobox", {
    name: label("desktop.ledger.import.account"),
  });
  await expect(personalAccount).toHaveAccessibleDescription(
    label("desktop.ledger.import.account_detected"),
  );
  await expect(personalAccount.locator("option:checked")).toHaveText(
    /Cuenta personal/,
  );
  // The account the file names is shown by its mask beside the choice.
  await expect(fileRow(dialog, PERSONAL)).toContainText(
    label("desktop.ledger.import.account_names", { account: "ES**8810" }),
  );
  await expect(fileRow(dialog, CARD)).toContainText(
    label("desktop.ledger.import.refusal.transaction_validation"),
  );
  // Likely duplicates are a glyph and a count, their words in a popover.
  const duplicates = fileRow(dialog, STUDIO).getByRole("button", {
    name: label("desktop.ledger.import.duplicates_chip", { count: 2 }),
  });
  // Marked with the copy glyph the grid and the strip use, not readiness's.
  await expect(duplicates.locator("[data-icon=copy]")).toHaveCount(1);
  await duplicates.click();
  await expect(
    target.getByRole("dialog", {
      name: label("desktop.ledger.import.duplicates_chip", { count: 2 }),
    }),
  ).toContainText(label("desktop.ledger.import.duplicates_note"));
  await target.keyboard.press("Escape");
  await expect(dialog).toBeVisible();
  const apply = button(dialog, "desktop.ledger.import.apply_files", {
    count: 2,
  });
  await expect(apply).toBeDisabled();
  await expect(
    dialog.getByText(label("desktop.ledger.import.choose_accounts")),
  ).toBeVisible();
  await studioAccount.selectOption({ label: "Cuenta del estudio · ES**1234" });
  await expect(apply).toBeEnabled();
  await noPathShown(target);

  // The OFX changes on disk after its preview: it is refused, the other
  // file imports, and the changed one is previewed again before it imports.
  await target.evaluate(
    (name) => window.__scenarioLedger!.changeFile(name),
    PERSONAL,
  );
  await apply.click();
  await expect(
    dialog.getByRole("heading", {
      name: label("desktop.ledger.import.heading.result"),
    }),
  ).toBeFocused();
  await expect(fileRow(dialog, PERSONAL)).toContainText(
    label("desktop.ledger.import.refusal.source_changed"),
  );
  await expect(fileRow(dialog, STUDIO)).toContainText(
    label("desktop.ledger.import.file_imported", { fresh: 14, skipped: 0 }),
  );
  await expect(
    dialog.getByText(label("desktop.ledger.import.imported", { count: 14 })),
  ).toBeVisible();
  await button(dialog, "desktop.ledger.import.preview_again").click();
  await expect(
    dialog
      .getByRole("list", { name: label("desktop.ledger.import.files") })
      .getByRole("listitem"),
  ).toHaveCount(1);
  await expect(fileRow(dialog, PERSONAL)).toContainText(
    label("desktop.ledger.import.account_detected"),
  );
  await button(dialog, "desktop.ledger.import.apply_files", {
    count: 1,
  }).click();
  await expect(fileRow(dialog, PERSONAL)).toContainText(
    label("desktop.ledger.import.file_imported", { fresh: 9, skipped: 0 }),
  );
  await button(dialog, "desktop.ledger.import.done").click();
  await expect(dialog).toBeHidden();

  // Importing the same files again brings nothing new.
  const again = await previewStatements(target);
  await fileRow(again, STUDIO)
    .getByRole("combobox", { name: label("desktop.ledger.import.account") })
    .selectOption({ label: "Cuenta del estudio · ES**1234" });
  await expect(fileRow(again, STUDIO)).toContainText(
    label("desktop.ledger.import.file_counts", {
      rows: 14,
      fresh: 0,
      skipped: 14,
    }),
  );
  await expect(
    again.getByText(label("desktop.ledger.import.nothing_new_note")),
  ).toBeVisible();
  await expect(
    button(again, "desktop.ledger.import.nothing_new"),
  ).toBeDisabled();
});

test("the accepted formats and the dialog's kinds both come from the served vocabulary", async ({
  page: target,
}) => {
  await openLedger(target);
  await target.evaluate(() => {
    const asked: (string[] | null)[] = [];
    (window as unknown as { __asked: typeof asked }).__asked = asked;
    window.__fixtureLedgerFiles = {
      asked: (purpose, kinds) => {
        if (purpose === "bank_statements") asked.push(kinds && [...kinds]);
      },
    };
  });
  const dialog = await openImport(target);
  // The hint names exactly the served formats, so OFX only where served.
  const named = SERVED.importFormats.filter((format) => format !== "auto");
  const hint = dialog.locator("p", { hasText: "128" }).first();
  for (const format of ["ofx", "qfx"]) {
    const words = label(`desktop.ledger.import.provider.${format}`);
    if (named.includes(format)) await expect(hint).toContainText(words);
    else await expect(hint).not.toContainText(words);
  }
  // The picker and the drop are asked for the served extensions alone.
  await button(dialog, "desktop.ledger.import.choose_files").click();
  const asked = await target.evaluate(
    () => (window as unknown as { __asked: (string[] | null)[] }).__asked,
  );
  expect(asked.length).toBeGreaterThan(0);
  for (const kinds of asked)
    expect(kinds).toEqual([...SERVED.importExtensions]);
  expect(SERVED.importExtensions.includes("ofx")).toBe(
    SERVED.importFormats.includes("ofx"),
  );
});

test("a statement naming an account no one registered offers to register it, and the import does", async ({
  page: target,
}) => {
  await openEmptyLedger(target);
  const dialog = await openImport(target);
  await target.evaluate((name) => window.__scenarioLedger!.drop([name]), BBVA);
  await expect(
    dialog
      .getByRole("list", { name: label("desktop.ledger.import.chosen") })
      .getByRole("listitem"),
  ).toHaveCount(1);
  await button(dialog, "desktop.ledger.import.preview").click();
  const row = fileRow(dialog, BBVA);
  await expect(row).toContainText(
    label("desktop.ledger.import.account_names", { account: "ES**1332" }),
  );
  const account = row.getByRole("combobox", {
    name: label("desktop.ledger.import.account"),
  });
  // Registering is the choice already made; no account is the other.
  const register = label("desktop.ledger.import.account_register", {
    account: "ES**1332",
  });
  await expect(account.locator("option:checked")).toHaveText(register);
  await expect(account.locator("option:not([disabled])")).toHaveText([
    register,
    label("desktop.ledger.import.no_account"),
  ]);
  await button(dialog, "desktop.ledger.import.apply_files", {
    count: 1,
  }).click();
  await expect(row).toContainText(
    label("desktop.ledger.import.file_imported", { fresh: 7, skipped: 0 }),
  );
  await button(dialog, "desktop.ledger.import.done").click();

  // The account is registered now: the same statement names it as detected.
  const again = await openImport(target);
  await target.evaluate((name) => window.__scenarioLedger!.drop([name]), BBVA);
  await button(again, "desktop.ledger.import.preview").click();
  const bound = fileRow(again, BBVA).getByRole("combobox", {
    name: label("desktop.ledger.import.account"),
  });
  await expect(bound).toHaveAccessibleDescription(
    label("desktop.ledger.import.account_detected"),
  );
  await expect(bound.locator("option:checked")).toHaveText(/ES\*\*1332/);
});

test("registering a statement's account is previewed as the rows it binds, the result says it registered, and a pick of no account stays possible", async ({
  page: target,
}) => {
  await openEmptyLedger(target);
  // The statement imported once with no account: its rows are in the ledger
  // unbound.
  const first = await openImport(target);
  await target.evaluate((name) => window.__scenarioLedger!.drop([name]), BBVA);
  await button(first, "desktop.ledger.import.preview").click();
  await fileRow(first, BBVA)
    .getByRole("combobox", { name: label("desktop.ledger.import.account") })
    .selectOption({ label: label("desktop.ledger.import.no_account") });
  await button(first, "desktop.ledger.import.apply_files", {
    count: 1,
  }).click();
  await expect(fileRow(first, BBVA)).toContainText(
    label("desktop.ledger.import.file_imported", { fresh: 7, skipped: 0 }),
  );
  await button(first, "desktop.ledger.import.done").click();

  // Again: registering binds the rows to the new account, so they are new
  // rows beside the unbound ones, each a likely duplicate of its twin.
  const dialog = await openImport(target);
  await target.evaluate((name) => window.__scenarioLedger!.drop([name]), BBVA);
  await button(dialog, "desktop.ledger.import.preview").click();
  const row = fileRow(dialog, BBVA);
  const account = row.getByRole("combobox", {
    name: label("desktop.ledger.import.account"),
  });
  await expect(account.locator("option:checked")).toHaveText(
    label("desktop.ledger.import.account_register", { account: "ES**1332" }),
  );
  await expect(row).toContainText(
    label("desktop.ledger.import.file_counts", {
      rows: 7,
      fresh: 7,
      skipped: 0,
    }),
  );
  await expect(
    row.getByRole("button", {
      name: label("desktop.ledger.import.duplicates_chip", { count: 7 }),
    }),
  ).toBeVisible();
  // With no account the same rows are all in the ledger already.
  await account.selectOption({
    label: label("desktop.ledger.import.no_account"),
  });
  await expect(row).toContainText(
    label("desktop.ledger.import.file_counts", {
      rows: 7,
      fresh: 0,
      skipped: 7,
    }),
  );
  await expect(
    button(dialog, "desktop.ledger.import.nothing_new"),
  ).toBeDisabled();
  // Registering is chosen again and sent, and the result says so.
  await account.selectOption({
    label: label("desktop.ledger.import.account_register", {
      account: "ES**1332",
    }),
  });
  await button(dialog, "desktop.ledger.import.apply_files", {
    count: 1,
  }).click();
  await expect(row).toContainText(
    label("desktop.ledger.import.file_imported", { fresh: 7, skipped: 0 }),
  );
  await expect(row).toContainText(
    label("desktop.ledger.import.account_registered", { account: "ES**1332" }),
  );
});

test("the preview lists every row it read, with the sentido, the amount and what the import does with it", async ({
  page: target,
}) => {
  await openLedger(target);
  const dialog = await previewStatements(target);
  const rows = fileRow(dialog, STUDIO).getByRole("table", {
    name: label("desktop.ledger.import.preview_rows"),
  });
  // A header and one line for each of the 14 rows the counts name.
  await expect(rows.getByRole("row")).toHaveCount(15);
  await expect(
    rows.getByRole("columnheader", {
      name: label("desktop.ledger.column.direction"),
    }),
  ).toBeVisible();
  await expect(rows).toContainText(
    label("desktop.ledger.import.row_outcome.new"),
  );
  await noPathShown(target);
});

test("a statement with no account to register keeps the explicit choice, and a failed preview says why", async ({
  page: target,
}) => {
  await openEmptyLedger(target);
  const dialog = await openImport(target);
  await target.evaluate(
    (names) => window.__scenarioLedger!.drop(names),
    [STUDIO, BROKEN],
  );
  await button(dialog, "desktop.ledger.import.preview").click();
  // The choice and its reason are two facts with the separator between
  // them, never glued into one word.
  await expect(fileRow(dialog, STUDIO)).toContainText(
    label("desktop.ledger.import.no_account") +
      label("desktop.compose.facts", { head: "", tail: "" }) +
      label("desktop.ledger.import.account_no_accounts"),
  );
  await expect(fileRow(dialog, STUDIO).getByRole("combobox")).toHaveCount(0);
  // The failed preview names a reason after its lead, never a bare lead.
  await expect(fileRow(dialog, BROKEN)).toContainText(
    `${label("desktop.ledger.import.preview_failed")} ${label("desktop.ledger.import.failure.other")}`,
  );
  // With no account to choose, the way to one is offered and says where it
  // leads: the own accounts, where one is added by hand.
  const add = button(
    fileRow(dialog, STUDIO),
    "desktop.ledger.import.account_add",
  );
  await expect(add).toHaveAccessibleDescription(
    label("desktop.ledger.import.account_add_note"),
  );
  await add.click();
  await expect(dialog).toBeHidden();
  await expect(
    target.getByRole("tab", {
      name: label("desktop.ledger.registers.area.accounts"),
      selected: true,
    }),
  ).toBeVisible();
});

test("a file already fully in the ledger is not sent, and the result still counts and lists it", async ({
  page: target,
}) => {
  await openLedger(target);
  const first = await previewStatements(target);
  await fileRow(first, STUDIO)
    .getByRole("combobox", { name: label("desktop.ledger.import.account") })
    .selectOption({ label: "Cuenta del estudio · ES**1234" });
  await button(first, "desktop.ledger.import.apply_files", {
    count: 2,
  }).click();
  await button(first, "desktop.ledger.import.done").click();

  // The same files again, with one new statement: only that one is sent.
  const dialog = await openImport(target);
  await button(dialog, "desktop.ledger.import.choose_files").click();
  await target.evaluate((name) => window.__scenarioLedger!.drop([name]), BBVA);
  await button(dialog, "desktop.ledger.import.preview").click();
  await fileRow(dialog, STUDIO)
    .getByRole("combobox", { name: label("desktop.ledger.import.account") })
    .selectOption({ label: "Cuenta del estudio · ES**1234" });
  await button(dialog, "desktop.ledger.import.apply_files", {
    count: 1,
  }).click();
  await expect(
    dialog.getByText(label("desktop.ledger.import.imported", { count: 7 })),
  ).toBeVisible();
  // Its 14 and the personal statement's 9 rows already there are counted;
  // the flagged count that follows depends on the made-up ledger's days.
  await expect(dialog).toContainText(
    label("desktop.ledger.import.imported_note", {
      skipped: 23,
      flagged: "@",
    }).split("@")[0]!,
  );
  await expect(fileRow(dialog, STUDIO)).toContainText(
    label("desktop.ledger.import.file_skipped", { skipped: 14 }),
  );
  await expect(fileRow(dialog, PERSONAL)).toContainText(
    label("desktop.ledger.import.file_skipped", { skipped: 9 }),
  );
});

test("a format this installation cannot read is refused in its own words", async ({
  page: target,
}) => {
  await openLedger(target);
  const dialog = await openImport(target);
  await target.evaluate((name) => window.__scenarioLedger!.drop([name]), OLD);
  await button(dialog, "desktop.ledger.import.preview").click();
  await expect(fileRow(dialog, OLD)).toContainText(
    label("desktop.ledger.import.refusal.format_not_installed"),
  );
});

test("likely duplicates are imported and compared with the movement already in the ledger", async ({
  page: target,
}) => {
  await openLedger(target);
  const dialog = await previewStatements(target);
  await fileRow(dialog, STUDIO)
    .getByRole("combobox", { name: label("desktop.ledger.import.account") })
    .selectOption({ label: label("desktop.ledger.import.no_account") });
  await button(dialog, "desktop.ledger.import.apply_files", {
    count: 2,
  }).click();
  const flagged = dialog.getByRole("region", {
    name: label("desktop.ledger.import.duplicates"),
  });
  await expect(flagged.getByRole("listitem")).toHaveCount(2);
  await flagged
    .getByRole("button", { name: label("desktop.ledger.import.compare") })
    .first()
    .click();
  const compare = target.getByRole("dialog", {
    name: label("desktop.ledger.import.compare_title"),
  });
  await expect(compare).toBeVisible();
  await expect(compare).toContainText(
    label("desktop.ledger.import.compare_imported"),
  );
  await expect(compare).toContainText(
    label("desktop.ledger.import.compare_existing"),
  );
  // The existing movement sits on the same day with the same amount.
  await expect(compare.locator(".bg-accent").nth(1)).toBeVisible();
  await expect(compare).not.toContainText(
    label("desktop.ledger.import.compare_none"),
  );
  await target.keyboard.press("Escape");
  await expect(compare).toBeHidden();
  await expect(dialog).toBeVisible();

  // The imported movements are shown in the period that holds their days,
  // at the cadence the page showed: its quarter, not their month.
  await button(dialog, "desktop.ledger.import.show_imported").click();
  await expect(dialog).toBeHidden();
  await expect(head(target).locator(".ledger-period")).toHaveText(
    servedPeriodLabel(fixtureYear, "4T"),
  );
  await expect(target.locator(".ledger-shown-import")).toBeVisible();
  await noPathShown(target);
});

test("showing the imported movements never flashes an empty or hidden state and selects nothing", async ({
  page: target,
}) => {
  // Reads take time here, so the scope read the import filter makes is
  // pending long enough for a false state to be drawn.
  await target.goto("/scenarios.html?scenario=ledger&latency=300&bar=off");
  await target.locator("[data-rail=ledger]").click();
  await expect(target.locator(".ledger-movements")).toBeVisible();
  const dialog = await previewStatements(target);
  await fileRow(dialog, STUDIO)
    .getByRole("combobox", { name: label("desktop.ledger.import.account") })
    .selectOption({ label: label("desktop.ledger.import.no_account") });
  await button(dialog, "desktop.ledger.import.apply_files", {
    count: 2,
  }).click();
  await expect(
    dialog.getByRole("region", {
      name: label("desktop.ledger.import.duplicates"),
    }),
  ).toBeVisible();

  // The count's wording with its numbers left open, as patterns the page
  // tests: a selection of any size and a count of none shown are both false
  // while the import's movements are still being asked for.
  const NUMBER = "888888";
  const pattern = (text: string) =>
    text
      .replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
      .replace(new RegExp(NUMBER, "g"), "\\d+");
  const falseCounts = [
    label("desktop.ledger.selected_one"),
    label("desktop.ledger.selected", { count: NUMBER }),
    label("desktop.ledger.shown_of", { shown: 0, total: NUMBER }),
  ].map(pattern);
  await target.evaluate((countWords) => {
    const seen: string[] = [];
    const words = new RegExp(countWords.join("|"));
    const look = () => {
      if (document.querySelector(".ledger-filtered-empty"))
        seen.push("empty state");
      if (document.querySelector(".ledger-hidden-selection"))
        seen.push("hidden selection");
      if (document.querySelector("[role=grid] [aria-selected=true]"))
        seen.push("selected row");
      const note = document.querySelector(".ledger-count");
      if (note && words.test(note.textContent ?? ""))
        seen.push(`count ${note.textContent}`);
    };
    new MutationObserver(look).observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      characterData: true,
    });
    (window as unknown as { __flashed: string[] }).__flashed = seen;
  }, falseCounts);

  await button(dialog, "desktop.ledger.import.show_imported").click();
  await expect(dialog).toBeHidden();
  await expect(target.locator(".ledger-shown-import")).toBeVisible();
  const rows = target.locator(".ledger-page [role=grid] [data-kind=data]");
  await expect(rows.first()).toBeVisible();
  // The scope read has answered once the settling note is gone.
  await expect(
    target.getByText(label("desktop.ledger.filters.reading")),
  ).toHaveCount(0);
  await expect(rows.first()).toBeVisible();
  await expect(
    target.locator(".ledger-page [role=grid] [aria-selected=true]"),
  ).toHaveCount(0);
  await expect(target.locator(".ledger-count")).not.toContainText(
    label("desktop.ledger.selected_one"),
  );
  expect(
    await target.evaluate(
      () => (window as unknown as { __flashed: string[] }).__flashed,
    ),
  ).toEqual([]);
  // The keyboard is on the first imported movement's description, which is
  // focused, not selected.
  await expect(target.locator("[role=gridcell]:focus")).toHaveAttribute(
    "data-column",
    "description",
  );
});

const RECEIVED = "libro-facturas-recibidas-2026.xlsx";
const ISSUED = "libro-facturas-emitidas-2026.csv";
const EMPTY = "libro-facturas-vacio-2026.csv";
/** The headers of the received book, each with the role it is given by
 * hand; the last column is left unused. */
const RECEIVED_ROLES: [string, string][] = [
  ["Nº registro", "invoice_number"],
  ["Fecha asiento", "invoice_date"],
  ["Proveedor", "counterparty_name"],
  ["CIF proveedor", "counterparty_nif"],
  ["Base", "taxable_base"],
  ["Tipo", "iva_rate"],
];
const role = (key: string) => label(`desktop.ledger.import.role.${key}`);
const columnSelect = (dialog: Locator, header: string) =>
  dialog.getByRole("combobox", { name: header, exact: true });

/** Previews the book `name` as invoices received. */
async function previewBook(target: Page, name: string) {
  const dialog = await openImport(target);
  await chooseKind(dialog, "book");
  if (name === RECEIVED)
    await button(dialog, "desktop.ledger.import.choose_file").click();
  else
    await target.evaluate(
      (dropped) => window.__scenarioLedger!.drop([dropped]),
      name,
    );
  await expect(dialog).toContainText(name);
  await dialog
    .getByRole("radio", { name: label("desktop.ledger.import.kind_received") })
    .click();
  await button(dialog, "desktop.ledger.import.preview").click();
  return dialog;
}

test("an invoice book is read by column, and what is missing is assigned by hand", async ({
  page: target,
}) => {
  await openLedger(target);
  const dialog = await openImport(target);
  await chooseKind(dialog, "book");
  await button(dialog, "desktop.ledger.import.choose_file").click();
  await expect(dialog).toContainText(RECEIVED);
  const preview = button(dialog, "desktop.ledger.import.preview");
  // The book's kind has no default.
  await expect(preview).toBeDisabled();
  await dialog
    .getByRole("radio", { name: label("desktop.ledger.import.kind_received") })
    .click();
  const country = dialog.getByRole("combobox", {
    name: label("desktop.ledger.import.country"),
  });
  await expect(country).toHaveValue("");
  await country.fill("e");
  await expect(preview).toBeDisabled();
  await country.fill("es");
  // Left, the field shows the code it holds with its name in the window's
  // language, which in English is Spain.
  await country.blur();
  await expect(country).toHaveValue("ES · Spain");
  await preview.click();

  // Headers that match nothing and a local AI that cannot be asked: every
  // column is listed with its meaning unassigned, and the import waits.
  const columns = dialog.getByRole("table", {
    name: label("desktop.ledger.import.book_columns"),
  });
  await expect(columns.getByRole("row")).toHaveCount(8);
  await expect(dialog).toContainText(
    label("desktop.ledger.import.book_rows", { rows: 6 }),
  );
  await expect(dialog).toContainText(
    label("desktop.ledger.import.book_reader_unavailable"),
  );
  const missing = dialog.locator(".ledger-import-book-missing");
  await expect(missing).toContainText(role("invoice_number"));
  await expect(missing).toContainText(role("iva_rate"));
  const apply = button(dialog, "desktop.ledger.import.apply_book");
  await expect(apply).toBeDisabled();
  await expect(columnSelect(dialog, "Base")).toHaveValue("unmapped");
  await expect(columns).toContainText(
    label("desktop.ledger.import.role_source.unmapped"),
  );

  // Giving a meaning to a column is the person's choice, and a meaning
  // belongs to one column: giving it to another frees the first.
  await columnSelect(dialog, "Base").selectOption("taxable_base");
  await expect(columns.getByRole("row").nth(5)).toContainText(
    label("desktop.ledger.import.role_source.operator"),
  );
  await columnSelect(dialog, "Tipo").selectOption("taxable_base");
  await expect(columnSelect(dialog, "Base")).toHaveValue("unmapped");
  await expect(columnSelect(dialog, "Tipo")).toHaveValue("taxable_base");
  for (const [header, assigned] of RECEIVED_ROLES)
    await columnSelect(dialog, header).selectOption(assigned);
  await expect(missing).toHaveCount(0);
  await expect(apply).toBeEnabled();

  // The import sends each column's meaning and the digest it read: the
  // unused column is the only one reported, and the rows the ledger does
  // not accept are listed with their reasons.
  await apply.click();
  await expect(
    dialog.getByText(label("desktop.ledger.import.book_created", { count: 4 })),
  ).toBeVisible();
  const refused = dialog.getByRole("table", {
    name: label("desktop.ledger.import.refused_rows"),
  });
  await expect(refused.getByRole("row")).toHaveCount(2);
  await expect(refused.getByRole("row").nth(1)).toContainText("5");
  await expect(refused).toContainText(
    "B0000004 is not a valid tax identification number.",
  );
  await expect(dialog).toContainText(
    label("desktop.ledger.import.unmapped", { columns: "Observaciones" }),
  );
  await noPathShown(target);
});

test("a book whose columns are named as the import expects previews with nothing to assign", async ({
  page: target,
}) => {
  await openLedger(target);
  const dialog = await previewBook(target, ISSUED);
  const columns = dialog.getByRole("table", {
    name: label("desktop.ledger.import.book_columns"),
  });
  await expect(columns.getByRole("row")).toHaveCount(8);
  await expect(columns).toContainText(
    label("desktop.ledger.import.role_source.exact"),
  );
  // The local AI placed the one column the import has no name for.
  await expect(columnSelect(dialog, "Observaciones")).toHaveValue("notes");
  await expect(columns.getByRole("row").nth(7)).toContainText(
    label("desktop.ledger.import.role_source.model"),
  );
  await expect(dialog.locator(".ledger-import-book-missing")).toHaveCount(0);
  await expect(dialog.locator(".ledger-import-book-reader")).toHaveCount(0);
  await button(dialog, "desktop.ledger.import.apply_book").click();
  await expect(
    dialog.getByText(label("desktop.ledger.import.book_created", { count: 5 })),
  ).toBeVisible();
});

test("a book the ledger refuses says why, once, and can be read again", async ({
  page: target,
}) => {
  await openLedger(target);
  const dialog = await previewBook(target, EMPTY);
  await button(dialog, "desktop.ledger.import.apply_book").click();
  const alert = dialog.getByRole("alert");
  await expect(alert).toHaveCount(1);
  await expect(alert).toContainText(
    label("desktop.ledger.import.book_refused"),
  );
  await expect(alert).toContainText(
    "The book holds no invoice rows under its columns: invoice_number, invoice_date, counterparty_name, counterparty_nif, taxable_base, iva_rate.",
  );
  await expect(
    dialog.getByText(label("desktop.ledger.import.book_refused")),
  ).toHaveCount(1);
  await expect(
    button(dialog, "desktop.ledger.import.preview_again"),
  ).toBeVisible();
});

test("a book that changed after its preview is refused in words, and read again on request", async ({
  page: target,
}) => {
  await openLedger(target);
  const dialog = await previewBook(target, ISSUED);
  await target.evaluate(
    (name) => window.__scenarioLedger!.changeFile(name),
    ISSUED,
  );
  await button(dialog, "desktop.ledger.import.apply_book").click();
  await expect(dialog.getByRole("alert")).toContainText(
    "The file changed after the preview. Preview it again.",
  );
  await button(dialog, "desktop.ledger.import.preview_again").click();
  await expect(
    button(dialog, "desktop.ledger.import.apply_book"),
  ).toBeEnabled();
});

test("a book import stopped without words of its own still says something", async ({
  page: target,
}) => {
  await openLedger(target);
  const dialog = await previewBook(target, ISSUED);
  await target.evaluate(() => window.__scenarioLedger!.nextWrites(["refused"]));
  await button(dialog, "desktop.ledger.import.apply_book").click();
  const alert = dialog.getByRole("alert");
  await expect(alert).toContainText(
    label("desktop.ledger.import.book_refused"),
  );
  await expect(alert).toContainText(
    label("desktop.ledger.import.failure.other"),
  );
});

test("documents are added as evidence and a drop on the window adds files", async ({
  page: target,
}) => {
  await openLedger(target);
  const dialog = await openImport(target);
  await chooseKind(dialog, "documents");
  await expect(dialog).toContainText(
    label("desktop.ledger.import.accepts.documents"),
  );
  await button(dialog, "desktop.ledger.import.choose_files").click();
  await expect(dialog).toContainText("factura-estudio-lumen.xml");
  await target.evaluate(() =>
    window.__scenarioLedger!.drop(["ticket-taxi-0912.png", "notas.docx"]),
  );
  const chosen = dialog.getByRole("list", {
    name: label("desktop.ledger.import.chosen"),
  });
  await expect(chosen.getByRole("listitem")).toHaveCount(4);
  await expect(
    dialog.getByText(label("desktop.ledger.import.left_out", { count: 1 })),
  ).toBeVisible();
  const preview = button(dialog, "desktop.ledger.import.preview");
  await expect(preview).toBeDisabled();
  await dialog
    .getByRole("radio", { name: label("desktop.ledger.import.kind_received") })
    .click();
  await preview.click();
  await button(dialog, "desktop.ledger.import.apply_documents", {
    count: 4,
  }).click();
  await expect(
    dialog.getByText(
      label("desktop.ledger.import.documents_added", { count: 4 }),
    ),
  ).toBeVisible();
  await expect(dialog).toContainText(
    label("desktop.ledger.import.documents_result", {
      waiting: 2,
      held: 0,
      paused: 0,
    }),
  );
  await button(dialog, "desktop.ledger.import.show_documents").click();
  await expect(dialog).toBeHidden();
  await expect(
    head(target).getByRole("tab", {
      name: label("desktop.ledger.section.documents"),
    }),
  ).toHaveAttribute("aria-selected", "true");
});

test("a step's heading takes focus from the keyboard without a ring, and a control beside it keeps its", async ({
  page: target,
}) => {
  await openLedger(target);
  await button(head(target), "desktop.ledger.action.import").focus();
  await target.keyboard.press("Enter");
  const heading = importDialog(target).getByRole("heading", {
    name: label("desktop.ledger.import.heading.what"),
  });
  await expect(heading).toBeFocused();
  await expect(heading).toHaveCSS("outline-style", "none");
  await target.keyboard.press("Tab");
  await expect(target.locator(":focus-visible")).toHaveCSS(
    "outline-style",
    "solid",
  );
});

test("a scrolling import keeps its actions flush with the dialog's foot", async ({
  page: target,
}) => {
  await target.setViewportSize({ width: 1440, height: 640 });
  await openLedger(target);
  const dialog = await openImport(target);
  await button(dialog, "desktop.ledger.import.choose_files").click();
  await expect(
    dialog
      .getByRole("list", { name: label("desktop.ledger.import.chosen") })
      .getByRole("listitem"),
  ).toHaveCount(3);
  expect(
    await dialog.evaluate((frame) => frame.scrollHeight > frame.clientHeight),
  ).toBe(true);
  const frame = await dialog.boundingBox();
  const foot = await dialog.locator("[data-slot=dialog-footer]").boundingBox();
  expect(foot!.y + foot!.height).toBeCloseTo(frame!.y + frame!.height, 0);
});

test("the export file is chosen last and cleared when the format or period changes", async ({
  page: target,
}) => {
  await openLedger(target);
  await button(head(target), "desktop.ledger.action.export").click();
  const dialog = exportDialog(target);
  await expect(
    dialog.getByRole("heading", {
      name: label("desktop.ledger.export.heading"),
    }),
  ).toBeFocused();
  const file = dialog.locator(".ledger-export-file");
  const noFile = label("desktop.ledger.export.no_file");
  await expect(file).toHaveText(noFile);
  const send = dialog.getByRole("button", {
    name: SEND,
  });
  // The count is the button's own.
  await expect(send).toHaveText(/\(\d+\)/);
  await expect(send).toBeDisabled();

  await button(dialog, "desktop.ledger.export.choose_file").click();
  await expect(file).toHaveText(/\.csv$/);
  await expect(send).toBeEnabled();
  // A new format clears the file.
  await dialog.getByRole("radio", { name: "XLSX" }).click();
  await expect(file).toHaveText(noFile);
  await expect(send).toBeDisabled();
  await button(dialog, "desktop.ledger.export.choose_file").click();
  await expect(file).toHaveText(/\.xlsx$/);
  // So does a new period.
  await dialog
    .getByRole("group", { name: label("desktop.ledger.export.period") })
    .getByRole("button", {
      name: label("desktop.ledger.period.previous"),
      exact: true,
    })
    .click();
  await expect(file).toHaveText(noFile);
  await button(dialog, "desktop.ledger.export.choose_file").click();
  await expect(file).toHaveText(/-3T\.xlsx$/);
  await send.click();
  await expect(
    dialog.getByRole("heading", {
      name: label("desktop.ledger.export.heading_done"),
    }),
  ).toBeFocused();
  await expect(dialog).toContainText(/\.xlsx: \d+\./);
  await noPathShown(target);
  await button(dialog, "desktop.ledger.export.close").first().click();
  await expect(dialog).toBeHidden();

  // The format is remembered as a preference; the file is not.
  await button(head(target), "desktop.ledger.action.export").click();
  await expect(
    exportDialog(target).getByRole("radio", { name: "XLSX" }),
  ).toHaveAttribute("aria-checked", "true");
  await expect(exportDialog(target).locator(".ledger-export-file")).toHaveText(
    noFile,
  );
  const stored = await target.evaluate(() =>
    localStorage.getItem("cadrumo-shell-layout"),
  );
  expect(stored).toContain('"exportFormat":"xlsx"');
  expect(stored).not.toMatch(/-3T|\.xlsx/);
});

test("the export asks for its file in the window's language", async ({
  page: target,
}) => {
  await openLedger(target);
  await target.evaluate(() => {
    const port = window.__fixtureLedger!;
    const seen: Record<string, unknown>[] = [];
    (window as unknown as { __exportSends: typeof seen }).__exportSends = seen;
    const submit = port.submit;
    port.submit = async (definition, payload) => {
      if (definition === "ledger.export")
        seen.push(payload as Record<string, unknown>);
      return submit(definition, payload);
    };
  });
  await button(head(target), "desktop.ledger.action.export").click();
  const dialog = exportDialog(target);
  await expect(
    dialog.getByRole("button", {
      name: label("desktop.ledger.export.description"),
    }),
  ).toBeVisible();
  await button(dialog, "desktop.ledger.export.choose_file").click();
  await dialog.locator(".ledger-export-send").click();
  await expect(
    dialog.getByRole("heading", {
      name: label("desktop.ledger.export.heading_done"),
    }),
  ).toBeFocused();
  const sends = await target.evaluate(
    () =>
      (window as unknown as { __exportSends: Record<string, unknown>[] })
        .__exportSends,
  );
  expect(sends).toHaveLength(1);
  expect(["es", "en", "ca", "hu"]).toContain(sends[0]!.output_language);
});

test("the export counts readiness with the page's own pills and keeps its button in view", async ({
  page: target,
}) => {
  await target.setViewportSize({ width: 1280, height: 800 });
  await openLedger(target);
  const strip = target.locator(".ledger-movements .ledger-readiness");
  await expect(strip.locator("[data-readiness]").first()).toBeVisible();
  const pills = async (scope: Locator) =>
    scope.evaluate((list) =>
      [...list.querySelectorAll("[data-readiness]")].map(
        (pill) =>
          `${pill.getAttribute("data-readiness")}:${pill.textContent ?? ""}`,
      ),
    );
  const onPage = await pills(strip);
  await button(head(target), "desktop.ledger.action.export").click();
  const dialog = exportDialog(target);
  const shown = dialog.locator(".ledger-export-readiness .ledger-readiness");
  await expect(shown).toBeVisible();
  expect(await pills(shown)).toEqual(onPage);
  // The footer stays in view however long the dialog is.
  await button(dialog, "desktop.ledger.export.choose_file").click();
  const send = dialog.getByRole("button", { name: SEND });
  await expect(send).toBeInViewport();
  // The help sits behind the info glyph, not inline.
  await expect(dialog).not.toContainText(
    label("desktop.ledger.export.file_hint"),
  );
  // A pill there filters the grid to what it counts.
  await shown.locator("[data-readiness] button").first().click();
  await expect(dialog).toBeHidden();
  await expect(
    strip.locator("[data-readiness] button[aria-pressed=true]"),
  ).toHaveCount(1);
});

test("staged changes hold the export until the person reviews them or exports without them", async ({
  page: target,
}) => {
  await target.goto("/primitives.html?harness=ledger-export&staged=3");
  const dialog = exportDialog(target);
  await expect(dialog).toContainText(
    label("desktop.ledger.export.staged", { count: 3 }),
  );
  await button(dialog, "desktop.ledger.export.choose_file").click();
  const send = dialog.getByRole("button", {
    name: SEND,
  });
  await expect(send).toBeDisabled();
  const without = button(dialog, "desktop.ledger.export.without_staged");
  await without.click();
  await expect(without).toHaveAttribute("aria-pressed", "true");
  await expect(send).toBeEnabled();
  // Exporting without them folds the warning to one line.
  await expect(dialog.locator(".ledger-export-staged")).toHaveText(
    new RegExp(`^${label("desktop.ledger.export.staged_short", { count: 3 })}`),
  );
  await button(dialog, "desktop.ledger.export.copy_invoices").click();
  await expect(dialog).toContainText(/Invoices copied: \d+/);
  await button(dialog, "desktop.ledger.export.review_staged").click();
  await expect(dialog).toBeHidden();
  const events = await target.evaluate(() => window.__exportEvents ?? []);
  expect(events.slice(-2)).toEqual(["close", "review"]);
  expect(events[0]).toMatch(/^copy:\d+$/);
});

test("the invoices copied from the export are said in the page's words, without tokens or ids", async ({
  page: target,
}) => {
  await target.goto("/primitives.html?harness=ledger-export&staged=0");
  const dialog = exportDialog(target);
  await button(dialog, "desktop.ledger.export.copy_invoices").click();
  await expect(dialog).toContainText(/Invoices copied: \d+/);
  const copied = await target.evaluate(() => window.__exportCopied ?? "");
  const [header, ...rows] = copied.split("\n");
  expect(header!.split("\t")).toEqual(
    [
      "kind",
      "number",
      "date",
      "counterparty",
      "tax_id",
      "country",
      "base",
      "iva",
      "total",
      "currency",
      "payment",
    ].map((column) => label(`desktop.ledger.export.tsv.${column}`)),
  );
  expect(rows.length).toBeGreaterThan(0);
  for (const row of rows) {
    const [kind, , day, , , , base, , , , payment] = row.split("\t");
    // A kind and a payment state are words, never the stored token.
    expect(kind).not.toMatch(/^[A-Z_]+$/);
    expect(payment).not.toMatch(/^[A-Z_]+$/);
    // A date is written as the page writes it, not as ISO text.
    expect(day).not.toMatch(/^\d{4}-\d{2}-\d{2}$/);
    // An amount stays a number a spreadsheet sums: no currency mark.
    expect(base).toMatch(/^[\d.,]*$/);
  }
  expect(copied).not.toMatch(/[0-9a-f]{64}/);
});

for (const scheme of ["light", "dark"] as const)
  test(`the import steps and the export have no accessibility violations (${scheme})`, async ({
    page: target,
  }) => {
    await openLedger(target, scheme);
    await expect(target.locator("html")).toHaveAttribute("data-scheme", scheme);
    const dialog = await openImport(target);
    await button(dialog, "desktop.ledger.import.choose_files").click();
    expect(await audit(target)).toEqual([]);
    await button(dialog, "desktop.ledger.import.preview").click();
    await expect(fileRow(dialog, PERSONAL)).toContainText(
      label("desktop.ledger.import.account_detected"),
    );
    expect(await audit(target)).toEqual([]);
    await fileRow(dialog, STUDIO)
      .getByRole("combobox", { name: label("desktop.ledger.import.account") })
      .selectOption({ label: "Cuenta del estudio · ES**1234" });
    await button(dialog, "desktop.ledger.import.apply_files", {
      count: 2,
    }).click();
    await expect(
      dialog.getByRole("region", {
        name: label("desktop.ledger.import.duplicates"),
      }),
    ).toBeVisible();
    expect(await audit(target)).toEqual([]);
    await button(dialog, "desktop.ledger.import.done").click();
    await button(head(target), "desktop.ledger.action.export").click();
    await button(
      exportDialog(target),
      "desktop.ledger.export.choose_file",
    ).click();
    expect(await audit(target)).toEqual([]);
  });

test("Export for another period checks that period and says it with the same strip", async ({
  page: target,
}) => {
  await openLedger(target);
  await button(head(target), "desktop.ledger.action.export").click();
  const dialog = exportDialog(target);
  await expect(dialog.locator(".ledger-export-readiness")).toBeVisible();
  await dialog
    .getByRole("group", { name: label("desktop.ledger.export.period") })
    .getByRole("button", {
      name: label("desktop.ledger.period.previous"),
      exact: true,
    })
    .click();
  const strip = dialog.locator(".ledger-export-readiness .ledger-readiness");
  await expect(strip.locator("[data-readiness]")).not.toHaveCount(0);
  await expect(strip.locator("[data-readiness=unknown]")).toHaveCount(0);
  // The pills count that period; they only say, since the grid shows the
  // page's period.
  await expect(strip.getByRole("button")).toHaveCount(0);
  await expect(dialog).not.toContainText(
    label("desktop.ledger.readiness.not_ready_period"),
  );
});

test("the export's body grows before it scrolls, and its actions never cover the file it saves to", async ({
  page: target,
}) => {
  await target.setViewportSize({ width: 1440, height: 900 });
  await openLedger(target);
  await button(head(target), "desktop.ledger.action.export").click();
  const dialog = exportDialog(target);
  await button(dialog, "desktop.ledger.export.choose_file").click();
  const file = dialog.locator(".ledger-export-file");
  await expect(file).toHaveText(/\.\w+$/);
  const body = (await dialog.locator(".ledger-export-body").boundingBox())!;
  const actions = (await dialog
    .locator("[data-slot=dialog-footer]")
    .boundingBox())!;
  expect(actions.y).toBeGreaterThanOrEqual(body.y + body.height);
  await expect(file).toBeInViewport({ ratio: 1 });
});
