// UX audit of the packaged native window. Each test asserts the behaviour a
// person expects and fails on the defect recorded under the same UX id in
// WINDOW-UX-DEFECTS.md. One window serves the whole file; each test sets up
// the screen it needs and leaves the window open for the next.
//
// Environment: as ../personas/window-persona.test.mjs (CADRUMO_PERSONA_WORLD,
// CADRUMO_PERSONA_HOST, CADRUMO_CMAKE_BINARY_DIR, CADRUMO_BUILD_CONFIG), plus
//   CADRUMO_UX_RUN   the run directory the window's storage is copied into
//                    (must be outside the git project; default: a temp dir)
//   CADRUMO_UX_DEVTOOLS  (optional) 1: wheel through Chromium DevTools (trusted
//                    input). Needs the remote-debugging test host in
//                    CADRUMO_PERSONA_HOST (python -m dev.desktop_agent_live.stage_host),
//                    loopback only; refused for any other host. UX-21 judges the
//                    wheel only with it: a run without it reports UNMEASURED
//                    ("run lacks CADRUMO_UX_DEVTOOLS=1"). It is not set by default
//                    because the driver refuses a host that lacks the
//                    webview2-remote-debugging feature, which would stop every
//                    test. The one command (POSIX shell, other variables as above):
//                      CADRUMO_UX_DEVTOOLS=1 CADRUMO_PERSONA_HOST="$(python -m dev.desktop_agent_live.stage_host)" node --test native/desktop/tests/ux/window-ux-audit.test.mjs
//   CADRUMO_UX_STAGED_SHA256  sha256 of the host executable staged for this
//                    build (python -m dev.desktop_automation_stage); a run
//                    that drives any other executable is not counted
//   CADRUMO_UX_ONLY  (optional) comma-separated substrings: run only tests whose name has one
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import {
  clickSelector,
  clickText,
  exec,
  label,
  pageErrors,
  pageGeometry,
  paneAudit,
  runIdentity,
  setSize,
  sleep,
  start,
  teardown,
  waitFor,
  win,
} from "./ux-driver.mjs";
import {
  OPERATION_SETTLED,
  SETTLEMENT_LOG_LEVELS,
} from "../automation/session.mjs";
import {
  chooseTab,
  closeSettings,
  dismissSetup,
  openAllPeriods,
  openDeclaration,
  openLedgerSection,
  openRailPage,
  pageNow,
  pageLedgerBlocker,
  pageScrollContainers,
  pageTabCentre,
  pageTabSelectedAt,
  pageTabs,
  pageWheelControl,
  paneToggleState,
  pickerAnswerPending,
  pointerClickAt,
  queueSavePicker,
  setPaneToggle,
  tablist,
  wheelContainer,
} from "./ux-nav.mjs";
import { pageTimeInvokes } from "./ux-calls.mjs";

const ONLY = process.env.CADRUMO_UX_ONLY;
let world;
let runDir;
const DEFAULT_SIZE = [1441, 923];

before(async () => {
  runDir =
    process.env.CADRUMO_UX_RUN ??
    join(mkdtempSync(join(tmpdir(), "cadrumo-e2e-ux-")), "run");
  // The settled-operation probes read DEBUG records of the runtime's log.
  ({ world } = await start(runDir, { environment: SETTLEMENT_LOG_LEVELS }));
  await setSize(...DEFAULT_SIZE);
});
after(teardown);

/** Why the run's bundle and host executable were not recorded, or null. */
const STAGED_SHA256 = (process.env.CADRUMO_UX_STAGED_SHA256 ?? "")
  .trim()
  .toLowerCase();
// The tree the build was made from and the authority generation it carries,
// as the pipeline that built and staged it names them.
const BUILT_TREE = (process.env.CADRUMO_UX_TREE ?? "").trim();
const AUTHORITY_GENERATION = (
  process.env.CADRUMO_UX_AUTHORITY_GENERATION ?? ""
).trim();
const identityProblem = () =>
  runIdentity.error ??
  (!BUILT_TREE || !AUTHORITY_GENERATION
    ? "CADRUMO_UX_TREE and CADRUMO_UX_AUTHORITY_GENERATION name no built head and authority generation"
    : null) ??
  (!runIdentity.bundle?.length || !runIdentity.exeSha256
    ? "no bundle name or executable hash was recorded"
    : !STAGED_SHA256
      ? "CADRUMO_UX_STAGED_SHA256 names no freshly staged host to compare with"
      : runIdentity.exeSha256.toLowerCase() !== STAGED_SHA256
        ? `the window ran executable ${runIdentity.exeSha256}, not the freshly staged host ${STAGED_SHA256}`
        : null);

// Every test but UX-00 fails when the run did not record what it drove: a run
// that cannot say which bundle and executable it measured is not counted.
const ux = (name, fn) =>
  test(
    name,
    {
      skip:
        ONLY &&
        !name.startsWith("UX-00") &&
        !ONLY.split(",").some((part) => name.includes(part.trim())),
      timeout: 600_000,
    },
    async (t) => {
      if (!name.startsWith("UX-00") && identityProblem())
        assert.fail(
          "NOT COUNTED: the run did not record its bundle and executable",
        );
      try {
        await fn(t);
      } catch (error) {
        // A failing check still names what it could not measure.
        const missed = unreached.get(t) ?? [];
        if (missed.length > 0 && error instanceof Error)
          error.message += `
UNMEASURED as well (${missed.length}): ${missed.slice(0, 6).join("; ")}`;
        throw error;
      }
      const missed = unreached.get(t) ?? [];
      if (missed.length > 0)
        assert.fail(
          `UNMEASURED: ${missed.length} page(s) the check covers were not reached, so it is not a pass: ${missed.slice(0, 6).join("; ")}`,
        );
    },
  );

ux("UX-00 the run records the live bundle and the host executable", (t) => {
  // One line per run; the later report lines are traced to it by their run.
  t.diagnostic(
    JSON.stringify({
      probe: "run-identity",
      bundle: runIdentity.bundle,
      exe: runIdentity.exe,
      exeSha256: runIdentity.exeSha256,
      tree: BUILT_TREE,
      logicalGeneration: AUTHORITY_GENERATION,
      wheel: win.devtools ? "devtools" : "webdriver",
    }),
  );
  assert.equal(identityProblem(), null, `run identity: ${identityProblem()}`);
});

const rowOf = (modelo) =>
  world.rows.find((r) => r.modelo === modelo && r.prepared);

/** Open the declaration of `modelo` on the form view at the default size. */
async function open(modelo) {
  await setSize(...DEFAULT_SIZE);
  const open = await exec(
    () => !!document.querySelector("section.declarations-workspace header h1"),
  );
  if (open) {
    const same = await exec(
      (m) =>
        (
          document.querySelector("section.declarations-workspace header")
            ?.textContent ?? ""
        ).includes(m),
      modelo,
    );
    if (same) return;
    await clickText("section.declarations-workspace header", "button", [
      label("workspace.declarations.destination.overview"),
    ]);
    await sleep(1000);
  }
  await openDeclaration(rowOf(modelo));
}

/** Geometry of the open declaration workspace, from the page. */
const workspaceGeometry = () =>
  exec(() => {
    const rect = (e) => {
      const b = e.getBoundingClientRect();
      return {
        left: b.left,
        top: b.top,
        right: b.right,
        bottom: b.bottom,
        height: b.height,
      };
    };
    const section = document.querySelector("section.declarations-workspace");
    if (!section) return null;
    const header = section.querySelector("header");
    const tabs = section.querySelector('[role="tablist"]');
    const form = section.querySelector("[data-modelo-form]");
    return {
      viewport: [innerWidth, innerHeight],
      section: rect(section),
      sectionScrollTop: section.scrollTop,
      sectionOverflowY: getComputedStyle(section).overflowY,
      header: header && rect(header),
      tabs: tabs && rect(tabs),
      form: form && {
        ...rect(form),
        scrollHeight: form.scrollHeight,
        clientHeight: form.clientHeight,
      },
    };
  });

ux(
  "UX-01 declaration form keeps a usable height beside the prior-values offer",
  async () => {
    await open("100");
    await sleep(1500);
    const g = await workspaceGeometry();
    assert(g?.form, "the form of the open declaration is drawn");
    const room = g.section.bottom - g.section.top;
    assert(
      g.form.clientHeight >= Math.min(200, room / 3),
      `the form shows ${g.form.clientHeight}px of a ${Math.round(room)}px pane ` +
        `(form scrollHeight ${g.form.scrollHeight}); the prior-values offer takes the rest`,
    );
  },
);

ux("UX-02 declaration header and view tabs stay in view", async () => {
  await open("100");
  await sleep(1500);
  const g = await workspaceGeometry();
  assert(g?.header, "the declaration header is drawn");
  assert(
    g.header.top >= g.section.top - 1 && g.tabs.top >= g.section.top - 1,
    `header top ${Math.round(g.header.top)}px and tabs top ${Math.round(g.tabs.top)}px ` +
      `are above the pane top ${Math.round(g.section.top)}px; the pane (overflow-y ` +
      `${g.sectionOverflowY}) is scrolled by ${Math.round(g.sectionScrollTop)}px`,
  );
});

const SECTION = "section.declarations-workspace";
const VIEWS = `${SECTION} [role="tablist"]`;

/** Collapse the prior-values offer when it is open, so later checks measure other causes. */
async function hidePriorValues() {
  await clickText("section[data-prior-values]", "button", ["Ocultar"]).catch(
    () => false,
  );
  await sleep(500);
}

ux(
  "UX-03 the hidden prior-values offer stays hidden after a view change",
  async () => {
    await open("100");
    await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    const offered = await exec(
      () => !!document.querySelector("section[data-prior-values]"),
    );
    if (!offered)
      assert.fail(
        "UNMEASURED: the form draws no prior-values offer, so there is nothing to hide",
      );
    await hidePriorValues();
    const listed = () =>
      exec(
        () => document.querySelectorAll("section[data-prior-values] li").length,
      );
    assert.equal(await listed(), 0, "the offer is collapsed after Ocultar");
    const away = await chooseTab(VIEWS, label("workspace.modelo.step.review"));
    const back = await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    if (away === null || back === null)
      assert.fail(
        "UNMEASURED: a view tab was not offered, so the view change was not made",
      );
    assert.equal(
      await listed(),
      0,
      "the offer the person hid is open again after switching to Comprobar and back",
    );
  },
);

for (const [width, height] of [
  [1280, 800],
  [1024, 640],
  [900, 600],
]) {
  ux(`UX-04 form keeps room to work at ${width}x${height}`, async () => {
    await open("100");
    await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    const inner = await setSize(width, height);
    const short = sizeShortfall(inner, [width, height]);
    if (short) assert.fail(`UNMEASURED: ${short}`);
    await hidePriorValues();
    const g = await workspaceGeometry();
    const pane = g.section.bottom - g.section.top;
    assert(
      g.form.clientHeight >= 150,
      `form scroller is ${g.form.clientHeight}px high (scrollHeight ${g.form.scrollHeight}) in a ` +
        `${Math.round(pane)}px pane at ${g.viewport.join("x")}; the header, tabs, notices and ` +
        `details panel are fixed and take the rest`,
    );
    await setSize(...DEFAULT_SIZE);
  });
}

ux(
  "UX-05 the details and side panels beside the form can be resized",
  async () => {
    await open("100");
    await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    await hidePriorValues();
    const handles = await exec(
      (sel) =>
        [...document.querySelectorAll(`${sel} [role="separator"]`)].filter(
          (e) => e.getClientRects().length > 0,
        ).length,
      SECTION,
    );
    assert(
      handles >= 1,
      `no resize handle (role=separator) in the workspace: ${handles}`,
    );
  },
);

ux(
  "UX-06 the side panel (to do and outline) stays reachable in a narrow pane",
  async () => {
    await open("100");
    await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    const inner = await setSize(900, 600);
    try {
      const short = sizeShortfall(inner, [900, 600]);
      if (short) assert.fail(`UNMEASURED: ${short}`);
      const reachable = await exec(
        (sel, name) => {
          const side = document.querySelector(
            `${sel} aside[aria-label=${JSON.stringify(name)}]`,
          );
          const shown = !!side && side.getClientRects().length > 0;
          const opener = [...document.querySelectorAll(`${sel} button`)].some(
            (b) =>
              b.getClientRects().length > 0 &&
              (b.getAttribute("aria-label") ?? "").includes(name),
          );
          return {
            shown,
            opener,
            display: side && getComputedStyle(side).display,
          };
        },
        SECTION,
        label("desktop.modelo.side.label"),
      );
      assert(
        reachable.shown || reachable.opener,
        `the "${label("desktop.modelo.side.label")}" panel is display:${reachable.display} at 900x600 ` +
          `and no control opens it`,
      );
    } finally {
      await setSize(...DEFAULT_SIZE);
    }
  },
);

ux("UX-07 form page tabs are named in words, not registry paths", async () => {
  await open("100");
  await chooseTab(VIEWS, label("desktop.modelo.view.form"));
  const names = await exec((name) => {
    const list = document.querySelector(
      `[role="tablist"][aria-label=${JSON.stringify(name)}]`,
    );
    return [...(list?.querySelectorAll('[role="tab"]') ?? [])].map((t) =>
      (t.textContent ?? "").replace(/\s+/g, " ").trim(),
    );
  }, label("desktop.modelo.form.pages"));
  assert(names.length > 0, "the form offers page tabs");
  const raw = names.filter((n) => /[a-z][A-Z]|\w\/\w/.test(n));
  assert.deepEqual(
    raw,
    [],
    `page tabs named by registry path: ${raw.join(" | ")}`,
  );
});

// ---------------------------------------------------------------------------
// Rail pages: resize and clipping. Each probe reports what it measured as a
// test diagnostic (one JSON object per page, probe and size) and asserts
// nothing: a defect is read from the report, and a page the probe cannot reach
// is reported as not reached with the reason.
// ---------------------------------------------------------------------------

const AUDIT_SIZES = [DEFAULT_SIZE, [1280, 800], [1024, 640], [900, 600]];

// A page or section a test was meant to measure and could not reach is
// collected here, and the test is then not a pass (see ux below).
const unreached = new WeakMap();
const report = (t, record) => {
  if (record.reached === false) {
    const list = unreached.get(t) ?? [];
    list.push(
      `${record.page} at ${record.size?.join?.("x") ?? "?"}: ${record.reason}`,
    );
    unreached.set(t, list);
  }
  t.diagnostic(JSON.stringify(record));
};

/** Record that `page` at `size` was not measured, so the test is not a pass. */
const unmeasured = (t, page, size, reason) =>
  report(t, { page, size, reached: false, reason });

/** Why the window did not reach the requested size, or null when it did. */
const sizeShortfall = (inner, requested) =>
  inner[0] > requested[0] || inner[1] > requested[1]
    ? `the window stayed at ${inner.join("x")}, larger than the requested ${requested.join("x")}`
    : null;

/** Measure the page now drawn and report it. */
async function measure(t, page, size, root, options) {
  const audit = await exec(paneAudit, root, options);
  const errors = await exec(pageErrors);
  const geometry = await exec(pageGeometry);
  report(t, {
    page,
    size,
    reached: audit.found === true,
    ...(audit.found === true
      ? {}
      : {
          reason: `no shown element matches ${root}, so nothing was measured`,
        }),
    audit,
    error: {
      boundary: errors.boundary,
      crash: errors.crash,
      empty: errors.empty,
    },
    geometry: {
      docScroll: geometry.docScroll,
      unreachable: geometry.unreachable.length,
      unreachableFirst: geometry.unreachable.slice(0, 5),
      overflowHidden: geometry.overflowHidden.length,
    },
  });
}

/**
 * Run `probe(inner, requested)` at each audit size; a throw, a size the window
 * did not reach, or a size that repeats an earlier one is reported as not reached.
 */
async function atSizes(t, page, probe) {
  const seen = new Set();
  try {
    for (const size of AUDIT_SIZES) {
      const inner = await setSize(...size);
      const short =
        sizeShortfall(inner, size) ??
        (seen.has(inner.join("x"))
          ? `the requested ${size.join("x")} gave ${inner.join("x")} again, so this size was not reached`
          : null);
      seen.add(inner.join("x"));
      if (short) {
        unmeasured(t, page, inner, short);
        continue;
      }
      try {
        await probe(inner, size);
      } catch (error) {
        report(t, {
          page,
          size: inner,
          reached: false,
          reason: `probe failed: ${error.message}`,
        });
      }
    }
  } finally {
    await setSize(...DEFAULT_SIZE);
  }
}

/** Open a rail page and measure it; report why when it cannot be reached. */
const pageProbe = (t, page, id, root, options, attr) =>
  atSizes(t, page, async (size) => {
    const got = await openRailPage(id, root, attr);
    if (!got.reached)
      return report(t, { page, size, reached: false, reason: got.reason });
    await sleep(700);
    await measure(t, page, size, root, options);
  });

// The ids are the section tokens of the ledger's locale keys
// (desktop.ledger.section.<id>); the words come from label().
const LEDGER_TABS = ["movements", "invoices", "documents", "assets"];
const LEDGER_SETUP = ["rules", "registers", "health"];

ux(
  "UX-08 ledger sections keep their header and scroller at each size",
  async (t) => {
    await atSizes(t, "ledger", async (size) => {
      const got = await openRailPage("ledger", "section.ledger-page");
      if (!got.reached) {
        report(t, { page: "ledger", size, reached: false, reason: got.reason });
        return;
      }
      for (const id of [...LEDGER_TABS, ...LEDGER_SETUP]) {
        const page = `ledger/${id}`;
        const opened = await openLedgerSection(
          id,
          LEDGER_SETUP.includes(id) ? LEDGER_SETUP : null,
        );
        if (!opened.reached) {
          report(t, { page, size, reached: false, reason: opened.reason });
          continue;
        }
        await sleep(700);
        await measure(t, page, size, "section.ledger-page");
      }
    });
  },
);

ux(
  "UX-08a movements grid cells are never named by their generated id",
  async (t) => {
    await atSizes(t, "ledger/movements", async (size) => {
      const got = await openRailPage("ledger", "section.ledger-page");
      const opened = got.reached
        ? await openLedgerSection("movements", null)
        : got;
      if (!opened.reached) {
        report(t, {
          page: "ledger/movements",
          size,
          reached: false,
          reason: opened.reason,
        });
        return;
      }
      const all = await openAllPeriods();
      if (!all.reached) {
        report(t, {
          page: "ledger/movements",
          size,
          reached: false,
          reason: all.empty ? "world has no movements" : all.reason,
        });
        return;
      }
      await sleep(700);
      // A cell that draws nothing has no text to name it, and the platform's
      // accessibility tree then falls back to its element id.
      const cells = await win.browser.$$(
        'section.ledger-page [role="grid"] [role="gridcell"]',
      );
      if (cells.length === 0) {
        report(t, {
          page: "ledger/movements",
          size,
          reached: false,
          reason: "the movements grid drew no cells",
        });
        return;
      }
      const named = [];
      for (const cell of cells) {
        const id = await cell.getAttribute("id");
        const name = await cell.getComputedLabel();
        named.push({ id, name });
      }
      const bad = named.filter(
        ({ id, name }) => name === id || /^_r_/.test(name ?? ""),
      );
      assert.deepEqual(
        bad,
        [],
        `${bad.length} of ${named.length} movements cells are named by their generated id at ${size.join("x")}`,
      );
    });
  },
);

ux("UX-09 profile keeps its header and scroller at each size", async (t) => {
  await pageProbe(t, "profile", "profile", "section.user-profile-page");
});

ux(
  "UX-10 profile household stays inside the profile pane at each size",
  async (t) => {
    await atSizes(t, "profile/household", async (size) => {
      const got = await openRailPage("profile", "section.user-profile-page");
      if (!got.reached) {
        report(t, {
          page: "profile/household",
          size,
          reached: false,
          reason: got.reason,
        });
        return;
      }
      const found = await waitFor(
        () => exec(() => !!document.querySelector("[data-household]")),
        { timeout: 15_000, what: "the household", soft: true },
      );
      if (!found) {
        report(t, {
          page: "profile/household",
          size,
          reached: false,
          reason:
            "no [data-household]: the host offers no profile companions, a detail search is " +
            "active, or the profile has not loaded",
        });
        return;
      }
      await exec(() =>
        document
          .querySelector("[data-household]")
          ?.scrollIntoView({ block: "end" }),
      );
      await sleep(700);
      await measure(t, "profile/household", size, "[data-household]");
    });
  },
);

ux(
  "UX-11 settings popover keeps its header and fits the window at each size",
  async (t) => {
    await atSizes(t, "settings", async (size) => {
      try {
        const got = await openRailPage(
          "settings",
          ".settings",
          "aria-expanded",
        );
        if (!got.reached) {
          report(t, {
            page: "settings",
            size,
            reached: false,
            reason: got.reason,
          });
          return;
        }
        await sleep(700);
        await measure(t, "settings", size, ".settings", {
          header: ".settings h2",
        });
      } finally {
        await closeSettings();
      }
    });
  },
);

ux("UX-12 AEAT sync keeps its header and scroller at each size", async (t) => {
  await pageProbe(t, "aeat-sync", "aeat-sync", "section.aeat-sync-page");
});

const DOCUMENT_HISTORY_SKIP = "history.length is";

ux("UX-13 back and forward move between the pages visited", async (t) => {
  await setSize(...DEFAULT_SIZE);
  const sequence = [
    ["ledger", "section.ledger-page"],
    ["profile", "section.user-profile-page"],
    ["aeat-sync", "section.aeat-sync-page"],
  ];
  const visited = [];
  for (const [id, root] of sequence) {
    const got = await openRailPage(id, root);
    await sleep(700);
    visited.push({ id, ...got, shown: await exec(pageNow) });
  }
  report(t, { probe: "history", step: "visited", visited });
  for (const page of visited)
    if (!page.reached)
      unmeasured(t, `history/${page.id}`, DEFAULT_SIZE, page.reason);

  const step = async (how, act) => {
    const before = await exec(pageNow);
    let reason = null;
    try {
      await act();
    } catch (error) {
      reason = `${how} not done: ${error.message}`;
    }
    await sleep(1000);
    const after = await exec(pageNow);
    report(t, {
      probe: "history",
      how,
      before,
      after,
      changed: JSON.stringify(before) !== JSON.stringify(after),
      reason,
    });
    // The document-history calls are a deliberate safety skip (they could
    // leave the page); the chords and pointer buttons carry the claim.
    if (reason && !reason.includes(DOCUMENT_HISTORY_SKIP))
      unmeasured(t, `history/${how}`, DEFAULT_SIZE, reason);
  };
  const blur = () => exec(() => document.activeElement?.blur?.());
  const chord = (key) => async () => {
    await blur();
    await win.browser.keys(["Alt", key]);
  };
  // The shell binds the pointer's side buttons on the window's mouseup.
  const side = (button) => () =>
    exec((button) => {
      document.body.dispatchEvent(
        new MouseEvent("mouseup", { button, bubbles: true, cancelable: true }),
      );
    }, button);

  // The shell never moves the document's own history (that would unload the
  // window), so it is called only where it cannot leave the page.
  const documentLength = await exec(() => history.length);
  const documentHistory = (call) => async () => {
    if (documentLength > 1 && !process.env.CADRUMO_UX_DOCUMENT_HISTORY)
      throw new Error(
        `${DOCUMENT_HISTORY_SKIP} ${documentLength}; set CADRUMO_UX_DOCUMENT_HISTORY to call it`,
      );
    await exec((call) => history[call](), call);
  };
  await step("history.back()", documentHistory("back"));
  await step("history.forward()", documentHistory("forward"));
  await step("Alt+ArrowLeft", chord("ArrowLeft"));
  await step("Alt+ArrowLeft again", chord("ArrowLeft"));
  await step("Alt+ArrowRight", chord("ArrowRight"));
  await step("pointer back button", side(3));
  await step("pointer forward button", side(4));
});

// ---------------------------------------------------------------------------
// Modelo header, rail reach, details arrangement and field labels. Each check
// reports what it measured as a test diagnostic and then asserts, in one
// closing assert that names the defect.
// ---------------------------------------------------------------------------

const NEXT_ACTIONS = [
  "fill",
  "confirm",
  "resolve",
  "export",
  "export_again",
  "record_after_file",
  "calculate",
  "recalculate",
  "verify",
  "apply",
  "add_receipt",
];

/** Sample the declaration header on every mutation and every 10 ms, in the page. */
function pageStartHeaderSampler(nextLabels, busyText) {
  const state = {
    samples: 0,
    busy: 0,
    busyWithNext: 0,
    nextShown: 0,
    ariaBusy: 0,
    examples: [],
  };
  const sample = () => {
    const header = document.querySelector(
      "section.declarations-workspace header",
    );
    if (!header) return;
    const norm = (t) => (t ?? "").replace(/\s+/g, " ").trim();
    const next = [...header.querySelectorAll("button")]
      .filter((b) => b.getClientRects().length > 0)
      .map((b) => norm(b.textContent))
      .filter((text) => nextLabels.includes(text));
    const busy = [...header.querySelectorAll('[role="status"]')].some(
      (e) =>
        e.getClientRects().length > 0 && norm(e.textContent).includes(busyText),
    );
    const ariaBusy = header.querySelectorAll('[aria-busy="true"]').length;
    state.samples += 1;
    if (busy) state.busy += 1;
    if (next.length > 0) state.nextShown += 1;
    if (ariaBusy > 0) state.ariaBusy += 1;
    if (busy && next.length > 0) {
      state.busyWithNext += 1;
      if (state.examples.length < 5) state.examples.push({ next, ariaBusy });
    }
  };
  const observer = new MutationObserver(sample);
  const header = document.querySelector(
    "section.declarations-workspace header",
  );
  if (header)
    observer.observe(header, {
      subtree: true,
      childList: true,
      attributes: true,
      characterData: true,
    });
  state.timer = setInterval(sample, 10);
  state.observer = observer;
  window.__uxHeaderSampler = state;
}

/** Stop the sampler and answer its counts. */
function pageStopHeaderSampler() {
  const state = window.__uxHeaderSampler;
  if (!state) return null;
  clearInterval(state.timer);
  state.observer.disconnect();
  delete window.__uxHeaderSampler;
  const { samples, busy, busyWithNext, nextShown, ariaBusy, examples } = state;
  return { samples, busy, busyWithNext, nextShown, ariaBusy, examples };
}

ux(
  "UX-14 the Modelo header shows busy and no stale next step while the form is re-read",
  async (t) => {
    await open("100");
    await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    const nextLabels = NEXT_ACTIONS.map((action) =>
      label(`workspace.modelo.next_button.${action}`),
    );
    await exec(
      pageStartHeaderSampler,
      nextLabels,
      label("desktop.navigation.busy"),
    );
    let result;
    let pressed = null;
    let problem = null;
    try {
      // The header's busy state is the window reading the declaration again
      // after its own settled write; a view change never triggers it, so the
      // check presses the header's own write and samples the read after it.
      const busyText = label("desktop.navigation.busy");
      // Opening the form reads it; until that read lands the header offers no
      // step, so the check waits for the header to name one before judging.
      let head =
        (await waitFor(
          async () => {
            const now = await exec(
              pageHeaderStep,
              nextActionLabels(),
              busyText,
            );
            return now.action && !now.busy ? now : null;
          },
          {
            timeout: 30_000,
            what: "the header to offer its next step",
            soft: true,
            interval: 500,
          },
        )) ?? (await exec(pageHeaderStep, nextActionLabels(), busyText));
      // A fresh declaration asks to be filled first; the form's statements
      // answer it as a filer does, and the header then offers apply.
      if (head.action === "fill") {
        await stageStatements(busyText);
        await sleep(1500);
        head = await exec(pageHeaderStep, nextActionLabels(), busyText);
      }
      if (
        head.action &&
        WRITING_ACTIONS.includes(head.action) &&
        !head.disabled
      ) {
        pressed = head.action;
        problem = await pressHeaderAction(head.action, []);
        await sleep(2000);
      } else
        unmeasured(
          t,
          "modelo-header-reread",
          null,
          `the header offers no enabled write to press (next action ${head.action ?? "none"}${head.disabled ? ", disabled" : ""})`,
        );
    } finally {
      result = await exec(pageStopHeaderSampler);
    }
    report(t, {
      probe: "modelo-header-reread",
      write: pressed ?? "none pressed",
      problem,
      ...result,
    });
    if (pressed && problem)
      unmeasured(
        t,
        "modelo-header-reread",
        null,
        `the ${pressed} press: ${problem}`,
      );
    assert(result, "the header sampler ran");
    if (pressed && !problem && (result.samples === 0 || result.busy === 0))
      unmeasured(
        t,
        "modelo-header-reread",
        null,
        `after the window's own ${pressed} settled, the header showed busy in ${result.busy} of ${result.samples} samples (every header mutation is sampled), so a stale next step beside busy was not observable`,
      );
    assert.equal(
      result.busyWithNext,
      0,
      `the header offered a next step while it said the window was reading: ` +
        `${result.busyWithNext} of ${result.samples} samples (${result.busy} showed busy)`,
    );
  },
);

const RAIL_PAGES = [
  ["declarations", ".declarations-page, section.declarations-workspace"],
  ["ledger", "section.ledger-page"],
  ["profile", "section.user-profile-page"],
  ["aeat-sync", "section.aeat-sync-page"],
];

/** Rects of the rail's Settings and panel buttons, and its compactness. */
function pageRailReach() {
  const rem =
    parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
  const rect = (el) => {
    if (!el) return null;
    const b = el.getBoundingClientRect();
    return {
      left: Math.round(b.left),
      top: Math.round(b.top),
      right: Math.round(b.right),
      bottom: Math.round(b.bottom),
    };
  };
  const inside = (r) =>
    !!r &&
    r.left >= 0 &&
    r.top >= 0 &&
    r.right <= innerWidth &&
    r.bottom <= innerHeight;
  const settings = rect(document.querySelector('[data-rail="settings"]'));
  const panel = rect(document.querySelector('[data-rail="panel"]'));
  const group = document.querySelector(".rail .rail-group");
  return {
    viewport: [innerWidth, innerHeight],
    settings,
    panel,
    settingsInside: inside(settings),
    panelInside: inside(panel),
    compactExpected: innerHeight <= 48 * rem,
    compactObserved: !!group && getComputedStyle(group).rowGap === "0px",
  };
}

/** The agent composer's rect, or null when it is not drawn. */
function pageComposer(name) {
  const box = [...document.querySelectorAll("textarea")].find(
    (e) =>
      e.getAttribute("aria-label") === name && e.getClientRects().length > 0,
  );
  if (!box) return null;
  const b = box.getBoundingClientRect();
  const r = {
    left: Math.round(b.left),
    top: Math.round(b.top),
    right: Math.round(b.right),
    bottom: Math.round(b.bottom),
  };
  return {
    ...r,
    inside:
      r.left >= 0 &&
      r.top >= 0 &&
      r.right <= innerWidth &&
      r.bottom <= innerHeight,
  };
}

ux(
  "UX-15 the rail's last buttons and the agent composer stay inside the window",
  async (t) => {
    const failures = [];
    const agentPressed = () =>
      exec(
        () =>
          document
            .querySelector('[data-rail="agent"]')
            ?.getAttribute("aria-pressed") === "true",
      );
    const agentWasShown = await agentPressed();
    await atSizes(t, "rail", async (size, requested) => {
      const reach = await exec(pageRailReach);
      report(t, { probe: "rail-reach", size, ...reach });
      if (size[0] <= 1024) {
        if (!reach.settingsInside)
          failures.push(`settings outside at ${size.join("x")}`);
        if (!reach.panelInside)
          failures.push(`panel toggle outside at ${size.join("x")}`);
      }
      if (reach.compactExpected !== reach.compactObserved)
        failures.push(
          `rail compact is ${reach.compactObserved} at ${size.join("x")}, expected ${reach.compactExpected}`,
        );
      for (const [id, root] of RAIL_PAGES) {
        const got = await openRailPage(id, root);
        if (!got.reached) {
          report(t, {
            probe: "composer",
            page: id,
            size,
            reached: false,
            reason: got.reason,
          });
          continue;
        }
        await sleep(700);
        const name = label("desktop.agent.message_label");
        let composer = await exec(pageComposer, name);
        let opened = false;
        if (!composer && !(await agentPressed())) {
          await clickSelector('[data-rail="agent"]');
          opened = true;
          await sleep(1200);
          composer = await exec(pageComposer, name);
        }
        report(t, {
          probe: "composer",
          page: id,
          size,
          composer,
          agentOpenedByCheck: opened,
        });
        if (requested[0] === 900 && requested[1] === 600) {
          if (!composer) failures.push(`no composer on ${id} at 900x600`);
          else if (!composer.inside)
            failures.push(`composer outside on ${id} at 900x600`);
        }
        if (opened && !agentWasShown) {
          await clickSelector('[data-rail="agent"]');
          await sleep(500);
        }
      }
    });
    assert.deepEqual(
      failures,
      [],
      `the rail's Settings or panel toggle, or the agent composer, lies outside the window, or ` +
        `the rail is not compact under 48rem: ${failures.join("; ")}`,
    );
  },
);

/** Geometry of the details pane, the form and their separator, in the page. */
function pageSplit(detailsName, resizeName, formSel) {
  const workspace = "section.declarations-workspace";
  const area = document.querySelector(
    `${workspace} [role=tabpanel][data-details]`,
  );
  const rect = (el) => {
    if (!el) return null;
    const b = el.getBoundingClientRect();
    return {
      left: Math.round(b.left),
      top: Math.round(b.top),
      right: Math.round(b.right),
      bottom: Math.round(b.bottom),
      width: Math.round(b.width),
      height: Math.round(b.height),
    };
  };
  const inside = (r) =>
    !!r &&
    r.left >= 0 &&
    r.top >= 0 &&
    r.right <= innerWidth &&
    r.bottom <= innerHeight;
  const details = [...document.querySelectorAll(`${workspace} aside`)].find(
    (e) => e.getAttribute("aria-label") === detailsName,
  );
  const line = [
    ...document.querySelectorAll(`${workspace} [role="separator"]`),
  ].find((e) => e.getAttribute("aria-label") === resizeName);
  const formBox = document.querySelector(`${workspace} ${formSel}`);
  const d = rect(details);
  const f = rect(formBox);
  return {
    placement: area?.getAttribute("data-details") ?? null,
    orientation: line?.getAttribute("aria-orientation") ?? null,
    valueNow: line?.getAttribute("aria-valuenow") ?? null,
    details: d,
    form: f,
    detailsInside: inside(d),
    formInside: inside(f),
    beside: !!d && !!f && f.right <= d.left + 1,
    under: !!d && !!f && f.bottom <= d.top + 1,
  };
}

const splitNow = () =>
  exec(
    pageSplit,
    label("desktop.modelo.details.label"),
    label("desktop.modelo.details.resize"),
    "[data-modelo-form]",
  );

/** Put the details in `placement` ("side" or "bottom") by the placement toggle. */
async function arrangeDetails(placement) {
  const now = await splitNow();
  if (now.placement === placement) return now;
  await setPaneToggle("placement", placement === "side");
  await sleep(500);
  return splitNow();
}

/** Whether the placement toggle is held (aria-disabled) and the reason it gives. */
function pagePlacementHold() {
  const el = document.querySelector(
    'section.declarations-workspace [data-pane-toggle="placement"]',
  );
  return {
    disabled: el?.getAttribute("aria-disabled") === "true",
    reason: el?.getAttribute("aria-description") ?? "",
  };
}

/** Focus the details separator and send keys to it. */
async function keyLine(...keys) {
  const focused = await exec((name) => {
    const line = [
      ...document.querySelectorAll(
        'section.declarations-workspace [role="separator"]',
      ),
    ].find((e) => e.getAttribute("aria-label") === name);
    line?.focus();
    return document.activeElement === line;
  }, label("desktop.modelo.details.resize"));
  if (!focused) throw new Error("the details separator takes no focus");
  for (const key of keys) await win.browser.keys(key);
  await sleep(500);
}

const extent = (split) =>
  split.placement === "side" ? split.details?.width : split.details?.height;

ux(
  "UX-16 the details sit beside or under the form by a toggle, keep the choice, and resize either way",
  async (t) => {
    await open("100");
    await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    const failures = [];
    const original = {
      side: await paneToggleState("side"),
      details: await paneToggleState("details"),
      placement: null,
    };
    try {
      assert(original.details !== null, "the form offers a details toggle");
      await setPaneToggle("details", true);
      original.placement = await paneToggleState("placement");
      assert(
        original.placement !== null,
        `no "${label("desktop.modelo.details.beside")}" toggle with the details shown`,
      );

      // Round trip: on, beside; off, stacked; the choice survives leaving the page.
      const on = await arrangeDetails("side");
      report(t, {
        probe: "placement",
        step: "on",
        pressed: await paneToggleState("placement"),
        ...on,
      });
      if (!on.beside || on.placement !== "side")
        failures.push("pressed on, the details are not beside the form");
      const off = await arrangeDetails("bottom");
      report(t, {
        probe: "placement",
        step: "off",
        pressed: await paneToggleState("placement"),
        ...off,
      });
      if (!off.under || off.placement !== "bottom")
        failures.push("pressed off, the details are not under the form");
      await arrangeDetails("side");
      const away = await openRailPage("ledger", "section.ledger-page");
      if (!away.reached)
        unmeasured(
          t,
          "placement/after-navigation",
          null,
          `the page was not left: ${away.reason}`,
        );
      await sleep(700);
      const back = await openRailPage("declarations", SECTION);
      if (!back.reached) await openDeclaration(rowOf("100"));
      await sleep(1500);
      await chooseTab(VIEWS, label("desktop.modelo.view.form"));
      // The form is drawn some time after the page returns; reading the
      // arrangement before it is drawn measures nothing.
      const drawn = await waitFor(
        async () => (await paneToggleState("placement")) !== null,
        {
          timeout: 20_000,
          what: "the Modelo form's placement toggle",
          soft: true,
        },
      );
      const kept = await splitNow();
      report(t, {
        probe: "placement",
        step: "after-navigation",
        away,
        drawn: !!drawn,
        ...kept,
      });
      if (!drawn)
        unmeasured(
          t,
          "placement/after-navigation",
          null,
          "the Modelo form was not drawn again after leaving the page",
        );
      else if (kept.placement !== "side")
        failures.push(
          `the choice did not survive leaving the page (${kept.placement})`,
        );

      // Separator travel in both arrangements, rail shown and hidden, at each size.
      for (const size of AUDIT_SIZES) {
        const inner = await setSize(...size);
        const short = sizeShortfall(inner, size);
        if (short) {
          unmeasured(t, "modelo-split", inner, short);
          continue;
        }
        for (const railOn of [true, false]) {
          for (const placement of ["side", "bottom"]) {
            const page = `modelo-split/${placement}/rail-${railOn ? "shown" : "hidden"}`;
            try {
              const sideState = await setPaneToggle("side", railOn);
              const detailsState = await setPaneToggle("details", true);
              const arranged = await arrangeDetails(placement);
              // The window holds the details beside the form where there is
              // no room under it: the toggle is aria-disabled and must say
              // why. A held arrangement is measured, not unreached.
              const held =
                arranged.placement !== placement
                  ? await exec(pagePlacementHold)
                  : null;
              if (held?.disabled) {
                const reason = held.reason.trim();
                const readable =
                  reason.length > 0 &&
                  reason !== "desktop.modelo.details.under_held";
                report(t, {
                  page,
                  size: inner,
                  held: true,
                  reason,
                  readable,
                  placement: arranged.placement,
                });
                if (!readable)
                  failures.push(
                    `${page} at ${inner.join("x")}: the placement toggle is held without a readable reason (${JSON.stringify(reason)})`,
                  );
                continue;
              }
              if (
                sideState !== String(railOn) ||
                detailsState !== "true" ||
                arranged.placement !== placement
              ) {
                unmeasured(
                  t,
                  page,
                  inner,
                  `the arrangement was not reached (rail toggle ${sideState}, details toggle ${detailsState}, placement ${arranged.placement})`,
                );
                continue;
              }
              const start = await splitNow();
              await keyLine("Home");
              const least = await splitNow();
              await keyLine("End");
              const most = await splitNow();
              await keyLine("Home");
              const shrunk = await splitNow();
              const grew = extent(most) > extent(least);
              const shrank = extent(shrunk) < extent(most);
              const inWindow =
                least.detailsInside &&
                least.formInside &&
                most.detailsInside &&
                most.formInside;
              report(t, {
                page,
                size: inner,
                start: extent(start),
                least: extent(least),
                most: extent(most),
                afterHome: extent(shrunk),
                grew,
                shrank,
                inWindow,
                orientation: most.orientation,
                rects: { least, most },
              });
              if (!grew || !shrank)
                failures.push(
                  `${page} at ${inner.join("x")}: separator does not move both ways`,
                );
              if (!inWindow)
                failures.push(
                  `${page} at ${inner.join("x")}: a pane lies outside the window`,
                );
            } catch (error) {
              failures.push(`${page} at ${inner.join("x")}: ${error.message}`);
              report(t, {
                page,
                size: inner,
                reached: false,
                reason: error.message,
              });
            }
          }
        }
      }
    } finally {
      await setSize(...DEFAULT_SIZE);
      if (original.side !== null)
        await setPaneToggle("side", original.side === "true");
      if (original.placement !== null)
        await setPaneToggle("placement", original.placement === "true");
      if (original.details !== null)
        await setPaneToggle("details", original.details === "true");
    }
    assert.deepEqual(
      failures,
      [],
      `the details toggle or its separator fails a person: ${failures.join("; ")}`,
    );
  },
);

/** Widths of the field-row labels of the form drawn, in the page. */
function pageLabelWidths() {
  const widths = [];
  for (const row of document.querySelectorAll(
    "[data-modelo-form] [role=row][data-key]",
  )) {
    if (!row.getClientRects().length) continue;
    const cell = row.querySelector(":scope > [role=gridcell]:nth-child(2)");
    const holder = cell?.querySelector(":scope > span > span.min-w-0") ?? cell;
    if (!holder) continue;
    widths.push(Math.round(holder.getBoundingClientRect().width));
  }
  return widths;
}

ux("UX-17 every field-row label is at least 120 px wide", async (t) => {
  await open("100");
  await chooseTab(VIEWS, label("desktop.modelo.view.form"));
  const narrow = [];
  await atSizes(t, "modelo-field-labels", async (size) => {
    await sleep(500);
    const widths = await exec(pageLabelWidths);
    const min = widths.length ? Math.min(...widths) : null;
    report(t, {
      probe: "field-label-width",
      size,
      rows: widths.length,
      minLabel: min,
    });
    if (widths.length === 0)
      unmeasured(t, "modelo-field-labels", size, "no field-row labels found");
    else if (min < 120) narrow.push(`${size.join("x")}: ${min}px`);
  });
  assert.deepEqual(
    narrow,
    [],
    `a field-row label is narrower than 120px (or no row was drawn): ${narrow.join("; ")}`,
  );
});

// ---------------------------------------------------------------------------
// Scrollbars and the mouse wheel; the three pane toggles.
// ---------------------------------------------------------------------------

/**
 * Measure every scroll container under `root` and wheel each one. A container
 * the person can scroll (overflow-y auto or scroll) fails when its content
 * overflows and its scrollbar is not drawn or the wheel does not move it.
 * Containers that clip with overflow-y hidden are reported, not judged: they
 * offer no scrolling by design.
 */
async function auditScrollContainers(
  t,
  page,
  size,
  root,
  failures,
  wheelFailures,
) {
  // A page reached for the first time may still be drawing its scroller, so
  // an empty answer is asked again until the page has drawn or the wait ends.
  const found =
    (await waitFor(
      async () => {
        const now = await exec(pageScrollContainers, root);
        return now.found && now.containers.length > 0 ? now : null;
      },
      {
        timeout: 15_000,
        what: `a scroll container under ${root}`,
        soft: true,
        interval: 500,
      },
    )) ?? (await exec(pageScrollContainers, root));
  if (!found.found) {
    report(t, {
      probe: "scroll",
      page,
      size,
      reached: false,
      reason: "no root",
    });
    return 0;
  }
  if (found.containers.length === 0)
    unmeasured(t, page, size, `no scroll container under ${root}`);
  let judged = 0;
  for (const c of found.containers) {
    const wheel = c.overflows
      ? await wheelContainer(c.id)
      : { moved: null, skipped: "does not overflow" };
    report(t, {
      probe: "scroll",
      page,
      size,
      container: c.el,
      overflowY: c.overflowY,
      overflows: c.overflows,
      scrollHeight: c.scrollHeight,
      clientHeight: c.clientHeight,
      scrollbarVisible: c.barVisible,
      scrollbarNumbers: {
        offsetMinusClient: c.classicWidth,
        scrollbarWidth: c.scrollbarWidth,
        webkitDisplay: c.webkitDisplay,
        webkitWidth: c.webkitWidth,
      },
      wheel,
    });
    if (!c.overflows || !c.scrollable) continue;
    judged += 1;
    const where = `${page} at ${size.join("x")}: ${c.el}`;
    if (!c.barVisible)
      failures.push(`${where} overflows with no scrollbar drawn`);
    if (wheel.unmeasured) unmeasured(t, page, size, `${c.el}: ${wheel.error}`);
    else if (!wheel.moved)
      wheelFailures.push(
        `${where} did not scroll by wheel${wheel.error ? ` (${wheel.error})` : ""}`,
      );
  }
  return judged;
}

/**
 * Wheel a scroller that is not the app's at the current size. It must move,
 * or no wheel result of the app's scrollers can be trusted.
 */
async function wheelControl(t, page, size) {
  await exec(pageWheelControl, true);
  let wheel;
  try {
    wheel = await wheelContainer("control");
  } finally {
    await exec(pageWheelControl, false);
  }
  report(t, { probe: "wheel-control", page, size, wheel });
  return wheel.moved === true;
}

ux(
  "UX-21 every overflowing scroll container shows a scrollbar and scrolls by wheel",
  async (t) => {
    const failures = [];
    const wheelFailures = [];
    const controlFailed = [];
    const judged = { profile: 0, ledger: 0, modelo: 0 };

    await atSizes(t, "profile", async (size) => {
      const got = await openRailPage("profile", "section.user-profile-page");
      if (!got.reached)
        return report(t, {
          page: "profile",
          size,
          reached: false,
          reason: got.reason,
        });
      await sleep(700);
      if (!(await wheelControl(t, "profile", size)))
        controlFailed.push(`profile at ${size.join("x")}`);
      judged.profile += await auditScrollContainers(
        t,
        "profile",
        size,
        "section.user-profile-page",
        failures,
        wheelFailures,
      );
    });

    await atSizes(t, "ledger", async (size) => {
      const got = await openRailPage("ledger", "section.ledger-page");
      if (!got.reached)
        return report(t, {
          page: "ledger",
          size,
          reached: false,
          reason: got.reason,
        });
      for (const id of [...LEDGER_TABS, ...LEDGER_SETUP]) {
        const page = `ledger/${id}`;
        const opened = await openLedgerSection(
          id,
          LEDGER_SETUP.includes(id) ? LEDGER_SETUP : null,
        );
        if (!opened.reached) {
          report(t, {
            page,
            size,
            reached: false,
            reason: opened.reason,
            blocker: await exec(pageLedgerBlocker),
          });
          await win.browser.keys("Escape");
          continue;
        }
        await sleep(700);
        judged.ledger += await auditScrollContainers(
          t,
          page,
          size,
          "section.ledger-page",
          failures,
          wheelFailures,
        );
      }
    });

    await open("100");
    await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    await atSizes(t, "modelo", async (size) => {
      await sleep(500);
      if (!(await wheelControl(t, "modelo", size)))
        controlFailed.push(`modelo at ${size.join("x")}`);
      judged.modelo += await auditScrollContainers(
        t,
        "modelo",
        size,
        SECTION,
        failures,
        wheelFailures,
      );
    });
    for (const [page, count] of Object.entries(judged))
      if (count === 0)
        unmeasured(
          t,
          page,
          null,
          "no overflowing scroll container was judged at any size",
        );

    // The wheel is judged only where the control scroller moved; where it did
    // not, the verdict is unmeasured and no per-container wheel failure is
    // added. Missing scrollbars are still judged.
    const problems = [];
    if (controlFailed.length > 0)
      problems.push(
        `UNMEASURED wheel: the ${win.devtools ? "DevTools" : "WebDriver"} wheel ` +
          (win.devtools
            ? "moved no control scroller"
            : "run lacks CADRUMO_UX_DEVTOOLS=1: the WebDriver wheel is an untrusted synthetic event (tauri-plugin-wdio-webdriver 1.5.1) and moved no scroller") +
          `, so no wheel verdict is the app's (control did not move: ${controlFailed.join("; ")})`,
      );
    else failures.push(...wheelFailures);
    if (failures.length > 0)
      problems.push(
        `a container with more content than room shows no scrollbar or ignores the wheel: ${failures.join("; ")}`,
      );
    assert.deepEqual(problems, [], problems.join(" | "));
  },
);

const TOGGLES = ["side", "details", "placement"];

/** The three pane toggles now: presence, rect, whether inside the window, icons. */
function pageToggles(names) {
  const out = {};
  for (const name of names) {
    const el = document.querySelector(
      `section.declarations-workspace [data-pane-toggle="${name}"]`,
    );
    if (!el) {
      out[name] = { present: false };
      continue;
    }
    const b = el.getBoundingClientRect();
    const drawn = el.getClientRects().length > 0 && b.width > 0 && b.height > 0;
    out[name] = {
      present: true,
      visible:
        drawn &&
        b.left >= 0 &&
        b.top >= 0 &&
        b.right <= innerWidth &&
        b.bottom <= innerHeight,
      rect: [b.left, b.top, b.right, b.bottom].map(Math.round),
      pressed: el.getAttribute("aria-pressed"),
      icons: [...el.querySelectorAll("[data-icon]")].map((i) =>
        i.getAttribute("data-icon"),
      ),
    };
  }
  return out;
}

/** Report the toggles after `step` and answer the defects found in them. */
async function snapshotToggles(t, size, step, extra = {}) {
  const toggles = await exec(pageToggles, TOGGLES);
  const vanished = TOGGLES.filter((n) => !toggles[n].present);
  const outside = TOGGLES.filter(
    (n) => toggles[n].present && !toggles[n].visible,
  );
  const icons = TOGGLES.filter((n) => toggles[n].present).map((n) => [
    n,
    toggles[n].icons.join("+"),
  ]);
  const repeated = icons
    .filter(([, icon], at) => icons.some(([, o], i) => i !== at && o === icon))
    .map(([n, icon]) => `${n}:${icon}`);
  report(t, {
    probe: "pane-toggles",
    size,
    step,
    ...extra,
    toggles,
    vanished,
    outside,
    repeatedIcons: repeated,
  });
  const where = `${step} at ${size.join("x")}`;
  return [
    ...vanished.map((n) => `${n} toggle vanished after ${where}`),
    ...outside.map((n) => `${n} toggle outside the window after ${where}`),
    ...(repeated.length
      ? [`icons repeated after ${where}: ${repeated.join(", ")}`]
      : []),
  ];
}

ux(
  "UX-19 the three pane toggles stay visible with their own icons and the stacked line moves",
  async (t) => {
    await open("100");
    await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    const failures = [];
    const original = {
      side: await paneToggleState("side"),
      details: await paneToggleState("details"),
      placement: null,
    };
    try {
      await setPaneToggle("details", true);
      original.placement = await paneToggleState("placement");
      for (const size of AUDIT_SIZES) {
        const inner = await setSize(...size);
        const step = async (name, act) => {
          let error = null;
          try {
            await act();
          } catch (failure) {
            error = failure.message;
            failures.push(`${name} at ${inner.join("x")}: ${failure.message}`);
          }
          await sleep(500);
          failures.push(...(await snapshotToggles(t, inner, name, { error })));
        };
        await step("form view", async () => {
          await chooseTab(VIEWS, label("desktop.modelo.view.form"));
          await setPaneToggle("side", true);
          await setPaneToggle("details", true);
        });
        await step("side off", () => setPaneToggle("side", false));
        await step("side on", () => setPaneToggle("side", true));
        await step("details off", () => setPaneToggle("details", false));
        await step("details on", () => setPaneToggle("details", true));
        await step("placement off", () => setPaneToggle("placement", false));
        await step("placement on", () => setPaneToggle("placement", true));
        await step("other view and back", async () => {
          await chooseTab(VIEWS, label("workspace.modelo.step.review"));
          await chooseTab(VIEWS, label("desktop.modelo.view.form"));
        });

        // The stacked line: keyboard Home and End, pane heights before and after.
        try {
          await setPaneToggle("details", true);
          await arrangeDetails("bottom");
          const start = await splitNow();
          // Where the window holds the details beside the form there is no
          // stacked line to move; UX-16 judges the held toggle's reason.
          const held =
            start.placement !== "bottom" ? await exec(pagePlacementHold) : null;
          if (held?.disabled) {
            report(t, {
              probe: "stacked-separator",
              size: inner,
              held: true,
              placement: start.placement,
            });
            continue;
          }
          if (start.placement !== "bottom")
            unmeasured(
              t,
              "stacked-separator",
              inner,
              `the details are placed ${start.placement}, not stacked`,
            );
          await keyLine("Home");
          const least = await splitNow();
          await keyLine("End");
          const most = await splitNow();
          const moved = extent(most) > extent(least);
          report(t, {
            probe: "stacked-separator",
            size: inner,
            placement: most.placement,
            start: extent(start),
            least: extent(least),
            most: extent(most),
            moved,
            orientation: most.orientation,
          });
          if (!moved)
            failures.push(
              `the stacked separator does not move at ${inner.join("x")} ` +
                `(${extent(least)} -> ${extent(most)})`,
            );
        } catch (error) {
          failures.push(
            `stacked separator at ${inner.join("x")}: ${error.message}`,
          );
          report(t, {
            probe: "stacked-separator",
            size: inner,
            reached: false,
            reason: error.message,
          });
        }
      }
    } finally {
      await setSize(...DEFAULT_SIZE);
      await setPaneToggle("details", true);
      if (original.placement !== null)
        await setPaneToggle("placement", original.placement === "true");
      if (original.side !== null)
        await setPaneToggle("side", original.side === "true");
      if (original.details !== null)
        await setPaneToggle("details", original.details === "true");
    }
    assert.deepEqual(
      failures,
      [],
      `the pane toggles fail a person: ${failures.join("; ")}`,
    );
  },
);

// ---------------------------------------------------------------------------
// The Modelo export: its busy state, the record-as-filed button after it, and
// a single click on a view tab.
// ---------------------------------------------------------------------------

const FILING_FILE_KINDS = ["boe", "xml"];
const EXPORT_WAIT_MS = 60_000;

const exportNames = () => [
  label("workspace.modelo.filing.export_file"),
  label("workspace.modelo.filing.export_again"),
];

/** The export button of the shown view panel, and what the window draws of busy. */
function pageExportState(names, busyText, notDoneText) {
  const norm = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  const shown = (e) => e.getClientRects().length > 0;
  const section = document.querySelector("section.declarations-workspace");
  const panel = [
    ...(section?.querySelectorAll('[role="tabpanel"]') ?? []),
  ].find(shown);
  const button = [...(panel?.querySelectorAll("button") ?? [])].find(
    (b) => shown(b) && names.includes(norm(b.textContent)),
  );
  return {
    found: !!button,
    disabled: button ? button.disabled : null,
    text: button ? norm(button.textContent) : null,
    around: button ? norm(button.parentElement?.innerText).slice(0, 300) : null,
    panelText: panel ? norm(panel.innerText).slice(0, 400) : null,
    notDone: !!panel && norm(panel.innerText).includes(notDoneText),
    dialog: [...document.querySelectorAll('[role="dialog"]')].some(shown),
    holdShown: [...document.querySelectorAll(".modelo-write-hold")].some(shown),
  };
}

/** Whether the declaration header shows busy or is mid-read: false when settled. */
function pageHeaderBusy(busyText) {
  const header = document.querySelector(
    "section.declarations-workspace header",
  );
  if (!header) return false;
  const norm = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  return (
    !!header.querySelector('[aria-busy="true"]') ||
    [...header.querySelectorAll('[role="status"]')].some(
      (e) =>
        e.getClientRects().length > 0 && norm(e.textContent).includes(busyText),
    )
  );
}

/** Sample every busy sign of the export every 25 ms, in the page. */
function pageStartExportSampler(names, busyText) {
  const state = { samples: 0, first: {}, last: {}, count: {} };
  const mark = (kind, now) => {
    state.count[kind] = (state.count[kind] ?? 0) + 1;
    state.first[kind] ??= now;
    state.last[kind] = now;
  };
  const sample = () => {
    const section = document.querySelector("section.declarations-workspace");
    if (!section) return;
    const norm = (text) => (text ?? "").replace(/\s+/g, " ").trim();
    const shown = (e) => e.getClientRects().length > 0;
    const now = Date.now();
    state.samples += 1;
    const header = section.querySelector("header");
    const statuses = [...section.querySelectorAll('[role="status"]')].filter(
      (e) => shown(e) && norm(e.textContent) === busyText,
    );
    const panel = [...section.querySelectorAll('[role="tabpanel"]')].find(
      shown,
    );
    const button = [...(panel?.querySelectorAll("button") ?? [])].find(
      (b) => shown(b) && names.includes(norm(b.textContent)),
    );
    const seen = {
      headerStatus: statuses.some((e) => header?.contains(e)),
      panelStatus: statuses.some((e) => !header?.contains(e)),
      panelWords: !!panel && norm(panel.innerText).includes(busyText),
      spinner: !!button?.querySelector('[data-slot="spinner"]'),
      ariaBusy: !!section.querySelector('[aria-busy="true"]'),
      buttonDisabled: button ? button.disabled : false,
    };
    for (const [kind, on] of Object.entries(seen)) if (on) mark(kind, now);
    if (Object.values(seen).some(Boolean)) mark("any", now);
  };
  state.timer = setInterval(sample, 25);
  window.__uxExportSampler = state;
  sample();
}

/** Stop the export sampler and answer its counts and first and last times. */
function pageStopExportSampler() {
  const state = window.__uxExportSampler;
  if (!state) return null;
  clearInterval(state.timer);
  delete window.__uxExportSampler;
  return {
    samples: state.samples,
    first: state.first,
    last: state.last,
    count: state.count,
  };
}

/** Press a window read-again button the declaration shows and wait for it to go. */
async function readAgainIfHeld() {
  if (
    !(await clickText(".modelo-write-hold", "button", [
      label("workspace.modelo.read_again"),
    ]))
  )
    return false;
  await waitFor(
    () => exec(() => !document.querySelector(".modelo-write-hold")),
    {
      timeout: 120_000,
      what: "the declaration to be read again",
      soft: true,
      interval: 400,
    },
  );
  await sleep(800);
  return true;
}

// The header actions a press can progress; fill, confirm and resolve only
// route to the view where the filer acts, which the audit does not do.
const PRESSABLE_ACTIONS = [
  "apply",
  "fill",
  "confirm",
  "calculate",
  "recalculate",
  "resolve",
  "verify",
];
const ROUTING_ACTIONS = ["fill", "confirm", "resolve"];
// The header actions that write and are followed by the window's own read.
const WRITING_ACTIONS = PRESSABLE_ACTIONS.filter(
  (action) => !ROUTING_ACTIONS.includes(action),
);
const STEP_TIMEOUT_MS = 600_000;

const nextActionLabels = () =>
  Object.fromEntries(
    [...NEXT_ACTIONS, "recorded"].map((action) => [
      action,
      label(`workspace.modelo.next_button.${action}`),
    ]),
  );

/** The header's one next action, whether the header is busy, and any open dialog's title. */
function pageHeaderStep(actions, busyText) {
  const norm = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  const shown = (e) => e.getClientRects().length > 0;
  const header = document.querySelector(
    "section.declarations-workspace header",
  );
  let action = null;
  let disabled = null;
  let busy = false;
  if (header) {
    busy =
      !!header.querySelector('[aria-busy="true"]') ||
      [...header.querySelectorAll('[role="status"]')].some(
        (e) => shown(e) && norm(e.textContent).includes(busyText),
      );
    for (const button of header.querySelectorAll("button")) {
      if (!shown(button)) continue;
      const name = Object.keys(actions).find(
        (key) => actions[key] === norm(button.textContent),
      );
      if (!name) continue;
      action = name;
      disabled = button.disabled;
      break;
    }
  }
  const dialog =
    [...document.querySelectorAll('[role="dialog"]')]
      .filter((e) => shown(e) && !e.matches(".sign-in"))
      .at(-1) ?? null;
  return {
    found: !!header,
    action,
    disabled,
    busy,
    headerText: norm(header?.textContent).slice(0, 300),
    dialogTitle: dialog
      ? norm(
          dialog.querySelector("h1,h2,h3,[data-slot='dialog-title']")
            ?.textContent,
        )
      : null,
  };
}

/** What the review dialog offers right now; null when no dialog is shown. */
function pageReview(apply, acknowledge, again) {
  const norm = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  const shown = (e) => e.getClientRects().length > 0;
  const dialog = [...document.querySelectorAll('[role="dialog"]')]
    .filter((e) => shown(e) && !e.matches(".sign-in"))
    .at(-1);
  if (!dialog) return null;
  const buttons = [...dialog.querySelectorAll("button")].filter(shown);
  const named = (text) => buttons.find((b) => norm(b.textContent) === text);
  const applyButton = named(apply);
  const box = [...dialog.querySelectorAll('input[type="checkbox"]')].find(
    (c) => norm(c.closest("label")?.textContent) === acknowledge,
  );
  return {
    apply: applyButton ? !applyButton.disabled : null,
    acknowledge: box ? box.checked : null,
    again: named(again) !== undefined,
    text: norm(dialog.textContent).slice(0, 600),
  };
}

/** Tick the review's acknowledgement as a press does. */
function pageAcknowledge(acknowledge) {
  const norm = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  const box = [
    ...document.querySelectorAll('[role="dialog"] input[type="checkbox"]'),
  ].find((c) => norm(c.closest("label")?.textContent) === acknowledge);
  if (!box) return false;
  if (!box.checked) box.click();
  return true;
}

/**
 * The review of the staged statements: wait for its check, apply, and close it
 * once it says it is done. Answers null when applied, else why it was not.
 */
async function answerReview(notes) {
  const dialog = '[role="dialog"]';
  const apply = label("workspace.modelo.review.apply");
  const acknowledge = label("workspace.modelo.review.acknowledge");
  const again = label("workspace.modelo.review.check_again");
  const read = () => exec(pageReview, apply, acknowledge, again);
  const ready = await waitFor(
    async () => {
      const now = await read();
      if (!now) return { gone: true };
      if (now.again) return { failed: now.text };
      if (now.apply) return { ok: true };
      if (now.acknowledge === false) {
        await exec(pageAcknowledge, acknowledge);
        notes.push("acknowledged the review notice before applying");
      }
      return null;
    },
    { timeout: 90_000, what: "the review to be ready", soft: true },
  );
  if (!ready?.ok) {
    const now = await read();
    await win.browser.keys("Escape");
    return `the review could not be applied: ${ready?.failed ?? now?.text ?? "it closed"}`;
  }
  await clickText(dialog, "button", [apply]);
  const done = label("workspace.modelo.operation.done");
  const end = await waitFor(
    async () => {
      const now = await read();
      if (!now) return { gone: true };
      if (now.text.includes(done)) return { done: true };
      if (now.again) return { failed: now.text };
      return null;
    },
    {
      timeout: STEP_TIMEOUT_MS,
      what: "the review to apply",
      soft: true,
      interval: 700,
    },
  );
  if (end?.done) {
    await clickText(dialog, "button", [label("workspace.modelo.key.close")]);
    notes.push("applied the staged statements through the review");
    return null;
  }
  if (end?.gone) {
    notes.push("applied the staged statements through the review");
    return null;
  }
  await win.browser.keys("Escape");
  return `the review did not complete: ${end?.failed ?? "no answer within the wait"}`;
}

/**
 * Answer a dialog a header step opened. The at-risk prompt is proceeded; the
 * evidence dialog is cancelled because this world states no joint-return
 * answer and the audit chooses no tax fact. Answers null, or why not.
 */
async function answerStepDialog(title, notes) {
  const dialog = '[role="dialog"]';
  // A fresh profile's set-up dialog can open over the workspace; the audit
  // configures nothing in it, as the persona spec does.
  if (title === label("desktop.setup.title")) {
    await dismissSetup();
    notes.push("dismissed the set-up dialog");
    return null;
  }
  if (title === label("workspace.modelo.calculate.at_risk_title")) {
    await clickText(dialog, "button", [
      label("workspace.modelo.calculate.at_risk_proceed"),
    ]);
    notes.push("accepted the at-risk prompt");
    return null;
  }
  if (title === label("workspace.modelo.calculate.evidence.title")) {
    await clickText(dialog, "button", [
      label("workspace.modelo.calculate.evidence.cancel"),
    ]);
    return "the calculation asked for joint-return evidence this world does not state";
  }
  const reviewTitle = label("workspace.modelo.review.title")
    .split("{")[0]
    .trim();
  if (reviewTitle && title.startsWith(reviewTitle)) return answerReview(notes);
  await win.browser.keys("Escape");
  return `unexpected dialog: ${title}`;
}

/**
 * Press the header's marked next action, answer the dialogs it opens and wait
 * for the header to be settled. Answers null, or why the step stopped.
 */
async function pressHeaderAction(action, notes) {
  const busyText = label("desktop.navigation.busy");
  const clicked = await clickText(`${SECTION} header`, "button", [
    label(`workspace.modelo.next_button.${action}`),
  ]);
  if (!clicked) return `the ${action} button was not shown at the press`;
  const started = Date.now();
  const read = () => exec(pageHeaderStep, nextActionLabels(), busyText);
  await sleep(1200);
  for (;;) {
    let quiet = 0;
    const seen = await waitFor(
      async () => {
        const now = await read();
        if (now.dialogTitle) return now;
        quiet = now.busy ? 0 : quiet + 1;
        return quiet >= 2 ? now : null;
      },
      {
        timeout: Math.max(STEP_TIMEOUT_MS - (Date.now() - started), 1000),
        what: `the ${action} to settle`,
        soft: true,
        interval: 600,
      },
    );
    if (!seen) return `the ${action} did not settle within the wait`;
    if (!seen.dialogTitle) return null;
    const declined = await answerStepDialog(seen.dialogTitle, notes);
    await waitFor(async () => !(await read()).dialogTitle, {
      timeout: 10_000,
      what: "the dialog to close",
      soft: true,
      interval: 300,
    });
    if (declined) return declined;
  }
}

/**
 * Bring the open declaration to an enabled export button on its export view.
 * From the form view it presses the header's one next action (apply, fill,
 * confirm, calculate, recalculate, resolve or verify), answers the dialogs it
 * opens, waits for the header to settle and repeats, up to eight steps. Answers
 * { reached, reason }.
 */
async function reachExport() {
  const names = exportNames();
  const busyText = label("desktop.navigation.busy");
  const notDone = label("workspace.modelo.outcome.not_done");
  const state = () => exec(pageExportState, names, busyText, notDone);
  const notes = [];
  const pressed = [];
  const stop = async (head, why) => {
    await chooseTab(VIEWS, label("workspace.modelo.filing.title"));
    const now = await state();
    return {
      reached: false,
      reason:
        `${why}; header action: ${head?.action ?? "none"}` +
        `${head?.disabled ? " (disabled)" : ""}; header: ${head?.headerText ?? ""}; ` +
        `the export button is ${now.found ? `disabled (${now.around})` : "not shown"}; ` +
        `pressed: ${pressed.join(", ") || "nothing"}${notes.length ? `; notes: ${notes.join("; ")}` : ""}; ` +
        `panel: ${now.panelText}`,
    };
  };
  for (let step = 0; step < 8; step += 1) {
    await chooseTab(VIEWS, label("workspace.modelo.filing.title"));
    await readAgainIfHeld();
    const now = await state();
    if (now.found && !now.disabled) return { reached: true };
    await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    await readAgainIfHeld();
    let head = await exec(pageHeaderStep, nextActionLabels(), busyText);
    // A button the window holds, or the busy line that replaces the next step
    // while the read after its own write runs, is not yet the declaration's
    // answer: wait for the read to settle, then judge it.
    if (head.busy && (head.disabled || !head.action)) {
      const waited = Date.now();
      const settled = await waitFor(
        async () => {
          const now = await exec(pageHeaderStep, nextActionLabels(), busyText);
          return now.busy ? null : now;
        },
        {
          timeout: STEP_TIMEOUT_MS,
          what: "the header's read to settle",
          soft: true,
          interval: 600,
        },
      );
      if (!settled)
        return stop(
          head,
          `the window was still reading after ${STEP_TIMEOUT_MS} ms`,
        );
      notes.push(`header read settled after ${Date.now() - waited} ms`);
      head = settled;
    }
    if (!head.action) return stop(head, "the header offers no next action");
    if (!PRESSABLE_ACTIONS.includes(head.action))
      return stop(
        head,
        `the header's next action is ${head.action}, which does not progress to an enabled export`,
      );
    if (head.disabled)
      return stop(head, `the ${head.action} button is disabled`);
    // Fill asks for the marked boxes; the statements the form offers answer
    // them the way a filer does, and the header then offers apply.
    if (head.action === "fill" && !pressed.includes("stage")) {
      const staging = await stageStatements(busyText);
      notes.push(`staging: ${staging.staged} (${staging.note})`);
      if (staging.staged !== "nothing") {
        pressed.push("stage");
        continue;
      }
    }
    if (ROUTING_ACTIONS.includes(head.action) && pressed.at(-1) === head.action)
      return stop(
        head,
        `${head.action} was pressed twice and only routed to a view without progress`,
      );
    pressed.push(head.action);
    const problem = await pressHeaderAction(head.action, notes);
    if (problem) return stop(head, problem);
  }
  return stop(
    await exec(pageHeaderStep, nextActionLabels(), busyText),
    "no enabled export button after eight header steps",
  );
}

/** Per-signal first and last time of a sampler result, in ms after `pressedAt`. */
function busyFromPress(sampled, pressedAt) {
  const out = {};
  for (const kind of Object.keys(sampled.count)) {
    out[kind] = {
      samples: sampled.count[kind],
      firstMs: sampled.first[kind] - pressedAt,
      lastMs: sampled.last[kind] - pressedAt,
    };
  }
  return out;
}

/**
 * Press export once with a save-picker answer queued for a file of `kind`,
 * sample the page until the file exists, and press it a second time while it
 * runs. Answers what was seen; `outcome` is "written", "wrong_kind" or "timeout".
 */
async function pressExport(kind) {
  const names = exportNames();
  const busyText = label("desktop.navigation.busy");
  const notDone = label("workspace.modelo.outcome.not_done");
  const stamp = Date.now();
  const destination = join(runDir, "exports", `ux22-${stamp}.${kind}`);
  const second = join(runDir, "exports", `ux22-${stamp}-second.${kind}`);
  const state = () => exec(pageExportState, names, busyText, notDone);

  const before = await state();
  if (!before.found || before.disabled)
    throw new Error(
      `the export button is ${before.found ? "disabled" : "not shown"} before the press`,
    );
  queueSavePicker(runDir, destination);
  const button = await exec((names) => {
    const norm = (text) => (text ?? "").replace(/\s+/g, " ").trim();
    const panel = [
      ...document.querySelectorAll(
        'section.declarations-workspace [role="tabpanel"]',
      ),
    ].find((e) => e.getClientRects().length > 0);
    const target = [...(panel?.querySelectorAll("button") ?? [])].find(
      (b) =>
        b.getClientRects().length > 0 && names.includes(norm(b.textContent)),
    );
    target?.setAttribute("data-ux-export", "1");
    return !!target;
  }, names);
  if (!button) throw new Error("the export button could not be marked");

  await exec(pageStartExportSampler, names, busyText);
  const pressedAt = Date.now();
  let sampled;
  const result = {
    kind,
    secondPress: { attempted: false },
    outcome: "timeout",
  };
  try {
    await clickSelector('[data-ux-export="1"]');
    for (;;) {
      if (existsSync(destination) && statSync(destination).size > 0) {
        result.outcome = "written";
        break;
      }
      const elapsed = Date.now() - pressedAt;
      if (elapsed > EXPORT_WAIT_MS) break;
      const now = await state();
      if (!result.secondPress.attempted && !pickerAnswerPending(runDir)) {
        // The first press is running (the picker took its answer, no file yet):
        // a second press is made only where the button is still enabled, with
        // its own answer queued so no native picker is left open.
        result.secondPress = {
          attempted: true,
          atMs: elapsed,
          buttonFound: now.found,
          buttonDisabled: now.disabled,
          couldStart: now.found && now.disabled === false,
          pressed: false,
          secondFileWritten: null,
        };
        if (result.secondPress.couldStart) {
          queueSavePicker(runDir, second);
          await clickSelector('[data-ux-export="1"]');
          result.secondPress.pressed = true;
        }
      }
      if (elapsed > 1500 && now.notDone && !pickerAnswerPending(runDir)) {
        result.outcome = "wrong_kind";
        break;
      }
      await sleep(200);
    }
  } finally {
    result.settledMs = Date.now() - pressedAt;
    sampled = await exec(pageStopExportSampler);
    await exec(() =>
      document
        .querySelector("[data-ux-export]")
        ?.removeAttribute("data-ux-export"),
    );
  }
  result.tookMs = result.settledMs;
  result.busy = sampled ? busyFromPress(sampled, pressedAt) : null;
  result.busySeen = !!sampled && (sampled.count.any ?? 0) > 0;
  result.busyVisibleMs =
    sampled && sampled.count.any ? sampled.last.any - sampled.first.any : 0;
  if (result.secondPress.pressed) {
    await sleep(3000);
    result.secondPress.secondFileWritten = existsSync(second);
  }
  return result;
}

/** Open the offers the viewer left hidden and count what the form offers; mark every untaken statement's tick. */
function pageStatementOffer() {
  for (const old of document.querySelectorAll("[data-ux-stage]"))
    old.removeAttribute("data-ux-stage");
  for (const offer of document.querySelectorAll(
    "[data-statements], [data-prior-values]",
  ))
    offer.querySelector('button[aria-expanded="false"]')?.click();
  const shown = (e) => e.getClientRects().length > 0;
  const entries = [
    ...document.querySelectorAll("[data-statements] [data-statement]"),
  ].filter(shown);
  const prior = [...document.querySelectorAll("[data-prior-entry]")].filter(
    shown,
  );
  const boxes = entries
    .map((e) => e.querySelector('input[type="checkbox"]'))
    .filter((c) => c && !c.checked);
  boxes.forEach((c, i) => c.setAttribute("data-ux-stage", String(i)));
  return {
    statements: entries.length,
    priorEntries: prior.length,
    ticked: entries.filter(
      (e) => e.querySelector('input[type="checkbox"]')?.checked,
    ).length,
    marked: boxes.length,
  };
}

/**
 * Stage every statement the form offers the way a filer does: tick them and
 * press stage, then wait for the header to offer apply. The prior-year carry
 * statements must all be declared in one change, so one alone cannot apply. A prior-values entry
 * needs a typed figure the audit world does not hold, so none is staged.
 * Answers what the form offered and what was staged.
 */
async function stageStatements(busyText) {
  const read = () => exec(pageHeaderStep, nextActionLabels(), busyText);
  const before = await read();
  if (before.action === "apply")
    return {
      offered: "an apply already",
      staged: "nothing",
      note: "already staged",
    };
  let seen = await exec(pageStatementOffer);
  await sleep(500);
  seen = await exec(pageStatementOffer);
  const offered = `${seen.statements} statement(s) and ${seen.priorEntries} prior-values entr${seen.priorEntries === 1 ? "y" : "ies"}`;
  if (!seen.marked)
    return {
      offered,
      staged: "nothing",
      note:
        seen.statements > 0
          ? "every statement was already ticked"
          : "no statement can be staged without a typed figure",
    };
  for (let index = 0; index < seen.marked; index += 1) {
    await clickSelector(`[data-ux-stage="${index}"]`);
    await sleep(200);
  }
  await sleep(400);
  const pressed = await clickText("[data-statements]", "button", [
    label("desktop.modelo.statements.stage"),
  ]);
  if (!pressed)
    return {
      offered,
      staged: "nothing",
      note: "the stage button is not shown",
    };
  const apply = await waitFor(
    async () => ((await read()).action === "apply" ? true : null),
    {
      timeout: 30_000,
      what: "the header to offer apply",
      soft: true,
      interval: 500,
    },
  );
  const now = await read();
  return {
    offered,
    staged: `${seen.marked} statement(s), ticked and staged`,
    note: apply
      ? "the header offers apply"
      : `the header offered ${now.action ?? "no action"} after staging`,
  };
}

// The persona world leaves a year's earlier returns unfiled and lets the window
// drive them, and the annual Modelo 100 reads the year's Modelo 130 quarters, so
// until those are filed it has no source for that figure and cannot calculate.
const EARLIER_MODELO = "130";

/** The record-as-filed button of the shown view panel, marked for a click; null when not shown. */
function pageRecordButton(record) {
  for (const old of document.querySelectorAll("[data-ux-record]"))
    old.removeAttribute("data-ux-record");
  const norm = (text) => (text ?? "").replace(/\s+/g, " ").trim();
  const shown = (e) => e.getClientRects().length > 0;
  const panel = [
    ...document.querySelectorAll(
      'section.declarations-workspace [role="tabpanel"]',
    ),
  ].find(shown);
  const button = [...(panel?.querySelectorAll("button") ?? [])].find(
    (b) => shown(b) && norm(b.textContent) === record,
  );
  if (!button) return null;
  button.setAttribute("data-ux-record", "1");
  return {
    disabled: button.disabled,
    around: norm(button.parentElement?.innerText).slice(0, 300),
  };
}

/**
 * Mark the accept button of the open confirmation dialog. Its words are the
 * application's, so it is found by place: the last enabled worded button of
 * the footer, after the cancel.
 */
function pageMarkAccept() {
  for (const old of document.querySelectorAll("[data-ux-accept]"))
    old.removeAttribute("data-ux-accept");
  const shown = (e) => e.getClientRects().length > 0;
  const dialog = [...document.querySelectorAll('[role="dialog"]')]
    .filter((e) => shown(e) && !e.matches(".sign-in"))
    .at(-1);
  const footer = dialog?.querySelector('[data-slot="dialog-footer"]') ?? dialog;
  const buttons = [...(footer?.querySelectorAll("button") ?? [])].filter(
    (b) => shown(b) && (b.textContent ?? "").trim() !== "" && !b.disabled,
  );
  if (buttons.length < 2) return false;
  buttons.at(-1).setAttribute("data-ux-accept", "1");
  return true;
}

/** The journey's filing step status of the open declaration, or null when not drawn. */
const filingStepStatus = () =>
  exec(
    () =>
      document
        .querySelector('[data-journey] [data-step="file"]')
        ?.getAttribute("data-status") ?? null,
  );

/**
 * Record the verified open declaration as filed through the filing view's own
 * door, as a person does: a local PRESENTADO revision, nothing is sent. Answers
 * null once the journey shows the filing step done, else why it did not.
 */
async function recordFiled() {
  const record = label("workspace.modelo.filing.record_as_filed");
  const busyText = label("desktop.navigation.busy");
  await chooseTab(VIEWS, label("workspace.modelo.filing.title"));
  if ((await filingStepStatus()) === "done") return null;
  let last = null;
  const enabled = await waitFor(
    async () => {
      if (await exec(pageHeaderBusy, busyText)) return null;
      if (await readAgainIfHeld()) return null;
      last = await exec(pageRecordButton, record);
      return last && !last.disabled ? true : null;
    },
    {
      timeout: 60_000,
      what: "the record-as-filed button",
      soft: true,
      interval: 500,
    },
  );
  if (!enabled)
    return last
      ? `the record-as-filed button stayed disabled: ${last.around}`
      : "the record-as-filed button is not shown";
  await clickSelector('[data-ux-record="1"]');
  const asked = await waitFor(() => exec(pageMarkAccept), {
    timeout: 15_000,
    what: "the filing confirmation",
    soft: true,
    interval: 300,
  });
  if (!asked) return "the filing confirmation did not open";
  await clickSelector('[data-ux-accept="1"]');
  const filed = await waitFor(
    async () => {
      if (await readAgainIfHeld()) return null;
      return (await filingStepStatus()) === "done" ? true : null;
    },
    {
      timeout: 120_000,
      what: "the local filing",
      soft: true,
      interval: 600,
    },
  );
  if (filed) return null;
  const now = await exec(
    pageExportState,
    exportNames(),
    busyText,
    label("workspace.modelo.outcome.not_done"),
  );
  return `the filing step is ${(await filingStepStatus()) ?? "not shown"} after the confirmation; panel: ${now.panelText}`;
}

let earlierReturns = null;

/**
 * File the year's earlier returns of the Modelo 100 locally through the
 * window, once per run: each is calculated and verified by the header's own
 * steps, then recorded as filed. Answers { filed, problem }; problem is null
 * when every one is filed (or the world lists none).
 */
function fileEarlierReturns() {
  earlierReturns ??= (async () => {
    const filed = [];
    const target = rowOf("100");
    if (!target)
      return { filed, problem: "the world lists no prepared Modelo 100" };
    const earlier = world.rows.filter(
      (row) =>
        row.modelo === EARLIER_MODELO &&
        row.prepared &&
        String(row.year) === String(target.year),
    );
    for (const row of earlier) {
      const name = `Modelo ${row.modelo} ${row.year} ${row.period}`;
      try {
        await setSize(...DEFAULT_SIZE);
        await openDeclaration(row);
        const reach = await reachExport();
        if (!reach.reached)
          return {
            filed,
            problem: `${name} did not reach a verified return: ${reach.reason}`,
          };
        const why = await recordFiled();
        if (why) return { filed, problem: `${name} was not filed: ${why}` };
        filed.push(`${row.modelo}/${row.year}/${row.period}`);
      } catch (error) {
        return { filed, problem: `${name}: ${error.message}` };
      }
    }
    // Leave the workspace so the next check opens its own declaration.
    await clickText("section.declarations-workspace header", "button", [
      label("workspace.declarations.destination.overview"),
    ]).catch(() => false);
    await sleep(1000);
    return { filed, problem: null };
  })();
  return earlierReturns;
}

/** Fail as UNMEASURED, naming the cause, when the year's earlier returns could not be filed. */
async function requireEarlierReturns(t) {
  const { filed, problem } = await fileEarlierReturns();
  t.diagnostic(JSON.stringify({ probe: "earlier-returns", filed, problem }));
  if (problem) assert.fail(`UNMEASURED: ${problem}`);
}

ux("UX-24 a single click opens a Modelo view tab", async (t) => {
  await requireEarlierReturns(t);
  await open("100");
  const views = `${SECTION} ${tablist("desktop.modelo.views.label")}`;
  const startTab =
    (await exec(pageTabs, views)).tabs.find((tab) => tab.selected)?.text ??
    null;
  const failures = [];
  const busyText = label("desktop.navigation.busy");
  const probes = [];
  // The defect was seen as a click met a header still settling a write, so the
  // series starts at the press of an apply: the review's apply, then the tab
  // clicks without waiting for the settle that follows.
  await chooseTab(VIEWS, label("desktop.modelo.view.form"));
  const staging = await stageStatements(busyText);
  report(t, { probe: "view-tab-stage", ...staging });
  const applyOffered = await clickText(`${SECTION} header`, "button", [
    label("workspace.modelo.next_button.apply"),
  ]);
  // An earlier check in the same world may have applied every statement the
  // form offers; the header's own next write (recalculate, calculate or
  // verify) then settles the same way and the clicks land during it.
  let otherWrite = null;
  if (!applyOffered)
    for (const action of ["recalculate", "calculate", "verify"])
      if (
        await clickText(`${SECTION} header`, "button", [
          label(`workspace.modelo.next_button.${action}`),
        ])
      ) {
        otherWrite = action;
        break;
      }
  report(t, {
    probe: "view-tab-write",
    pressed: applyOffered ? "apply" : otherWrite,
  });
  if (!applyOffered && !otherWrite) {
    report(t, {
      probe: "view-tab-click",
      reached: false,
      reason: "no apply and no other header write was offered",
    });
    assert.fail(
      "UNMEASURED: no apply and no other header write was offered, so no click landed while a write settled " +
        `(the form offered ${staging.offered}; ${staging.note})`,
    );
  }
  const applyProblem = applyOffered ? await answerReview([]) : null;
  if (applyProblem) {
    report(t, {
      probe: "view-tab-click",
      reached: false,
      reason: applyProblem,
    });
    assert.fail(`UNMEASURED: the apply did not complete: ${applyProblem}`);
  }
  try {
    await atSizes(t, "modelo-view-tabs", async (size) => {
      try {
        const listed = await exec(pageTabs, views);
        if (listed.tabs.length === 0) throw new Error("no view tabs are drawn");
        const names = listed.tabs.map((tab) => tab.text);
        for (let index = 0; index < names.length; index += 1) {
          const name = names[index];
          // A click on the selected tab shows no change: move off it first.
          const now = await exec(pageTabs, views);
          if (now.tabs[index]?.selected) {
            const other = now.tabs.findIndex((_, i) => i !== index);
            if (other >= 0) await chooseTab(views, now.tabs[other].text);
            if ((await exec(pageTabSelectedAt, views, index)) === "true") {
              unmeasured(
                t,
                "modelo-view-tabs",
                size,
                `tab "${name}" stayed selected, so a click on it shows no change`,
              );
              continue;
            }
          }
          const target = await exec(pageTabCentre, views, index);
          if (!target || !target.inWindow) {
            failures.push(
              `"${name}" at ${size.join("x")}: its centre is outside the window`,
            );
            report(t, {
              probe: "view-tab-click",
              tab: name,
              size,
              reached: false,
              reason: "the tab's centre is outside the window",
              target,
            });
            continue;
          }
          const whileSettling = !!(await exec(pageHeaderBusy, busyText));
          probes.push(whileSettling);
          const startedAt = Date.now();
          await pointerClickAt(target.x, target.y);
          const selected = await waitFor(
            async () =>
              (await exec(pageTabSelectedAt, views, index)) === "true",
            {
              timeout: 1500,
              what: `tab "${name}" to be selected`,
              soft: true,
              interval: 100,
            },
          );
          report(t, {
            probe: "view-tab-click",
            tab: name,
            size,
            point: [target.x, target.y],
            rect: target.rect,
            hit: target.hit,
            hitIsTab: target.hitIsTab,
            hitInsideTablist: target.hitInsideTablist,
            whileSettling,
            selected: !!selected,
            waitedMs: Date.now() - startedAt,
          });
          if (!selected)
            failures.push(
              `"${name}" at ${size.join("x")}: one click at (${target.x}, ${target.y}) on ${target.hit} did not select it`,
            );
        }
      } finally {
        if (startTab) await chooseTab(views, startTab);
      }
    });
  } finally {
    if (startTab) await chooseTab(views, startTab);
  }
  if (!probes.some(Boolean))
    assert.fail(
      `UNMEASURED: the apply settled before any of ${probes.length} clicks, so no click landed while a write settled`,
    );
  assert.deepEqual(
    failures,
    [],
    `a single click does not open a view tab: ${failures.join("; ")}`,
  );
});

let exportRun = null;
// The read that followed UX-22's export, as UX-23 measured it.
let postExportRead = null;

// The window's post-export read: the product's filing-state read, which serves
// the filed state, the next step, the journey and the edit closure, so the
// window need not read the whole declaration again; a whole-form read is also
// a fresh read.
const POST_EXPORT_READS = new Set([
  "modelo.work.filing_state",
  "modelo.work.form",
]);

/** Whether the Modelo form is drawn with its boxes and the header is not busy. */
function pageFormDrawn() {
  const form = document.querySelector("[data-modelo-form]");
  return (
    !!form &&
    form.getClientRects().length > 0 &&
    form.querySelectorAll("[data-key]").length > 0
  );
}

/**
 * Fails the probe when the run's runtime log holds no settlement record at all:
 * the records are DEBUG, so their absence means the capture level did not reach
 * the profile workers, not that nothing settled.
 */
function requireSettlementRecords() {
  let text = "";
  try {
    text = readFileSync(join(runDir, "storage", "logs", "cadrumo.log"), "utf8");
  } catch {
    // An absent log holds no record either.
  }
  if (!text.includes(OPERATION_SETTLED))
    assert.fail(
      `the runtime log has no "${OPERATION_SETTLED}" record; DEBUG capture did not reach the profile workers`,
    );
}

/** The operations the run's runtime settled, from its log: when, which definition, how. */
function settledOperations() {
  let text = "";
  try {
    text = readFileSync(join(runDir, "storage", "logs", "cadrumo.log"), "utf8");
  } catch {
    return [];
  }
  const out = [];
  for (const line of text.split(/\r?\n/)) {
    const match =
      /^(\S+) .*operation settled .* definition=(\S+) condition=(\S+)/.exec(
        line,
      );
    if (match)
      out.push({
        at: Date.parse(match[1]),
        definition: match[2],
        condition: match[3],
      });
  }
  return out;
}

ux(
  "UX-22 the Modelo export shows the operation running from the press until it settles",
  async (t) => {
    exportRun = null;
    await requireEarlierReturns(t);
    await open("100");
    const inner = await setSize(...DEFAULT_SIZE);
    const reach = await reachExport();
    if (!reach.reached) {
      report(t, {
        probe: "export-busy",
        size: inner,
        reached: false,
        reason: reach.reason,
      });
      assert.fail(`UNMEASURED: ${reach.reason}`);
    }
    const failures = [];
    const unwritten = [];
    for (const kind of FILING_FILE_KINDS) {
      let run;
      const pressedAt = Date.now();
      try {
        run = await pressExport(kind);
      } catch (error) {
        report(t, {
          probe: "export-busy",
          size: inner,
          kind,
          reached: false,
          reason: `press failed: ${error.message}`,
        });
        unwritten.push(`${kind}: press failed: ${error.message}`);
        continue;
      }
      report(t, { probe: "export-busy", size: inner, reached: true, ...run });
      if (run.outcome === "wrong_kind") {
        unwritten.push(`${kind}: the export offered another file kind`);
        continue;
      }
      if (run.outcome === "timeout") {
        report(t, {
          probe: "export-busy",
          size: inner,
          kind,
          reached: false,
          reason: `no file within ${EXPORT_WAIT_MS} ms`,
        });
        unwritten.push(`${kind}: no file within ${EXPORT_WAIT_MS} ms`);
        break;
      }
      exportRun = { kind, tookMs: run.tookMs, at: Date.now(), pressedAt };
      if (!run.secondPress.attempted || run.secondPress.buttonFound === false)
        unmeasured(
          t,
          "export-busy",
          inner,
          run.secondPress.attempted
            ? "the export button was gone at the second press"
            : "the export settled before a second press could be tried",
        );
      if (run.tookMs > 1000 && !run.busySeen)
        failures.push(
          `the export took ${run.tookMs} ms and the window drew no busy state in that time`,
        );
      if (run.secondPress.couldStart)
        failures.push(
          `a second press at ${run.secondPress.atMs} ms found the export button enabled while the first export was running` +
            `${run.secondPress.secondFileWritten ? " and a second file was written" : ""}`,
        );
      break;
    }
    if (!exportRun)
      assert.fail(
        `UNMEASURED: no export kind produced a file (${unwritten.join("; ") || "none was pressed"})`,
      );
    assert.deepEqual(
      failures,
      [],
      `the export gives no sign it is running, or can be started twice: ${failures.join("; ")}`,
    );
  },
);

ux(
  "UX-23 record-as-filed is available right after an export, drawn from the filing-state read without reading the declaration again",
  async (t) => {
    const inner = await setSize(...DEFAULT_SIZE);
    if (!exportRun) {
      report(t, {
        probe: "record-after-export",
        size: inner,
        reached: false,
        reason: "UX-22 wrote no export in this run",
      });
      assert.fail("UNMEASURED: UX-22 wrote no export in this run");
    }
    const record = label("workspace.modelo.filing.record_as_filed");
    const hint = label("workspace.modelo.filing.also_other_way");
    // Read the button and its hint; no press is made, as a record changes the world.
    const read = () =>
      exec(
        (record, hint) => {
          const norm = (text) => (text ?? "").replace(/\s+/g, " ").trim();
          const shown = (e) => e.getClientRects().length > 0;
          const panel = [
            ...document.querySelectorAll(
              'section.declarations-workspace [role="tabpanel"]',
            ),
          ].find(shown);
          const button = [...(panel?.querySelectorAll("button") ?? [])].find(
            (b) => shown(b) && norm(b.textContent) === record,
          );
          const holds = [...document.querySelectorAll(".modelo-write-hold")]
            .filter(shown)
            .map((e) => norm(e.innerText).slice(0, 300));
          const around = button ? norm(button.parentElement?.innerText) : null;
          const step = document.querySelector(
            '[data-journey] [aria-current="step"]',
          );
          return {
            currentStep: step ? step.getAttribute("data-step") : null,
            buttonShown: !!button,
            disabled: button ? button.disabled : null,
            hintText: around,
            hintSaysAvailable: !!around && around.includes(hint),
            holdShown: holds.length > 0,
            holdText: holds.join(" | "),
          };
        },
        record,
        hint,
      );
    // After its own export the window reads the filing state and keeps the
    // step closed until that read lands, so it acts on the fresh state. The
    // step passes when the header's current step is the filing step and the
    // record door opens by itself within 1 s of that read, with no read-again
    // press, saying it is busy for the whole closed interval.
    const busy = label("desktop.navigation.busy");
    const afterMs = Date.now() - exportRun.at;
    const samples = [];
    const end = Date.now() + 60_000;
    for (;;) {
      const now = { atMs: Date.now() - exportRun.at, ...(await read()) };
      now.saysBusy = !!now.hintText && now.hintText.includes(busy);
      samples.push(now);
      if ((now.buttonShown && !now.disabled) || Date.now() >= end) break;
      await sleep(200);
    }
    const first = samples[0];
    const last = samples.at(-1);
    // The read the step waits for: the first filing-state or work-form read
    // the runtime settled after the export's own settlement.
    requireSettlementRecords();
    const operations = settledOperations();
    // The file can appear before the runtime logs the export's settlement, so
    // the settlement is the first one after the press, not before the file.
    const exported = operations.find(
      (op) => op.definition === "modelo.export" && op.at >= exportRun.pressedAt,
    );
    const reread = exported
      ? operations.find(
          (op) => POST_EXPORT_READS.has(op.definition) && op.at > exported.at,
        )
      : undefined;
    const openedAt = exportRun.at + last.atMs;
    postExportRead = reread
      ? {
          ms: reread.at - exported.at,
          condition: reread.condition,
          definition: reread.definition,
        }
      : null;
    const closed = samples.filter((s) => s.buttonShown && s.disabled);
    const silent = closed.filter((s) => !s.saysBusy);
    const opened = last.buttonShown && !last.disabled;
    report(t, {
      probe: "record-after-export",
      size: inner,
      reached: true,
      exportKind: exportRun.kind,
      firstReadAfterExportMs: afterMs,
      openedAfterExportMs: opened ? last.atMs : null,
      readDefinition: reread ? reread.definition : null,
      rereadMs: reread ? reread.at - exported.at : null,
      openedAfterRereadMs: reread && opened ? openedAt - reread.at : null,
      closedSamples: closed.length,
      closedWithoutBusyWords: silent.length,
      first,
      last,
      samples: samples.length,
      pressed: "not pressed: a record changes the world",
    });
    const failures = [];
    if (!last.buttonShown)
      failures.push("the record-as-filed button is not shown");
    if (!opened && last.buttonShown)
      failures.push(
        `the button did not open by itself within ${last.atMs} ms of the export`,
      );
    if (!reread)
      failures.push(
        exported
          ? "no filing-state or work-form read settled after the export in the runtime log"
          : "the export's settlement is not in the runtime log",
      );
    else if (opened && openedAt < reread.at)
      failures.push(
        `the button opened ${reread.at - openedAt} ms before the post-export ${reread.definition} read landed, on the pre-export read`,
      );
    else if (opened && openedAt - reread.at > 1000)
      failures.push(
        `the button opened ${openedAt - reread.at} ms after the post-export ${reread.definition} read landed (more than 1 s)`,
      );
    if (opened && last.currentStep !== "file")
      failures.push(
        `the header's current step is ${last.currentStep ?? "not shown"} when the record door opens, not the filing step`,
      );
    if (silent.length > 0)
      failures.push(
        `the closed button said nothing about work in progress in ${silent.length} of ${closed.length} samples (first at ${silent[0].atMs} ms: "${silent[0].hintText}")`,
      );
    if (closed.some((s) => s.hintSaysAvailable))
      failures.push(
        `the hint says recording is available ("${hint}") while the button is disabled`,
      );
    if (samples.some((s) => s.holdShown))
      failures.push(
        `a write hold is shown: "${samples.find((s) => s.holdShown).holdText}"`,
      );
    assert.deepEqual(
      failures,
      [],
      `record-as-filed is not available 5 s after the export without reading the declaration again: ${failures.join("; ")}`,
    );
  },
);

ux(
  "UX-25 the Modelo form is read again quickly after an export and after a page return",
  async (t) => {
    // The runtime log has one settle line per operation and no start line, so a
    // read's time runs from the event that asks for it: the export's own
    // settlement (UX-23) and the press that returns to the page (here).
    await open("100");
    await chooseTab(VIEWS, label("desktop.modelo.view.form"));
    const away = await openRailPage("ledger", "section.ledger-page");
    if (!away.reached)
      assert.fail(`UNMEASURED: the page was not left: ${away.reason}`);
    await sleep(700);
    // Every host call the window makes on the way back, timed in the page: what
    // it asked for, when, and when the answer came; the runtime log gives when
    // Python settled each operation, and the form's drawing closes the span.
    const timed = await exec(pageTimeInvokes);
    const pressed = Date.now();
    const back = await openRailPage("declarations", SECTION);
    if (!back.reached) await openDeclaration(rowOf("100"));
    const drawn = await waitFor(
      async () => (await exec(pageFormDrawn)) || null,
      {
        timeout: 60_000,
        what: "the Modelo form to be drawn after the page return",
        soft: true,
        interval: 100,
      },
    );
    const drawnAt = drawn ? Date.now() : null;
    const read = await waitFor(
      async () =>
        settledOperations().find(
          (op) => op.definition === "modelo.work.form" && op.at > pressed,
        ) ?? null,
      {
        timeout: 60_000,
        what: "the work-form read after the page return",
        soft: true,
        interval: 250,
      },
    );
    if (!read) requireSettlementRecords();
    const pageReturn = read
      ? { ms: read.at - pressed, condition: read.condition }
      : null;
    await sleep(3000);
    const calls = timed
      ? ((await exec(() => window.__uxCalls ?? [])) ?? [])
          .filter((call) => call.start >= pressed)
          .map((call) => ({
            cmd: call.cmd,
            definition: call.definition,
            startMs: Math.round(call.start - pressed),
            endMs:
              call.end === undefined ? null : Math.round(call.end - pressed),
            ok: call.ok ?? null,
          }))
      : null;
    const settled = settledOperations()
      .filter((op) => op.at > pressed)
      .map((op) => ({
        definition: op.definition,
        condition: op.condition,
        atMs: op.at - pressed,
      }));
    report(t, {
      probe: "page-return-calls",
      timed,
      drawnMs: drawnAt === null ? null : drawnAt - pressed,
      calls,
      settled,
    });
    report(t, {
      probe: "form-read-timing",
      postExport: postExportRead,
      pageReturn,
      bounds: { postExportMs: 1000, pageReturnMs: 3000 },
    });
    const failures = [];
    if (!postExportRead)
      unmeasured(t, "post-export-read", null, "UX-23 saw no post-export read");
    else if (postExportRead.condition !== "succeeded")
      failures.push(
        `the post-export ${postExportRead.definition} read ${postExportRead.condition}`,
      );
    else if (postExportRead.ms >= 1000)
      failures.push(
        `the post-export ${postExportRead.definition} read took ${postExportRead.ms} ms (bound 1000)`,
      );
    if (!pageReturn)
      unmeasured(
        t,
        "page-return-read",
        null,
        "no work-form read settled within 60 s of the page return",
      );
    else if (pageReturn.condition !== "succeeded")
      failures.push(`the page-return read ${pageReturn.condition}`);
    else if (pageReturn.ms >= 3000)
      failures.push(
        `the page-return read took ${pageReturn.ms} ms (bound 3000)`,
      );
    assert.deepEqual(failures, [], failures.join("; "));
  },
);
