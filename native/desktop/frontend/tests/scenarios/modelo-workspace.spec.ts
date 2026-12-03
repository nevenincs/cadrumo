import { expect, test, type Page } from "@playwright/test";
import { readFileSync, readdirSync } from "node:fs";
import { basename } from "node:path";
import { wholeEnvelopes } from "../../src/dev/modeloEnvelopePatch";
import type { ModeloWorkbenchFormProjectionV1 } from "../../src/shell/modeloContract/modeloWorkForm";
import { label } from "../support/strings";
import { MODELO_FIXTURES } from "../support/windowFixtures";

// One declaration's workspace over the scenario's modelo family, which
// answers the forms the application read for a synthetic taxpayer: the
// header, the next action, the Check lines and the source groups are the
// read model's. The window routes the next action to a view, opens a box
// from a finding or a source, says why a declaration cannot be changed, and
// says an operation whose settlement was not seen is unknown.
// The rules-incomplete banner is shown by the stories: the list does not
// open the scenario's rules-incomplete declaration, which its read model says could not be read.

const workspace = (target: Page) => target.locator(".declarations-workspace");
const tab = (target: Page, key: string) =>
  workspace(target).getByRole("tab", { name: new RegExp(`^${label(key)}`) });

async function openDeclaration(target: Page, modelo: string, shape = "") {
  await target.goto(
    `/scenarios.html?scenario=ledger&latency=0&bar=off${shape ? `&modelo=${shape}` : ""}`,
  );
  await target.locator("[data-rail=declarations]").click();
  const rows = target
    .locator(".declarations-page")
    .getByRole("grid")
    .locator("[data-kind=data]");
  await rows
    .filter({ hasText: `Modelo ${modelo}` })
    .first()
    .dblclick();
  await expect(
    workspace(target).getByRole("heading", { level: 1 }),
  ).toBeVisible();
}

test("the header states the read model's result, deadline and next action", async ({
  page: target,
}) => {
  const served = JSON.parse(
    readFileSync(new URL("modelo-130-1T-en.json", MODELO_FIXTURES), "utf8"),
  ) as ModeloWorkbenchFormProjectionV1;
  await openDeclaration(target, "130");
  const header = workspace(target).locator("header").first();
  await expect(header).toContainText("Result: could not be calculated");
  await expect(header).toContainText(served.header.deadline!.text);
  // The quarter's earlier-filing answers are still to be given, so filling them in comes first.
  await expect(
    header.getByRole("button", {
      name: label("workspace.modelo.next_button.fill"),
    }),
  ).toBeVisible();
  // What blocks filing is counted on the Check tab, in words for the reader.
  await expect(
    tab(target, "workspace.modelo.step.review").getByRole("img", {
      name: /blocking: \d+/,
    }),
  ).toBeVisible();
});

test("resolving opens the check's lines, and a line opens its box", async ({
  page: target,
}) => {
  // Checked again after its box 06 was typed over the ledger's figure: what blocks filing is that divergence.
  await openDeclaration(target, "130", "stale");
  await workspace(target)
    .getByRole("button", {
      name: label("workspace.modelo.next_button.resolve"),
    })
    .click();
  await expect(tab(target, "workspace.modelo.step.review")).toHaveAttribute(
    "aria-selected",
    "true",
  );
  const blocks = workspace(target).getByRole("region", {
    name: label("workspace.modelo.level.blocks"),
  });
  await expect(blocks).toContainText("Two sources hold different values");
  await blocks
    .getByRole("button")
    .filter({ has: target.getByText("06", { exact: true }) })
    .click();
  await expect(tab(target, "desktop.modelo.view.form")).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

test("a source group's box opens it in the form", async ({ page: target }) => {
  await openDeclaration(target, "130");
  await tab(target, "workspace.modelo.key.sources").click();
  await expect(
    workspace(target).getByRole("heading", {
      name: label("workspace.modelo.sources.title"),
    }),
  ).toBeVisible();
  await workspace(target)
    .getByRole("button", {
      name: label("workspace.modelo.sources.go_to_box", { box: "03" }),
    })
    .click();
  await expect(tab(target, "desktop.modelo.view.form")).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

test("a declaration recorded as filed is read only and offers a correction", async ({
  page: target,
}) => {
  // Filed with its AEAT receipt verified, so the correction opens; one that
  // still waits on the receipt is read in modelo-correction-waits.
  await openDeclaration(target, "130", "receipt");
  await expect(workspace(target).getByRole("status").first()).toContainText(
    label("workspace.modelo.filed.read_only"),
  );
  await workspace(target)
    .getByRole("button", { name: label("workspace.modelo.correction.title") })
    .first()
    .click();
  // The correction opens over the History view.
  const correction = target.getByRole("dialog");
  await expect(correction).toContainText(
    label("workspace.modelo.correction.lead"),
  );
  await correction
    .getByRole("button", { name: label("workspace.modelo.editor.cancel") })
    .click();
  await expect(tab(target, "workspace.modelo.history.title")).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

test("a calculation whose settlement was not seen is unknown and holds", async ({
  page: target,
}) => {
  await openDeclaration(target, "303", "unknown");
  const calculate = workspace(target).getByRole("button", {
    name: label("workspace.modelo.next_button.calculate"),
  });
  await calculate.click();
  // Values nobody is recorded as having typed here are at risk: it asks.
  const proceed = target.getByRole("button", {
    name: label("workspace.modelo.calculate.at_risk_proceed"),
  });
  if (await proceed.isVisible()) await proceed.click();
  // The form asks the 303's calculation evidence first; it is answered so
  // the calculation is sent.
  const evidence = target.getByRole("dialog", {
    name: label("workspace.modelo.calculate.evidence.title"),
  });
  await expect(evidence).toBeVisible();
  await evidence
    .getByRole("radio", {
      name: label("workspace.modelo.calculate.evidence.no"),
    })
    .click();
  await evidence
    .getByRole("button", {
      name: label("workspace.modelo.calculate.evidence.calculate"),
    })
    .click();
  const alert = workspace(target)
    .getByRole("alert")
    .filter({
      hasText: label("workspace.modelo.write_hold.unknown"),
    });
  await expect(alert).toBeVisible();
  await expect(
    alert.getByRole("button", {
      name: label("workspace.modelo.write_hold.check_status"),
    }),
  ).toBeVisible();
});

test("what the calculation noted about a box is said beside it, at its level", async ({
  page: target,
}) => {
  const read = JSON.parse(
    readFileSync(
      new URL("modelo-130-1T-income-en.json", MODELO_FIXTURES),
      "utf8",
    ),
  ) as ModeloWorkbenchFormProjectionV1;
  const noted = read.issue_lines.find(
    (line) =>
      line.from_calculation &&
      line.address?.kind === "casilla" &&
      !line.in_records,
  )!;
  const casilla =
    noted.address?.kind === "casilla" ? noted.address.casilla_id : "";
  await openDeclaration(target, "130", "income");
  await tab(target, "desktop.modelo.view.form").click();
  const notes = workspace(target)
    .locator(`[data-key="c:${casilla}"]`)
    .getByRole("list", { name: label("desktop.modelo.box_notes.label") });
  await expect(notes).toContainText(noted.message);
  await expect(notes).toContainText(
    label(`workspace.modelo.level.${noted.level}`),
  );
  // The check lists the same note at its level.
  await tab(target, "workspace.modelo.step.review").click();
  await expect(
    workspace(target)
      .getByRole("region", {
        name: label(`workspace.modelo.level.${noted.level}`),
      })
      .getByText(noted.message, { exact: true }),
  ).toBeVisible();
});

// The navigator beside a long form: the outline the read model served, its
// counts, and the jump to a section. The served envelope is read through the
// scenario's own modelo port, as the window reads it.

/** The Modelo 100 of the scenario's synthetic filer, as served in English. */
async function servedRenta(target: Page) {
  return target.evaluate(async () => {
    const port = window.__fixtureModelo!;
    const list = await port.declarations("en");
    const unit = list.creation_targets.find(
      (entry) => entry.modelo === "100" && entry.existing,
    )!.existing!.work_unit_id;
    return port.form(unit, "en");
  });
}

/** Opens the filer's 2025 Modelo 100 the way the list offers it: its row
 * opens no local work, so the new-declaration dialog opens the one that
 * exists. */
async function openRenta(target: Page, shape = "renta") {
  await target.goto(
    `/scenarios.html?scenario=ledger&latency=0&bar=off&modelo=${shape}`,
  );
  await target.locator("[data-rail=declarations]").click();
  const read = await target.evaluate(async () =>
    window.__fixtureModelo!.declarations("en"),
  );
  const existing = read.creation_targets.find(
    (entry) => entry.modelo === "100" && entry.existing,
  )!;
  await target
    .getByRole("button", { name: label("workspace.declarations.list.key.new") })
    .first()
    .click();
  const dialog = target.getByRole("dialog");
  await dialog.getByText(existing.modelo_title, { exact: true }).click();
  await dialog.getByRole("radio", { name: existing.period_words! }).click();
  await dialog
    .getByRole("button", {
      name: label("workspace.declarations.list.new.open_it"),
    })
    .click();
  // The Modelo 100's form is one large read; it takes a while to arrive.
  await expect(
    workspace(target).getByRole("heading", { level: 1 }),
  ).toBeVisible({ timeout: 30_000 });
}

for (const size of [
  { width: 1440, height: 900 },
  { width: 900, height: 600 },
]) {
  test(`the served projection stays in details at ${size.width}px, including after selecting and reopening`, async ({
    page: target,
  }) => {
    const entries = readdirSync(MODELO_FIXTURES).filter((entry) =>
      /^modelo-100-0A(?:-.*)?-en\.json$/.test(entry),
    );
    const whole = wholeEnvelopes(
      Object.fromEntries(
        entries.map((entry) => [
          basename(entry, ".json"),
          async () =>
            JSON.parse(
              readFileSync(new URL(entry, MODELO_FIXTURES), "utf8"),
            ) as unknown,
        ]),
      ),
    );
    let fixture:
      | {
          shape: string;
          projection: ModeloWorkbenchFormProjectionV1["form"]["form"]["year_projection"];
        }
      | undefined;
    for (const entry of entries) {
      const year = /^modelo-100-0A-(y\d+)-en\.json$/.exec(entry)?.[1];
      if (!year) continue;
      const read = (await whole[
        basename(entry, ".json")
      ]!()) as ModeloWorkbenchFormProjectionV1;
      const projection = read.form.form.year_projection;
      if (projection.direction !== "authored" && projection.words) {
        fixture = { shape: `renta-${year}`, projection };
        break;
      }
    }
    if (!fixture) throw new Error("no served projected year with a warning");
    const projection = fixture.projection;
    const warning = projection.words;
    if (!warning) throw new Error("the projected year has no warning");
    await target.setViewportSize(size);
    await openRenta(target, fixture.shape);
    await tab(target, "desktop.modelo.view.form").click();
    const toggle = workspace(target).locator("[data-pane-toggle=details]");
    if ((await toggle.getAttribute("aria-pressed")) !== "true")
      await toggle.click();
    const details = workspace(target).getByRole("complementary", {
      name: label("desktop.modelo.details.label"),
    });
    const line = details.locator("[data-year-projection]");
    const check = async () => {
      await expect(
        workspace(target).locator("[data-year-projection]"),
      ).toHaveCount(1);
      await expect(line).toHaveAttribute(
        "data-year-projection",
        projection.direction,
      );
      await expect(line).toHaveAttribute(
        "data-reachable-grade",
        projection.reachable_grade,
      );
      await expect(line.locator("[data-year-projection-grade]")).toHaveText(
        projection.reachable_grade_words,
      );
      await expect(line.locator("[data-year-projection-words]")).toHaveText(
        warning,
      );
      expect(
        await line.evaluate(
          (element) => element.scrollWidth <= element.clientWidth,
        ),
      ).toBe(true);
    };
    await check();
    await workspace(target)
      .locator('[data-modelo-form] [data-key^="c:"]')
      .first()
      .click();
    await expect(details.locator("[data-modelo-details]")).toBeVisible();
    await check();
    await toggle.click();
    await expect(
      workspace(target).locator("[data-year-projection]"),
    ).toHaveCount(0);
    await toggle.focus();
    await target.keyboard.press("Enter");
    await expect(details.locator("[data-modelo-details]")).toBeVisible();
    await check();
  });
}

async function openOutline(target: Page) {
  await target
    .getByRole("tab", { name: label("desktop.modelo.side.outline") })
    .click();
  const tree = workspace(target).getByRole("tree", {
    name: label("desktop.modelo.outline.label"),
  });
  await expect(tree).toBeVisible();
  return tree;
}

test("the outline navigator jumps to a section of a long form", async ({
  page: target,
}) => {
  await openRenta(target);
  const tree = await openOutline(target);
  const read = await servedRenta(target);
  const form = read.form.form;
  // A section on another page than the one first shown.
  const page = form.pages.find(
    (candidate, index) =>
      index > 0 && candidate.sections.some((s) => s.applies !== false),
  )!;
  const section = page.sections.find((s) => s.applies !== false)!;
  const item = tree.locator(`[data-outline-section="${section.id}"]`);
  await item.click();
  await expect(item).toHaveAttribute("aria-current", "location");
  await expect(
    workspace(target).getByRole("tab", {
      name: new RegExp(`^${page.heading.text}`),
    }),
  ).toHaveAttribute("aria-selected", "true");
  await expect(
    workspace(target).locator(`[id="section-${section.id}"]`),
  ).toBeInViewport();
  // The keyboard reaches the next section and jumps to it the same way.
  await item.press("ArrowDown");
  const next = tree.locator("[role=treeitem]:focus");
  await next.press("Enter");
  const nextId = await next.getAttribute("data-outline-section");
  if (nextId)
    await expect(
      workspace(target).locator(`[id="section-${nextId}"]`),
    ).toBeInViewport();
});

test("the outline's counts and applicability are the served ones", async ({
  page: target,
}) => {
  await openRenta(target);
  const tree = await openOutline(target);
  const read = await servedRenta(target);
  const groups = tree.locator("[data-outline-group]");
  await expect(groups).toHaveCount(read.form.form.outline.length);
  for (const group of read.form.form.outline) {
    const item = tree.locator(`[data-outline-group="${group.id}"]`);
    const row = item;
    await expect(row).toContainText(group.heading.text);
    await expect(item).toHaveAttribute("data-applies", String(group.applies));
    const needs = row.locator("[data-mark=needs_you]");
    const failed = row.locator("[data-mark=could_not_calculate]");
    if (group.applies !== false && group.counts.needs_you > 0) {
      await expect(needs).toHaveText(String(group.counts.needs_you));
      await expect(item).toHaveAccessibleName(
        new RegExp(
          label("desktop.modelo.outline.needs_you", {
            count: group.counts.needs_you,
          }),
        ),
      );
    } else await expect(needs).toHaveCount(0);
    if (group.applies !== false && group.counts.could_not_calculate > 0)
      await expect(failed).toHaveText(String(group.counts.could_not_calculate));
    else await expect(failed).toHaveCount(0);
  }
});

test("the lists kept apart from the pages are reached through the outline", async ({
  page: target,
}) => {
  await openRenta(target);
  const tree = await openOutline(target);
  const read = await servedRenta(target);
  const apart = read.form.form.outline.filter(
    (group) => group.kind !== "sections",
  );
  expect(apart.map((group) => group.kind).sort()).toEqual([
    "answers",
    "other_boxes",
    "working_figures",
  ]);
  for (const group of apart) {
    const item = tree.locator(`[data-outline-group="${group.id}"]`);
    await item.click();
    await expect(item).toHaveAttribute("aria-current", "location");
    await expect(
      workspace(target).getByRole("tab", {
        name: new RegExp(`^${group.heading.text}`),
      }),
    ).toHaveAttribute("aria-selected", "true");
  }
});

test("withholding credit 0596 routes from the form to the register", async ({
  page: target,
}) => {
  await openRenta(target);
  const tree = await openOutline(target);
  const read = await servedRenta(target);
  const holder = read.form.form.pages
    .flatMap((page) => page.sections)
    .find((section) =>
      JSON.stringify(section.blocks).includes('"box":"0596"'),
    )!;
  await tree.locator(`[data-outline-section="${holder.id}"]`).click();
  const row = workspace(target).locator('[data-key="c:0596"]');
  await expect(row).toBeVisible();
  // The credit is never typed into here: it is corrected in the register.
  await expect(row.getByRole("textbox")).toHaveCount(0);
  await row
    .getByRole("button", {
      name: label("workspace.modelo.surface.correct.withholding"),
    })
    .click();
  await expect(target.locator(".ledger-setup-registers")).toBeVisible();
  await expect(
    target.getByRole("tab", {
      name: label("desktop.ledger.registers.area.withholding"),
      exact: true,
    }),
  ).toHaveAttribute("aria-selected", "true");
});

// A box the calculation says waits on a profile detail is put right at that
// detail in the profile, not in the source the box reads from. The step and
// its words are the line's, as the read model serves them.

async function noteWaitingOnProfile(target: Page) {
  await openDeclaration(target, "130", "income-profile-fact");
  const read = await target.evaluate(async () => {
    const port = window.__fixtureModelo!;
    const list = await port.declarations("en");
    const row = list.rows.find(
      (entry) => entry.modelo === "130" && entry.work_unit_id,
    )!;
    return port.form(row.work_unit_id!, "en");
  });
  const line = read.issue_lines.find((entry) => entry.profile_step)!;
  expect(line.profile_step?.kind).toBe("open_profile_field");
  return line;
}

const profileRow = (target: Page, path: string) =>
  target.locator(".user-profile-page").locator(`[data-nav="${path}"]`);

test("a box waiting on a profile detail opens the profile at that detail", async ({
  page: target,
}) => {
  const line = await noteWaitingOnProfile(target);
  const casilla =
    line.address?.kind === "casilla" ? line.address.casilla_id : "";
  await tab(target, "desktop.modelo.view.form").click();
  const row = workspace(target).locator(`[data-key="c:${casilla}"]`);
  // The box offers the profile, never its ledger source, as where to put it right.
  await expect(
    row.getByRole("button", {
      name: label("workspace.modelo.surface.correct.ledger"),
    }),
  ).toHaveCount(0);
  await row
    .getByRole("button", {
      name: label("workspace.modelo.surface.correct.profile"),
    })
    .click();
  const detail = profileRow(target, line.profile_step!.path);
  await expect(detail).toBeFocused();
  await expect(detail).toBeInViewport();
});

test("a check line waiting on a profile detail opens that detail in its served words", async ({
  page: target,
}) => {
  const line = await noteWaitingOnProfile(target);
  await tab(target, "workspace.modelo.step.review").click();
  const door = workspace(target).getByRole("button", {
    name: line.profile_step!.words,
    exact: true,
  });
  await expect(door).toBeVisible();
  await door.click();
  await expect(profileRow(target, line.profile_step!.path)).toBeFocused();
});

test("a check line waiting on a household group opens the household at that group, unfolded", async ({
  page: target,
}) => {
  await openDeclaration(target, "130", "household-profile-fact");
  const line = await target.evaluate(async () => {
    const port = window.__fixtureModelo!;
    const list = await port.declarations("en");
    const row = list.rows.find(
      (entry) => entry.modelo === "130" && entry.work_unit_id,
    )!;
    return (await port.form(row.work_unit_id!, "en")).issue_lines.find(
      (entry) => entry.profile_step,
    )!;
  });
  const path = line.profile_step!.path;
  await tab(target, "workspace.modelo.step.review").click();
  await workspace(target)
    .getByRole("button", { name: line.profile_step!.words, exact: true })
    .click();
  const profile = target.locator(".user-profile-page");
  // The group is no detail of the profile: the household is unfolded and the
  // group itself takes focus, where its people, or that there are none, are stated.
  await expect(profile.locator(`[data-nav="${path}"]`)).toHaveCount(0);
  await expect(profile.locator('[data-nav="head:household"]')).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  const group = profile.locator(`[data-household-group="${path}"]`);
  await expect(group).toBeFocused();
  await expect(group).toBeInViewport();
});
