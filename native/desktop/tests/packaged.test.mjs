// The packaged end-to-end test of the desktop window. It launches the test
// host (built with webview2-remote-debugging) against an assembled package,
// drives the window over the WebView2 DevTools protocol and real desktop input,
// and writes one PASS, FAIL, SKIP or INFO line per check to a results
// directory. It needs an interactive desktop session; see run-packaged.ps1.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  openSync,
  readFileSync,
  readdirSync,
  statSync,
  statfsSync,
  writeFileSync,
} from "node:fs";
import { basename, dirname, isAbsolute, relative, resolve } from "node:path";
import { test } from "node:test";
import "./packaged/setup.test.mjs";
import "./packaged/product-log.test.mjs";
import "./packaged/agent-log-evidence.test.mjs";
import "./packaged/failure-capture.test.mjs";
import "./packaged/override-refusal.test.mjs";
import { fileURLToPath } from "node:url";

import { buildPath } from "../scripts/build-paths.mjs";
import { docsOrigin as docsOriginOf } from "../scripts/configuration.mjs";
import { captureProvisioningFailure } from "./packaged/failure-capture.mjs";
import { docsProbe, pagefindSearch, pasteInto } from "./packaged/browser.mjs";
import {
  hostRefusals,
  refusalProbe,
  tokenCheck,
  runSedeMissingAcceptance,
} from "./packaged/probes.mjs";
import { installedHost, packagedHostPaths } from "./packaged/host.mjs";
import { overrideRefusalProblems } from "./packaged/override-refusal.mjs";
import { SignInFixture } from "./packaged/sign-in.mjs";
import {
  loadAllowlist,
  phaseWindowsOf,
  productLogVerdict,
  recordedChecks,
} from "./packaged/product-log.mjs";
import { docsUiChecks } from "./packaged/docs-ui.mjs";
import { settingsWindowChecks } from "./packaged/settings-window.mjs";
import {
  captureAgentLogs,
  captureGatedLogs,
  resolvesInside,
} from "./packaged/agent-log-evidence.mjs";
import {
  observeProvisioning,
  startupObservation,
  startupPanelVerdict,
  firstNullSnapshotVerdict,
  panelObservation,
  panelRowsVerdict,
  prepareSmallestModel,
  installSmallestModel,
  removeSmallestModel,
  assertLocalAiShared,
  runSettingsAcceptance,
  runRemovalAcceptance,
  addCustomLocalModel,
  removeCustomLocalModel,
  assertPlanSizes,
  assertPreByteProgress,
  localAiPartsVerdict,
  planPartsObservation,
} from "./packaged/provisioning.mjs";
import {
  DesktopInput,
  descendants,
  freePort,
  survivors,
} from "./packaged/os.mjs";
import { Results } from "./packaged/results.mjs";
import { preserveTextClipboard } from "./packaged/clipboard.mjs";
import { contextMenuVerdict } from "./packaged/context-menu-verdict.mjs";
import {
  CountingProxy,
  SCRATCH_BUDGET_BYTES,
  SETUP_VARIABLE,
  SetupDriver,
  TRACKED_PROCESSES,
  fingerprint,
  fingerprintChanges,
  freeSpaceVerdict,
  guardedChange,
  isolatedEnvironment,
  probe,
  realStorageVerdict,
  removeScratch,
  runSetupAcceptance,
  runSetupFailureAcceptance,
  runConcurrentSetup,
  scratchLayout,
  setupHostVerdict,
  treeBytes,
} from "./packaged/setup.mjs";
import {
  connect,
  devtoolsEndpoint,
  sleep,
  waitFor,
} from "./packaged/session.mjs";
import {
  FAIL,
  PASS,
  channelFetchVerdict,
  closeVerdict,
  creditVerdict,
  cspVerdict,
  everyByteVerdict,
  framesVerdict,
  noEffectVerdict,
  pagefindVerdict,
  terminalVerdict,
} from "./packaged/verdicts.mjs";

const SKIP = "SKIP";
const INFO = "INFO";
const REMOTE = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS";
const WORKSPACE_DEVTOOLS_PORT = "CADRUMO_DEV_DESKTOP_DEVTOOLS_PORT";
const PROCESS_NAMES = [
  "cadrumo.exe",
  "python.exe",
  "pwsh.exe",
  "powershell.exe",
  "conhost.exe",
  "OpenConsole.exe",
  "msedgewebview2.exe",
  "cadrumo-runtime.exe",
];

function settings() {
  const packageRoot = process.env.CADRUMO_DESKTOP_PACKAGE_ROOT;
  assert(
    packageRoot && isAbsolute(packageRoot),
    "Set CADRUMO_DESKTOP_PACKAGE_ROOT to an assembled package that carries docs/user/manifest.json.",
  );
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  // The setup run's whole footprint is one throwaway root in the build's
  // testing directory, removed when the run ends.
  const setup = process.env[SETUP_VARIABLE] === "1";
  const configuration = process.env.CADRUMO_BUILD_CONFIG;
  assert(
    ["Debug", "Release", "RelWithDebInfo", "MinSizeRel"].includes(
      configuration,
    ),
    "Select a supported CMake configuration for the packaged run.",
  );
  const setupParent = setup
    ? resolve(buildPath("testing"), configuration, "packaged-setup")
    : null;
  const run = setup
    ? resolve(setupParent, `run-${stamp}`)
    : resolve(buildPath("desktop_testing"), "packaged", "runs", stamp);
  const layout = setup ? scratchLayout(run) : null;
  const resultsParent = resolve(buildPath("desktop_results"), "packaged");
  const results =
    process.env.CADRUMO_PACKAGED_RESULTS || resolve(resultsParent, stamp);
  const resultsMember = relative(resultsParent, resolve(results));
  assert(
    resultsMember &&
      !resultsMember.startsWith("..") &&
      !isAbsolute(resultsMember),
    "Packaged results must be inside the CMake packaged results directory.",
  );
  return {
    stamp,
    packageRoot,
    storageVariable:
      process.env.CADRUMO_STORAGE_ROOT_VARIABLE || "CADRUMO_STORAGE_ROOT",
    run,
    storage: layout ? layout.storage : resolve(run, "storage"),
    setupParent,
    layout,
    results,
    allowBrowser: process.env.CADRUMO_PACKAGED_ALLOW_BROWSER === "1",
  };
}

/**
 * The host's environment: the caller's, without CADRUMO_ or WEBVIEW2_
 * variables. The setup run also moves application data and temporary files
 * into its throwaway root and drops Playwright, Ollama and proxy settings.
 */
function hostEnvironment(config, extra = {}) {
  const removed = Object.keys(process.env).filter((key) =>
    /^(CADRUMO_|WEBVIEW2_)/i.test(key),
  );
  const env = config.layout
    ? isolatedEnvironment(process.env, config.layout, config.storageVariable)
    : Object.fromEntries(
        Object.entries(process.env).filter(
          ([key]) => !/^(CADRUMO_|WEBVIEW2_)/i.test(key),
        ),
      );
  env[config.storageVariable] = config.storage;
  env.CADRUMO_DESKTOP_PACKAGE_ROOT = config.packageRoot;
  return { env: { ...env, ...extra }, removed };
}

/**
 * Composes a page structure with one language's strings, as the documentation
 * handler does: U+E000, the slot number in lowercase base 36, then U+E001.
 */
function composePage(structure, strings) {
  return structure.replace(/\u{e000}([0-9a-z]+)\u{e001}/gu, (_, digits) => {
    const text = strings[parseInt(digits, 36)];
    assert(text !== undefined, `the structure names an absent slot ${digits}`);
    return text;
  });
}

/**
 * One address out of the stored documentation, read the way the manifest says
 * it is served: the language's own file, then its page composed from the
 * shared structure, then the one copy every language shares. The package
 * holds no per-language page file to read, so this is the independent
 * expectation the frame's title is compared with.
 */
function storedPage(docsRoot, manifest, language, address) {
  const sitePath =
    language === manifest.apex_language
      ? address
      : address.slice(language.length + 1);
  const own = `${manifest.stored.languages}/${language}/${sitePath}`;
  if (manifest.files[own]) return readFileSync(resolve(docsRoot, own), "utf8");
  const structure = readFileSync(
    resolve(docsRoot, `${manifest.stored.structure}/${sitePath}`),
    "utf8",
  );
  if (!manifest.pages.includes(sitePath)) return structure;
  return composePage(
    structure,
    JSON.parse(
      readFileSync(resolve(docsRoot, manifest.stored.text[language]), "utf8"),
    ),
  );
}

function htmlTitle(html) {
  const match = /<title>([\s\S]*?)<\/title>/i.exec(html);
  if (!match) return null;
  return match[1]
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&#x27;/g, "'")
    .replace(/&#8212;/g, "—")
    .replace(/&#8211;/g, "–")
    .replace(/&nbsp;/g, " ")
    .replace(/&amp;/g, "&")
    .trim();
}

/**
 * The locations the host projects, from the package contract's declared
 * components under the pinned storage root; the environment carries no
 * relocated member here.
 */
function projection(config, env) {
  const contract = JSON.parse(
    readFileSync(process.env.CADRUMO_NATIVE_CONTRACT, "utf8"),
  );
  const defaults = contract.desktop_defaults;
  const storage = env[config.storageVariable];
  assert(isAbsolute(storage), "the host environment pins the storage root");
  const logs = resolve(storage, defaults.logs);
  return {
    storage,
    webview: resolve(storage, defaults.webview),
    logs,
    logFile: resolve(logs, defaults.log_file.split("/").pop()),
    outputLanguage:
      env[defaults.output_language_variable] || defaults.output_language,
    consoleWorkspace: resolve(storage, defaults.console_workspace),
  };
}

const PRODUCT_LOG_ALLOWLIST = fileURLToPath(
  new URL("./packaged/product-log-allowlist.json", import.meta.url),
);

function desktopDefaults() {
  return JSON.parse(readFileSync(process.env.CADRUMO_NATIVE_CONTRACT, "utf8"))
    .desktop_defaults;
}

/**
 * The product-log gate over the storage root the run used: the check verdict,
 * with the full grouped findings kept as evidence beside it. The window run
 * passes its in-memory harness IPC trace and its host pid so the authored
 * terminal probe's refusal can be causally attributed; the setup run has no
 * such probe and passes neither.
 */
function productLogGate({
  results,
  storage,
  run,
  signIn,
  ipcTrace = null,
  windowHostPid = null,
}) {
  const verdict = productLogVerdict({
    storage,
    defaults: desktopDefaults(),
    checks: recordedChecks(results.checks, {
      "canonical-sign-in": phaseWindowsOf(signIn?.timingStats()),
    }),
    allowlist: loadAllowlist(PRODUCT_LOG_ALLOWLIST),
    run,
    ipcTrace,
    windowHostPid,
  });
  results.evidence("product-log-findings.json", verdict);
  return { verdict: verdict.verdict, detail: verdict.detail };
}

function sha256(text) {
  return createHash("sha256").update(text).digest("hex");
}

function launch(executable, args, { env, cwd, out, err }) {
  const child = spawn(executable, args, {
    cwd,
    env,
    stdio: ["ignore", openSync(out, "w"), openSync(err, "w")],
    windowsHide: true,
  });
  const exit = new Promise((done) =>
    child.on("exit", (code) => done({ code, at: Date.now() })),
  );
  return { child, exit };
}

async function exited(exit, ms) {
  return Promise.race([exit, sleep(ms).then(() => null)]);
}

/** Records one check or experiment as a result line and as a subtest. */
function recorder(t, results, onFailure) {
  return async (kind, id, title, run) => {
    const checkStartedAt = new Date().toISOString();
    const checkStarted = performance.now();
    let outcome;
    try {
      outcome = await run();
    } catch (error) {
      outcome = { verdict: FAIL, detail: `error: ${error?.message ?? error}` };
    }
    if (outcome.verdict === FAIL && onFailure) {
      try {
        await onFailure(id);
      } catch (error) {
        outcome.detail += `; capture: ${error.message}`;
      }
    }
    const entry = results.record({
      kind,
      id,
      title,
      ...outcome,
      startedAt: checkStartedAt,
      elapsedMs: performance.now() - checkStarted,
    });
    await t.test(
      `${entry.verdict} ${id}`,
      { skip: entry.verdict === SKIP && entry.detail },
      () => {
        if (entry.verdict === FAIL) assert.fail(`${title}: ${entry.detail}`);
      },
    );
    return entry;
  };
}

const SETUP_RUN = process.env[SETUP_VARIABLE] === "1";

const WINDOW_RUN = {
  timeout: 45 * 60 * 1000,
  skip: SETUP_RUN && `${SETUP_VARIABLE}=1 runs the setup acceptance instead`,
};

test("packaged desktop window", WINDOW_RUN, async (t) => {
  const config = settings();
  const settingsOnly = process.env.CADRUMO_PACKAGED_SETTINGS_ONLY === "1";
  mkdirSync(config.storage, { recursive: true });
  const results = new Results(config.results);
  const startedAt = new Date().toISOString();
  const summary = {};
  const input = new DesktopInput();
  let session = null;
  let host = null;
  let hostPid = null;
  let ipcTrace = null;
  const refusedPids = [];
  let projected = null;
  let webviewPids = [];
  let signIn = null;
  let restoreClipboard = null;

  const record = recorder(t, results, (id) =>
    captureProvisioningFailure(session, results, id),
  );
  const check = (id, title, run) => record("check", id, title, run);
  const experiment = (id, title, run) => record("experiment", id, title, run);
  const evidence = (name, value) => results.evidence(name, value);

  try {
    // Preflight ----------------------------------------------------------
    // The desktop supervises its runtime only as the installed image of the
    // package it is pointed at, so the window, its runtime and its CLI start
    // from the stager's mirror of the staged package, never the stage itself.
    const testHost = installedHost();
    config.packageRoot = testHost.package;
    // The window hosts the shared supervision core and starts the runtime that
    // serves the run's root; a fixture-owned runtime would leave it owner-busy.
    config.hostSupervisesRuntime = true;
    const desktop = await input.session();
    summary.host = testHost.executable;
    summary.hostSha256 = testHost.sha256;
    summary.package = config.packageRoot;
    summary.storage = config.storage;
    summary.sessionId = desktop.sessionId;
    const preflight = await check(
      "preflight",
      "interactive desktop, test host and documentation",
      async () => {
        const problems = [];
        if (!desktop.inputDesktop || desktop.sessionId === 0)
          problems.push(
            `session ${desktop.sessionId} has no interactive input desktop`,
          );
        if (!existsSync(resolve(config.packageRoot, "docs/user/manifest.json")))
          problems.push("the package has no docs/user/manifest.json");
        return problems.length
          ? { verdict: FAIL, detail: problems.join("; ") }
          : {
              verdict: PASS,
              detail: `session ${desktop.sessionId}, host ${testHost.sha256.slice(0, 12)} with ${testHost.features.join(", ")}`,
            };
      },
    );
    if (preflight.verdict !== PASS) return;

    const tauri = JSON.parse(
      readFileSync(packagedHostPaths().configuration, "utf8"),
    );
    const window = tauri.app.windows[0];
    const scheme = window.useHttpsScheme ? "https" : "http";
    const shellOrigins = [`${scheme}://tauri.localhost`];
    const docsOrigin = docsOriginOf(window);
    const ipcPrefix = `${scheme}://ipc.localhost/`;
    const manifest = JSON.parse(
      readFileSync(
        resolve(config.packageRoot, "docs/user/manifest.json"),
        "utf8",
      ),
    );
    projected = projection(config, hostEnvironment(config).env);
    summary.webview = projected.webview;
    evidence("projection.json", projected);

    signIn = new SignInFixture({
      config,
      env: hostEnvironment(config).env,
      contract: JSON.parse(
        readFileSync(process.env.CADRUMO_NATIVE_CONTRACT, "utf8"),
      ),
      results,
    });
    const fixture = await check(
      "sign-in-fixture",
      "canonical profile creation; the window supervises the packaged runtime",
      () => signIn.start(),
    );
    if (fixture.verdict !== PASS) return;

    // The test build admits only a single remote debugging port --------------
    await check(
      "override-refused",
      "the test host refuses every other WebView2 override",
      async () => {
        const port = await freePort();
        const cases = [
          {
            [REMOTE]: `--remote-debugging-port=${port} --remote-allow-origins=*`,
          },
          {
            [REMOTE]: `--remote-debugging-port=${port}`,
            WEBVIEW2_USER_DATA_FOLDER: resolve(config.run, "elsewhere"),
          },
        ];
        const outcomes = [];
        const logs = desktopDefaults().logs;
        for (const [index, extra] of cases.entries()) {
          // A refusal is expected to write an ERROR record, so it gets its own
          // storage root rather than the window run's gated one.
          const root = resolve(config.run, `override-refused-${index}`);
          mkdirSync(root, { recursive: true });
          if (!resolvesInside(config.run, root) || readdirSync(root).length)
            return {
              verdict: FAIL,
              detail: `override-refused-${index} is not an empty root inside the run directory`,
            };
          const { env } = hostEnvironment(config, {
            ...extra,
            [config.storageVariable]: root,
          });
          const out = resolve(config.run, `refused-${index}.out`);
          const err = resolve(config.run, `refused-${index}.err`);
          const started = launch(testHost.executable, ["--gui"], {
            env,
            cwd: config.run,
            out,
            err,
          });
          const done = await exited(started.exit, 60000);
          if (!done) started.child.kill();
          const stderr = readFileSync(err, "utf8");
          let code = null;
          try {
            code = JSON.parse(stderr.trim().split("\n").pop()).code;
          } catch {
            code = stderr.slice(0, 120);
          }
          const nativeLog = resolve(root, logs, "cadrumo-native.jsonl");
          let record;
          if (resolvesInside(root, nativeLog)) {
            record = readFileSync(nativeLog, "utf8");
            results.logEvidence(
              `override-refused-${index}-cadrumo-native.jsonl`,
              nativeLog,
            );
          }
          const judged = overrideRefusalProblems(record, {
            excludedPids: [
              process.pid,
              ...outcomes.map((outcome) => outcome.hostPid),
            ],
          });
          refusedPids.push(judged.pid);
          outcomes.push({
            variables: Object.keys(extra),
            exit: done?.code ?? "running",
            code,
            hostPid: judged.pid,
            recordProblems: judged.problems,
          });
        }
        evidence("override-refused.json", outcomes);
        const bad = outcomes.filter(
          (o) =>
            o.exit !== 1 ||
            o.code !== "environment_failed" ||
            o.recordProblems.length,
        );
        return bad.length
          ? {
              verdict: FAIL,
              detail: `not refused: ${JSON.stringify(bad)}`,
              data: outcomes,
            }
          : {
              verdict: PASS,
              detail: "both refused with environment_failed, exit 1",
              data: outcomes,
            };
      },
    );

    // Launch ----------------------------------------------------------------
    // Exercise the first window's saved-placement path as well as the task
    // window's path on reopen. A fresh store alone cannot catch reentrancy
    // during the native resize and move that restore an existing window.
    const savedMain = settingsOnly
      ? { x: 120, y: 120, width: 1100, height: 720, maximized: false }
      : null;
    const windowState = resolve(projected.webview, "window-state.json");
    if (savedMain) {
      mkdirSync(projected.webview, { recursive: true });
      writeFileSync(windowState, JSON.stringify({ main: savedMain }), {
        flag: "wx",
      });
    }
    const port = await freePort();
    const { env: hostEnv, removed } = hostEnvironment(config, {
      [WORKSPACE_DEVTOOLS_PORT]: String(port),
    });
    summary.removedVariables = removed.join(", ") || "none";
    const hostLaunchStarted = performance.now();
    host = launch(testHost.executable, ["--gui"], {
      env: hostEnv,
      cwd: config.run,
      out: resolve(config.results, "host-stdout.txt"),
      err: resolve(config.results, "host-stderr.txt"),
    });
    hostPid = host.child.pid;
    await check(
      "override-refused-isolated",
      "the refused hosts were other processes than the window host",
      async () =>
        refusedPids.includes(hostPid)
          ? {
              verdict: FAIL,
              detail: `the window host pid ${hostPid} is a refused host's`,
            }
          : { verdict: PASS, detail: "distinct host pids" },
    );
    const launched = await check(
      "launch",
      "the window opens with the DevTools endpoint",
      async () => {
        const early = host.exit.then((done) => {
          throw new Error(`the host exited with ${done.code}`);
        });
        early.catch(() => undefined);
        const endpoint = await Promise.race([
          devtoolsEndpoint(port, 90000),
          early,
        ]);
        summary.hostToDevtoolsMs = performance.now() - hostLaunchStarted;
        session = await connect({
          endpoint,
          shellOrigins,
          docsOrigin,
          ipcPrefix,
          blockExternal: !config.allowBrowser,
        });
        summary.hostToHarnessConnectedMs =
          performance.now() - hostLaunchStarted;
        const cdp = await session.browser.newBrowserCDPSession();
        const version = await cdp.send("Browser.getVersion");
        summary.webview2 = `${version.product} (${version.userAgent.match(/Edg\/[\d.]+/)?.[0] ?? "?"})`;
        return { verdict: PASS, detail: `${endpoint}, ${version.product}` };
      },
    );
    if (launched.verdict !== PASS) return;
    const { page } = session;
    if (savedMain) {
      const restored = await check(
        "workspace-placement-restored",
        "the main window stays responsive while restoring its saved placement",
        async () => {
          const native = await waitFor(
            async () => {
              const primary = (await input.windows([hostPid])).find(
                (window) => !window.owner && window.title,
              );
              if (!primary) return null;
              const [observed] = await input.request("window-metadata", {
                pids: [hostPid],
                hwnds: [primary.hwnd],
              });
              const [, , width, height] = observed?.clientBounds ?? [];
              return width === savedMain.width && height === savedMain.height
                ? observed
                : null;
            },
            { what: "saved main-window client size" },
          );
          return {
            verdict: PASS,
            detail:
              "the visible Win32 client restored its saved size after the shell loaded",
            data: native,
          };
        },
      );
      if (restored.verdict !== PASS) return;
    }
    const environment = await session.call("desktop_environment");
    evidence("desktop-environment.json", environment);
    // The documentation frame is its own set of checks below; a window whose
    // docs never settle still signs in, so that is not waited out here.
    const docsReady = await session
      .waitDocs(60000)
      .then(() => true)
      .catch(() => false);
    summary.hostToDocsReadyMs = docsReady
      ? performance.now() - hostLaunchStarted
      : null;
    await results.screenshot(page, "01-loaded");

    const webviewProcesses = async () =>
      (await input.processes(["msedgewebview2.exe"])).filter((p) =>
        p.commandLine.toLowerCase().includes(projected.webview.toLowerCase()),
      );
    webviewPids = (await webviewProcesses()).map((p) => p.pid);
    const profileOwnership = await check(
      "webview-profile-owned",
      "the workspace browser uses this run's projected WebView data directory",
      async () => {
        assert(
          webviewPids.length > 0,
          "no browser process uses the projected WebView profile; refusing to drive a browser outside this run's profile",
        );
        return {
          verdict: PASS,
          detail: `${webviewPids.length} browser processes use this run's projected profile`,
          data: { pids: webviewPids },
        };
      },
    );
    if (profileOwnership.verdict !== PASS) return;
    await experiment(
      "webview2-interfaces",
      "WebView2 runtime exposes ICoreWebView2_22 and ICoreWebView2Settings3",
      async () => ({
        verdict: INFO,
        detail: `the host started, so its probe found both interfaces and read its settings back; runtime ${summary.webview2}; ${webviewPids.length} webview processes under the projected profile`,
      }),
    );

    // Origins and title -----------------------------------------------------
    const entries = environment.ok ? environment.value.docs.languages : [];
    await check(
      "docs-origin",
      "the shell loads and the documentation frame is on the docs origin",
      async () => {
        const frame = session.docsFrame();
        const entry = entries.find(
          (language) => language.entry === frame?.url(),
        );
        const relative = entry && manifest.entries[entry.code];
        const expectedTitle = relative
          ? htmlTitle(
              storedPage(
                resolve(config.packageRoot, "docs/user"),
                manifest,
                entry.code,
                relative,
              ),
            )
          : "<the frame is not on a published language entry>";
        return framesVerdict({
          shellUrl: page.url(),
          shellOrigins,
          docsUrl: frame?.url(),
          docsOrigin: environment.ok
            ? environment.value.docs.origin
            : docsOrigin,
          docsTitle: await frame?.title(),
          expectedTitle,
        });
      },
    );

    const authenticated = await check(
      "canonical-sign-in",
      "real password form signs in through the packaged CLI",
      () => signIn.signIn(session, input, hostPid),
    );
    if (authenticated.verdict === PASS) {
      const chrome = JSON.parse(
        readFileSync(
          resolve(
            buildPath("desktop_frontend_generated"),
            "chrome-strings.json",
          ),
          "utf8",
        ),
      );
      const language = await session.shell(() => document.documentElement.lang);
      await settingsWindowChecks({
        session,
        input,
        hostPid,
        check,
        words: chrome[language] ?? chrome.en ?? chrome,
        evidence,
        windowState,
      });
    }
    // A bounded acceptance run uses the same admitted host, real disposable
    // sign-in fixture, recorder and cleanup without unrelated terminal/setup acts.
    if (settingsOnly) return;
    await check(
      "provisioning-6-settings",
      "Settings has one provisioning entry opening the panel",
      () => runSettingsAcceptance(session),
    );
    await check(
      "profile-list",
      "the host lists this storage's profiles by label through the packaged CLI",
      async () => {
        const listed = await session.call("profile_list");
        assert.equal(
          listed.ok,
          true,
          `profile list failed: ${listed.error?.code ?? "unknown"}`,
        );
        // Labels and the selection only: no identity crosses to the window.
        assert.deepEqual(listed.value, {
          profiles: [{ name: "Desktop Acceptance", active: true }],
          complete: true,
        });
        return {
          verdict: PASS,
          detail: "one profile, by its label, selected and coherently read",
        };
      },
    );

    // Terminals -------------------------------------------------------------
    await check(
      "python-prompt",
      "the Python tab shows the REPL prompt",
      async () => {
        await session.showTab("python");
        await waitFor(
          async () => {
            const presentation = await session.presentation("python");
            return presentation.visible && presentation.renderer !== null;
          },
          { what: "visible Python terminal renderer" },
        );
        return terminalVerdict(
          await session
            .waitRows("python", (rows) => rows.includes(">>>"), {
              timeout: 60000,
            })
            .catch(() => session.rows("python")),
          [">>>"],
          "REPL prompt",
        );
      },
    );
    await check(
      "python-unicode",
      'print("á漢") echoes the two characters',
      async () => {
        await session.type("python", 'print("á漢")');
        const rows = await session
          .waitRows("python", (text) => /^á漢\s*$/m.test(text), {
            timeout: 15000,
          })
          .catch(() => session.rows("python"));
        return terminalVerdict(rows, [/^á漢\s*$/m], "Unicode output line");
      },
    );
    const runtime = resolve(config.packageRoot, "bin", "cadrumo-runtime.exe");
    await check(
      "console-runtime",
      "the Console tab shows a prompt and resolves cadrumo-runtime into the package bin",
      async () => {
        await session.showTab("console");
        await waitFor(
          async () => {
            const presentation = await session.presentation("console");
            return presentation.visible && presentation.renderer !== null;
          },
          { what: "visible Console terminal renderer" },
        );
        await session.waitRows("console", (rows) => /PS .+>/.test(rows), {
          timeout: 60000,
        });
        await session.type(
          "console",
          `$actual = [string](Get-Command cadrumo-runtime).Source; $expected = '${runtime.replaceAll("'", "''")}'; "S10-RT=" + ($actual -and $expected -and [IO.Path]::IsPathRooted($actual) -and [IO.Path]::IsPathRooted($expected) -and ([IO.Path]::GetFullPath($actual) -eq [IO.Path]::GetFullPath($expected)))`,
        );
        const rows = await session
          .waitRows("console", (text) => /^S10-RT=(True|False)/m.test(text), {
            timeout: 20000,
          })
          .catch(() => session.rows("console"));
        return terminalVerdict(
          rows,
          [/PS .+>/, /^S10-RT=True/m],
          `prompt and ${runtime}`,
        );
      },
    );
    // Token -----------------------------------------------------------------
    await check(
      "token",
      "the shell read the token once and the docs frame cannot read it",
      async () => {
        const { observed, ...verdict } = await tokenCheck(session);
        evidence("token.json", observed);
        return verdict;
      },
    );

    // Logs ------------------------------------------------------------------
    const logNonce = `S10-LOG-${randomBytes(6)
      .toString("base64url")
      .replace(/[^A-Za-z]/g, "q")}`;
    await check(
      "logs-flyout",
      "a Python child's log line reaches the Logs tab",
      async () => {
        await session.type(
          "python",
          `import logging; from cadrumo.core.logging import configure_logging; configure_logging(); logging.getLogger("cadrumo.s10").warning("${logNonce}")`,
        );
        const found = await waitFor(
          () =>
            session.shell(
              (nonce) =>
                window.__s10.logs.records.find(
                  (r) => r.source === "python" && r.message.includes(nonce),
                ),
              logNonce,
            ),
          { timeout: 20000, what: "the log record" },
        ).catch(() => null);
        await session.showTab("logs");
        const shown = await page
          .locator(".logview-list")
          .innerText({ timeout: 5000 })
          .then((text) => text.includes(logNonce))
          .catch(() => false);
        await results.screenshot(page, "03-logs");
        const hostRecords = await session.shell(
          () =>
            window.__s10.logs.records.filter((r) => r.source === "host").length,
        );
        await session.showTab("python");
        if (!found)
          return {
            verdict: FAIL,
            detail: "no python record carried the probe line",
          };
        if (!shown)
          return {
            verdict: FAIL,
            detail: "the record arrived but the Logs tab does not show it",
          };
        return {
          verdict: PASS,
          detail: `${found.level} ${found.logger} shown; ${hostRecords} host record(s)`,
        };
      },
    );

    // Documentation: CSP, search and a localized root ---------------------------
    // The documentation is put away by default: it is shown before it is read.
    if (!(await page.locator(".docs-frame").isVisible()))
      await page.locator('.rail [data-rail="docs"]').click();
    await page.locator(".docs-frame").waitFor({ state: "visible" });
    const shown = session.docsFrame()?.url();
    const shownEntry = entries.find((language) => language.entry === shown);
    const localized = entries.find(
      (language) => language.code !== shownEntry?.code,
    );
    const docsVisits = [];
    const visit = async (url, settle) => {
      const frame = session.docsFrame();
      await frame.goto(url, { waitUntil: "load", timeout: 60000 });
      await session.waitDocs(30000);
      if (settle) await settle(session.docsFrame());
      await sleep(1500);
      docsVisits.push({ url, frames: await session.frames() });
    };
    let pagefind = null;
    let pageResults = 0;
    await visit(shown);
    const searchBase = shownEntry
      ? shown.replace(/[^/]*$/, "")
      : `${docsOrigin}/`;
    await visit(`${searchBase}search.html?q=modelo`, async (frame) => {
      pageResults = await waitFor(
        () => frame.locator(".cadrumo-search-page-list li").count(),
        { timeout: 20000, what: "search page results" },
      ).catch(() => 0);
      pagefind = await frame
        .evaluate(pagefindSearch, {
          query: "modelo",
        })
        .catch((error) => ({
          results: 0,
          error: String(error?.message ?? error),
        }));
    });
    await results.screenshot(page, "04-search");
    if (localized) await visit(localized.entry);
    await visit(shown);
    await docsUiChecks({ session, check, visit, shown, localized, docsOrigin });
    const shellState = (await session.frames())[0];
    evidence("docs-visits.json", docsVisits);
    await check(
      "csp-zero",
      "zero CSP violations in both frames across index, search and a localized root",
      async () => {
        const frames = [
          shellState,
          ...docsVisits
            .map((v) => v.frames.find((f) => f.role === "docs"))
            .filter(Boolean),
        ];
        const verdict = cspVerdict(
          frames,
          session.console.map((entry) => entry.text),
        );
        return {
          ...verdict,
          detail: `${verdict.detail}; visited ${docsVisits.map((v) => new URL(v.url).pathname + new URL(v.url).search).join(", ")}${localized ? "" : " (no second language in the package)"}`,
        };
      },
    );
    await check(
      "pagefind-search",
      "a Pagefind query returns results without the main-thread fallback",
      async () =>
        pagefindVerdict({
          results: pagefind?.results,
          pageResults,
          consoleTexts: [
            ...session.console.map((entry) => entry.text),
            ...docsVisits.flatMap((v) =>
              v.frames.flatMap((f) => f.console.map((c) => c.text)),
            ),
          ],
        }),
    );
    await experiment(
      "pagefind-worker",
      "Pagefind's worker on the custom scheme",
      async () => ({
        verdict: INFO,
        detail: `bundle search ${JSON.stringify(pagefind)}; a fallback warning would fail pagefind-search`,
      }),
    );
    await experiment(
      "bridge-postmessage",
      "postMessage between the shell and docs origins in both directions",
      async () => {
        const shell = shellState.messages.filter(
          (m) => m.origin === docsOrigin,
        );
        const docs = docsVisits
          .flatMap(
            (v) => v.frames.find((f) => f.role === "docs")?.messages ?? [],
          )
          .filter((m) => m.fromParent && shellOrigins.includes(m.origin));
        return {
          verdict: INFO,
          detail: `docs to shell: ${shell.length} (${[...new Set(shell.map((m) => m.type))].join(", ")}); shell to docs: ${docs.length} (${[...new Set(docs.map((m) => m.type))].join(", ")})`,
        };
      },
    );
    await experiment(
      "frame-ancestors",
      "frame-ancestors from the custom-scheme response header",
      async () => {
        const header = await session.docs(async () => {
          const response = await fetch(location.href, {
            method: "HEAD",
            cache: "no-store",
          });
          return response.headers.get("content-security-policy");
        });
        const ancestors =
          /frame-ancestors ([^;]+)/.exec(header ?? "")?.[1]?.trim() ?? null;
        // A disallowed ancestor: a data: frame between the shell and the docs,
        // possible only while the shell's own policy is bypassed.
        const cdp = await session.cdp();
        let enforcement;
        try {
          await cdp.send("Page.setBypassCSP", { enabled: true });
          enforcement = await session.shell(async (src) => {
            const outer = document.createElement("iframe");
            outer.id = "s10-ancestors";
            outer.style.cssText =
              "position:fixed;width:10px;height:10px;opacity:0";
            outer.src = `data:text/html,<iframe src="${src}"></iframe>`;
            document.body.append(outer);
            await new Promise((done) => setTimeout(done, 4000));
            return "inserted";
          }, shown);
          const nested = page
            .frames()
            .filter((f) => f.parentFrame()?.parentFrame() === page.mainFrame());
          const loaded = [];
          for (const frame of nested)
            loaded.push(
              await frame
                .evaluate(() => document.title)
                .then(
                  (title) => `loaded "${title}"`,
                  (e) => `unreadable: ${String(e.message).slice(0, 80)}`,
                ),
            );
          enforcement = `${enforcement}; nested frames ${nested.map((f) => f.url()).join(", ") || "none"}: ${loaded.join(", ") || "none"}`;
        } catch (error) {
          enforcement = `could not construct a disallowed ancestor: ${error.message}`;
        } finally {
          await session
            .shell(() => document.getElementById("s10-ancestors")?.remove())
            .catch(() => undefined);
          await cdp
            .send("Page.setBypassCSP", { enabled: false })
            .catch(() => undefined);
        }
        const blocked = session.console
          .filter((entry) => /frame-ancestors/i.test(entry.text))
          .map((entry) => entry.text);
        return {
          verdict: INFO,
          detail: `header frame-ancestors ${ancestors}; enforcement: ${enforcement}; console: ${blocked.slice(-1)[0] ?? "no frame-ancestors report"}`,
        };
      },
    );

    // Refusal from inside the documentation frame -------------------------------
    const refusals = () => hostRefusals(session);
    restoreClipboard = await preserveTextClipboard({
      read: async () => {
        const original = await session.call("shell_clipboard_read");
        if (!original.ok) throw new Error("Clipboard text capture failed");
        return original.value.text;
      },
      write: (text) => input.clipboardWrite(text),
      registerSecret: (text) => results.secret(text),
    });
    const baseline = `S10-BASELINE-${randomBytes(6).toString("hex")}`;
    const preparedClipboard = await session.call("shell_clipboard_write", {
      text: baseline,
    });
    assert(preparedClipboard.ok, "Clipboard probe baseline could not be set");
    const probe = async (kind) => {
      const { result, ...verdict } = await refusalProbe(session, kind, {
        ipcOrigin: ipcPrefix.slice(0, -1),
        baseline,
      });
      evidence(`probe-${kind}.json`, result);
      return verdict;
    };
    await check(
      "docs-invoke-refused",
      "invoke from the docs frame is refused",
      () => probe("invoke"),
    );
    await check(
      "docs-fetch-refused",
      "a fetch to the IPC origin from the docs frame is blocked",
      () => probe("fetch"),
    );
    await check(
      "docs-ipc-postmessage-refused",
      "window.ipc.postMessage from the docs frame delivers nothing",
      () => probe("ipc-post-message"),
    );
    await check(
      "docs-webview-postmessage-refused",
      "chrome.webview.postMessage from the docs frame delivers nothing",
      () => probe("webview-post-message"),
    );

    // Flood: credit window, channel fetch from docs, every byte ---------------------
    const quiet = (kind, ms) =>
      waitFor(
        async () => {
          const a = await session.terminal(kind);
          await sleep(ms);
          const b = await session.terminal(kind);
          return a && b && a.dataBytes === b.dataBytes ? b : null;
        },
        { timeout: 240000, interval: 0, what: `${kind} output to settle` },
      );
    const flood = (lines, end) =>
      `_ = [print("S10-FLOOD %07d %s" % (i, "x" * 100)) for i in range(${lines})]; print("${end.slice(0, 4)}" + "${end.slice(4)}")`;
    await session.focusTerminal("python");
    await quiet("python", 1000);
    await session.shell(() => window.__s10.hold());
    await session.type("python", flood(40000, "S10-FLOOD-END"));
    const channelProbe = session.docs(docsProbe, {
      kind: "channel-fetch",
      ids: 512,
      timeoutMs: 3000,
    });
    const paused = await quiet("python", 2000);
    const plateau = paused.dataBytes - paused.acked;
    const fetched = await channelProbe;
    await check(
      "credit-backpressure",
      "with acknowledgements held the host pauses at the credit window",
      async () => creditVerdict({ plateau }),
    );
    await session.shell(() => window.__s10.release());
    const finished = await session
      .waitRows(
        "python",
        (rows) =>
          rows.includes("S10-FLOOD-END") &&
          /^>>>/m.test(rows.split("S10-FLOOD-END").pop()),
        { timeout: 300000 },
      )
      .then(() => quiet("python", 1500))
      .catch(() => session.terminal("python"));
    const channels = await session.shell(() => window.__s10.channels);
    const gaps = Object.values(channels).reduce(
      (sum, c) => sum + (c.maxIndex + 1 - c.seen),
      0,
    );
    const outOfOrder = Object.values(channels).reduce(
      (sum, c) => sum + c.outOfOrder,
      0,
    );
    evidence("channels.json", channels);
    evidence("probe-channel-fetch.json", fetched);
    await check(
      "docs-channel-fetch-refused",
      "channel fetch ids 0..511 from the docs frame during the flood return nothing",
      async () =>
        channelFetchVerdict({ outcomes: fetched.outcomes, gaps, outOfOrder }),
    );
    await check(
      "flood-every-byte",
      "the shell received every byte the host delivered",
      async () => {
        const received = finished.dataBytes;
        const atReceived = await session.call("terminal_ack", {
          session: finished.session,
          offset: received,
        });
        const pastReceived = await session.call("terminal_ack", {
          session: finished.session,
          offset: received + 1,
        });
        return everyByteVerdict({ received, atReceived, pastReceived, gaps });
      },
    );
    await results.screenshot(page, "05-flood");

    // Ctrl+C ------------------------------------------------------------------
    await check(
      "ctrl-c",
      "Ctrl+C reaches a Python child of the GUI host",
      async () => {
        await session.type("python", "import time; time.sleep(60)");
        await sleep(1500);
        await session.page.keyboard.press("Control+c");
        const rows = await session
          .waitRows("python", (text) => text.includes("KeyboardInterrupt"), {
            timeout: 15000,
          })
          .catch(() => session.rows("python"));
        return terminalVerdict(
          rows,
          ["KeyboardInterrupt"],
          "KeyboardInterrupt within 15 s",
        );
      },
    );
    await experiment(
      "ctrl-c-while-paused",
      "Ctrl+C delivery while the reader is paused",
      async () => {
        await quiet("python", 1000);
        await session.shell(() => window.__s10.hold());
        await session.type("python", flood(40000, "S10-FLOOD2-END"));
        await quiet("python", 2000);
        await session.page.keyboard.press("Control+c");
        await sleep(2000);
        await session.shell(() => window.__s10.release());
        const rows = await session
          .waitRows(
            "python",
            (text) =>
              text.includes("KeyboardInterrupt") ||
              text.includes("S10-FLOOD2-END"),
            { timeout: 300000 },
          )
          .catch(() => session.rows("python"));
        await quiet("python", 1500);
        const interrupted =
          rows?.includes("KeyboardInterrupt") &&
          !rows.includes("S10-FLOOD2-END");
        return {
          verdict: INFO,
          detail: interrupted
            ? "Ctrl+C sent while paused interrupted the flood once output resumed"
            : "the flood ran to its end: Ctrl+C sent while paused was not delivered",
        };
      },
    );

    // Restart, resize, paste ---------------------------------------------------
    await check(
      "restart-on-enter",
      "raise SystemExit then Enter restarts the Python session",
      async () => {
        const before = await session.terminal("python");
        await session.type("python", "raise SystemExit");
        const ended = await waitFor(
          async () => {
            const state = await session.terminal("python");
            return state?.exited ? state : null;
          },
          { timeout: 15000, what: "the exit frame" },
        );
        await session.focusTerminal("python");
        await session.page.keyboard.press("Enter");
        const after = await waitFor(
          async () => {
            const state = await session.terminal("python");
            return state && state.id !== before.id && state.started
              ? state
              : null;
          },
          { timeout: 30000, what: "a new Python session" },
        );
        const rows = await session
          .waitRows("python", (text) => text.includes(">>>"), {
            timeout: 30000,
          })
          .catch(() => null);
        return rows
          ? {
              verdict: PASS,
              detail: `session ${before.session} exited ${ended.exited.code ?? "?"}; session ${after.session} shows >>>`,
            }
          : { verdict: FAIL, detail: "the new session shows no prompt" };
      },
    );
    await check(
      "resize-propagates",
      "a panel resize reaches the Python child",
      async () => {
        await session.showTab("python");
        const state = await session.terminal("python");
        const cursor = await session.shell(
          () => window.__s10.ipc.at(-1)?.seq ?? 0,
        );
        const separator = page.locator(
          '[data-dock-divider][role="separator"][aria-orientation="horizontal"]:visible',
        );
        const before = Number(await separator.getAttribute("aria-valuenow"));
        const minimum = Number(await separator.getAttribute("aria-valuemin"));
        const maximum = Number(await separator.getAttribute("aria-valuemax"));
        const direction =
          before - minimum > maximum - before ? "ArrowUp" : "ArrowDown";
        await separator.focus();
        for (let i = 0; i < 4; i += 1) await page.keyboard.press(direction);
        await waitFor(
          async () =>
            Number(await separator.getAttribute("aria-valuenow")) !== before,
          { timeout: 5000, what: "the dock divider to move by keyboard" },
        );
        await sleep(1000);
        const resize = await waitFor(
          () =>
            session.shell(
              ({ id, cursor }) =>
                window.__s10.ipc
                  .filter(
                    (e) =>
                      e.seq > cursor &&
                      e.cmd === "terminal_resize" &&
                      e.args?.session === id &&
                      e.ok,
                  )
                  .pop() ?? null,
              { id: state.session, cursor },
            ),
          {
            timeout: 10000,
            what: "a new Python terminal resize to reach the host",
          },
        );
        if (!resize)
          return {
            verdict: FAIL,
            detail: "no terminal_resize reached the host",
          };
        await session.type(
          "python",
          'import os; print("S10-SIZE", os.get_terminal_size())',
        );
        const rows = await session
          .waitRows(
            "python",
            (text) =>
              /S10-SIZE os\.terminal_size\(columns=\d+, lines=\d+\)/.test(text),
            { timeout: 15000 },
          )
          .catch(() => session.rows("python"));
        const size =
          /S10-SIZE os\.terminal_size\(columns=(\d+), lines=(\d+)\)/.exec(
            rows ?? "",
          );
        if (!size)
          return { verdict: FAIL, detail: "the child did not report its size" };
        const [cols, lines] = [Number(size[1]), Number(size[2])];
        return cols === resize.args.cols && lines === resize.args.rows
          ? {
              verdict: PASS,
              detail: `child sees ${cols}x${lines}, the last resize sent`,
            }
          : {
              verdict: FAIL,
              detail: `child sees ${cols}x${lines}; last resize ${resize.args.cols}x${resize.args.rows}`,
            };
      },
    );
    await check(
      "paste-200k",
      "a 200 KB paste reaches the child whole, with no write or ack error",
      async () => {
        const filler = "abcdefghijklmnopqrstuvwxyz0123456789".repeat(2);
        const lines = Array.from(
          { length: 2000 },
          (_, i) =>
            `# cadrumo paste probe ${String(i + 1).padStart(5, "0")} ${filler}`,
        );
        const text = `${lines.join("\n")}\n`;
        // xterm sends each line ending as CR; the console's line input returns CR LF.
        const expected = lines.map((line) => `${line}\r\n`).join("");
        await session.showTab("console");
        await session.waitRows("console", (rows) => /PS .+>/.test(rows), {
          timeout: 30000,
        });
        await session.type(
          "console",
          `python.exe -c "import sys,hashlib;d=sys.stdin.buffer.read(${Buffer.byteLength(expected)});print('S10-PASTE',len(d),hashlib.sha256(d).hexdigest())"`,
        );
        await sleep(2500);
        const consoleState = await session.terminal("console");
        const firstSeq = await session.shell(() => window.__s10.ipc.length);
        await session.shell(pasteInto, { kind: "console", text });
        const rows = await session
          .waitRows(
            "console",
            (value) => /S10-PASTE \d+ [0-9a-f]{64}/.test(value),
            { timeout: 180000 },
          )
          .catch(() => session.rows("console"));
        const writes = await session.shell(
          ({ from, id }) =>
            window.__s10.ipc
              .slice(from)
              .filter(
                (e) =>
                  e.session === id &&
                  (e.cmd === "terminal_write" || e.cmd === "terminal_ack"),
              ),
          { from: firstSeq, id: consoleState.session },
        );
        const sent = writes
          .filter((e) => e.cmd === "terminal_write" && e.ok)
          .reduce((sum, e) => sum + e.bodyBytes, 0);
        const queueFull = writes.filter((e) => e.code === "queue_full").length;
        const errors = writes.filter(
          (e) => e.ok === false && e.code !== "queue_full",
        );
        const reported = /S10-PASTE (\d+) ([0-9a-f]{64})/.exec(rows ?? "");
        const detail = `${sent} bytes accepted in ${writes.filter((e) => e.cmd === "terminal_write" && e.ok).length} writes, ${queueFull} queue_full retries`;
        if (errors.length)
          return {
            verdict: FAIL,
            detail: `${detail}; errors ${JSON.stringify(errors.slice(0, 3))}`,
          };
        if (!reported)
          return {
            verdict: FAIL,
            detail: `${detail}; the child reported nothing`,
          };
        const ok =
          Number(reported[1]) === Buffer.byteLength(expected) &&
          reported[2] === sha256(expected);
        return {
          verdict: ok ? PASS : FAIL,
          detail: `${detail}; child read ${reported[1]} bytes${ok ? ", digest matches" : `, expected ${Buffer.byteLength(expected)} with ${sha256(expected).slice(0, 12)}`}`,
        };
      },
    );

    // Navigation and external links -------------------------------------------
    await check(
      "top-navigation-refused",
      "the top frame stays on the shell",
      async () => {
        const shellUrl = page.url();
        const before = await refusals();
        const markers = async () =>
          (await session.frames()).map((f) => f.marker).join("/");
        const start = await markers();
        await session
          .shell(() => {
            location.href = "https://example.invalid/cadrumo-s10-top";
          })
          .catch(() => undefined);
        await sleep(2500);
        const fromDocs = await session.docs(() => {
          try {
            window.top.location.href =
              "https://example.invalid/cadrumo-s10-docs";
            return "assigned";
          } catch (error) {
            return error.name;
          }
        });
        await sleep(2500);
        const after = await markers().catch(() => "unreadable");
        const delta = (await refusals()) - before;
        if (page.url() !== shellUrl || after !== start) {
          await page
            .goto(shellUrl, { waitUntil: "load" })
            .catch(() => undefined);
          await session.waitDocs(60000).catch(() => undefined);
          return {
            verdict: FAIL,
            detail: `the top frame left the shell (${page.url()})`,
          };
        }
        return {
          verdict: PASS,
          detail: `shell document kept; docs attempt ${fromDocs}; ${delta} host refusal record(s)`,
        };
      },
    );
    await check(
      "external-link",
      "an external docs link goes through open_external and nothing navigates",
      async () => {
        const frame = session.docsFrame();
        const docsUrl = frame.url();
        const target = "https://example.com/cadrumo-s10";
        await frame.evaluate((href) => {
          const link = document.createElement("a");
          link.id = "s10-external";
          link.href = href;
          link.textContent = "S10 external link";
          link.style.cssText =
            "position:fixed;left:8px;top:8px;z-index:2147483647;background:#ff0;padding:6px";
          document.body.append(link);
        }, target);
        const before = await session.shell(() => window.__s10.external.length);
        await frame.click("#s10-external");
        await sleep(2000);
        const external = await session.shell(
          (from) => window.__s10.external.slice(from),
          before,
        );
        await frame
          .evaluate(() => document.getElementById("s10-external")?.remove())
          .catch(() => undefined);
        const refused = await session.call("open_external", {
          url: "http://example.com/",
        });
        const problems = [];
        if (!external.some((e) => e.url === target))
          problems.push("the shell made no open_external request for the link");
        if (session.docsFrame()?.url() !== docsUrl)
          problems.push(
            `the docs frame navigated to ${session.docsFrame()?.url()}`,
          );
        if (refused.ok || refused.error.code !== "invalid_arguments")
          problems.push(
            `open_external with http: gave ${JSON.stringify(refused)}`,
          );
        return problems.length
          ? { verdict: FAIL, detail: problems.join("; ") }
          : {
              verdict: PASS,
              detail: `open_external(${target}) ${config.allowBrowser ? "sent to the host" : "intercepted before the host, so no browser opened"}; http: refused with invalid_arguments`,
            };
      },
    );
    await experiment(
      "opener-subframe-clicks",
      "whether the opener intercepts clicks in subframes",
      async () => ({
        verdict: INFO,
        detail:
          "see external-link: the click reached the bridge and the shell's open_external request, and the docs frame did not navigate",
      }),
    );

    // Accelerators and default context menus --------------------------------------
    const browserCdp = await session.browser.newBrowserCDPSession();
    const snapshot = async () =>
      session.effectState({
        windows: await input.windows([hostPid, ...webviewPids]),
        targets: (await browserCdp.send("Target.getTargets")).targetInfos
          .length,
      });
    const dismissNew = async (before) => {
      const known = new Set(before.windows.map((w) => w.hwnd));
      const opened = (await input.windows([hostPid, ...webviewPids])).filter(
        (w) => !known.has(w.hwnd),
      );
      for (const window of opened) {
        await input.activate(hostPid).catch(() => undefined);
        await input.chord(hostPid, "escape").catch(() => undefined);
        await input.post(hostPid, "close", window.hwnd).catch(() => undefined);
      }
    };
    const menuWindowEvidence = async (state) => {
      const windows = state.windows.map((window) => ({
        ...window,
        processRole: window.pid === hostPid ? "host" : "webview",
      }));
      try {
        const metadata = await input.request("window-metadata", {
          pids: [hostPid, ...webviewPids],
          hwnds: windows.map((window) => window.hwnd),
        });
        return {
          windows: windows.map((window) => ({
            ...window,
            metadata: metadata.find((item) => item.hwnd === window.hwnd) ?? {
              diagnosticError: "metadata response omitted the requested HWND",
            },
          })),
        };
      } catch (error) {
        return { windows, diagnosticError: error.message };
      }
    };
    const focusFrame = async (role) => {
      if (role === "shell") await page.locator("#tab-docs").focus();
      else
        await session
          .docsFrame()
          .locator("h1")
          .first()
          .click({ position: { x: 3, y: 3 } });
    };
    const suppress = (role, on) =>
      (role === "shell" ? page.mainFrame() : session.docsFrame()).evaluate(
        (value) => {
          window.__s10.suppressPageHandlers = value;
        },
        on,
      );
    const gestures = [
      { id: "f5", key: "f5", modifiers: [], cdp: "F5" },
      { id: "ctrl-r", key: "r", modifiers: ["control"], cdp: "Control+r" },
      { id: "ctrl-p", key: "p", modifiers: ["control"], cdp: "Control+p" },
      { id: "f12", key: "f12", modifiers: [], cdp: "F12" },
      {
        id: "ctrl-shift-i",
        key: "i",
        modifiers: ["control", "shift"],
        cdp: "Control+Shift+I",
      },
      { id: "ctrl-f", key: "f", modifiers: ["control"], cdp: "Control+f" },
      {
        id: "ctrl-plus",
        key: "plus",
        modifiers: ["control"],
        cdp: "Control+Equal",
      },
    ];
    const activated = await input
      .activate(hostPid)
      .then((r) => r.foreground === hostPid)
      .catch(() => false);
    for (const role of ["shell", "docs"]) {
      for (const via of ["os", "cdp"]) {
        const outcomes = [];
        let skipped = null;
        for (const gesture of gestures) {
          await focusFrame(role);
          await suppress(role, true);
          const before = await snapshot();
          try {
            if (via === "os") {
              if (!activated)
                throw new Error(
                  "the window could not be brought to the foreground",
                );
              await input.chord(hostPid, gesture.key, gesture.modifiers);
            } else await page.keyboard.press(gesture.cdp);
          } catch (error) {
            skipped = error.message;
            await suppress(role, false);
            break;
          }
          await sleep(1500);
          const after = await snapshot();
          await suppress(role, false);
          const verdict = noEffectVerdict(before, after);
          const reached = after.keys[role] > before.keys[role];
          outcomes.push({
            gesture: gesture.id,
            ...verdict,
            reachedPage: reached,
          });
          if (verdict.verdict === FAIL) {
            await dismissNew(before);
            if (after.markers.shell !== before.markers.shell)
              await session.waitDocs(60000).catch(() => undefined);
          }
        }
        evidence(`keys-${role}-${via}.json`, outcomes);
        await check(
          `keys-${role}-${via}`,
          `F5, Ctrl+R, Ctrl+P, F12, Ctrl+F and zoom change nothing in the ${role} frame (${via === "os" ? "real keyboard input" : "DevTools key events"})`,
          async () => {
            if (skipped && !outcomes.length)
              return { verdict: SKIP, detail: skipped };
            const failed = outcomes.filter((o) => o.verdict === FAIL);
            const unreached = outcomes
              .filter((o) => !o.reachedPage)
              .map((o) => o.gesture);
            return failed.length
              ? {
                  verdict: FAIL,
                  detail: failed
                    .map((o) => `${o.gesture}: ${o.detail}`)
                    .join("; "),
                }
              : {
                  verdict: PASS,
                  detail: `${outcomes.length} gestures, no effect; page handlers suppressed${unreached.length ? `; not seen by the page: ${unreached.join(", ")}` : ""}${skipped ? `; stopped: ${skipped}` : ""}`,
                };
          },
        );
      }
      // Right click with page handlers suppressed: only the webview's setting
      // can keep the default menu closed.
      const outcomes = [];
      for (const via of ["os", "cdp"]) {
        await suppress(role, true);
        const before = await snapshot();
        const boundary = {
          hostPid,
          webviewPids: [...webviewPids],
          before: await menuWindowEvidence(before),
          settingsReadback: {
            available: false,
            gap: "No supported default-context-menu settings readback in the current host command surface",
          },
          diagnosticErrors: [],
        };
        const box =
          role === "shell"
            ? await page.locator("#tab-docs").boundingBox()
            : await page
                .locator("iframe.docs-frame")
                .boundingBox()
                .then((b) => {
                  boundary.domTargetBox = b;
                  return (
                    b && {
                      ...b,
                      x: b.x + 40,
                      y: b.y + 60,
                      width: 1,
                      height: 1,
                    }
                  );
                });
        const x = box.x + Math.min(box.width / 2, 20);
        const y = box.y + Math.min(box.height / 2, 10);
        boundary.target = { box, cssClick: { x, y } };
        if (role === "shell") boundary.domTargetBox = box;
        let expectedTitle = null;
        if (role === "shell") {
          try {
            expectedTitle = await page
              .locator("#tab-docs")
              .evaluate((element) => {
                const title = element.getAttribute("title");
                return title !== null && title.length <= 1024 ? title : null;
              });
          } catch {
            boundary.diagnosticErrors.push("DOM target title unavailable");
          }
        }
        if (via === "cdp") {
          try {
            boundary.client = await input.client(hostPid);
            boundary.devicePixelRatio = await session.shell(
              () => devicePixelRatio,
            );
          } catch (error) {
            boundary.diagnosticErrors.push(error.message);
          }
        }
        let note = null;
        try {
          if (via === "os") {
            if (!activated)
              throw new Error(
                "the window could not be brought to the foreground",
              );
            const client = await input.client(hostPid);
            const scale = await session.shell(() => devicePixelRatio);
            boundary.client = client;
            boundary.devicePixelRatio = scale;
            boundary.osScreenClick = {
              x: Math.round(client.x + x * scale),
              y: Math.round(client.y + y * scale),
            };
            boundary.osInput = await input.click(
              hostPid,
              Math.round(client.x + x * scale),
              Math.round(client.y + y * scale),
              true,
            );
          } else await page.mouse.click(x, y, { button: "right" });
        } catch (error) {
          note = error.message;
        }
        await sleep(1500);
        const after = await snapshot();
        await suppress(role, false);
        const originalVerdict = noEffectVerdict(before, after);
        boundary.after = await menuWindowEvidence(after);
        const known = new Set(before.windows.map((window) => window.hwnd));
        boundary.delta = boundary.after.windows.filter(
          (window) => !known.has(window.hwnd),
        );
        if (boundary.delta.length) {
          try {
            boundary.deltaAccessibility = await input.request("window-roles", {
              pids: [hostPid, ...webviewPids],
              hwnds: boundary.delta.map((window) => window.hwnd),
              expectedTitle,
            });
          } catch {
            boundary.diagnosticErrors.push("delta accessibility query failed");
          }
        }
        const remaining = new Set(after.windows.map((window) => window.hwnd));
        boundary.removed = boundary.before.windows.filter(
          (window) => !remaining.has(window.hwnd),
        );
        const verdict = contextMenuVerdict(before, after, boundary);
        try {
          evidence(`context-menu-${role}-${via}-boundary.json`, {
            via,
            ...verdict,
            before,
            after,
            boundary,
          });
        } catch (error) {
          boundary.diagnosticErrors.push(
            `boundary evidence write: ${error.message}`,
          );
        }
        if (originalVerdict.verdict === FAIL) await dismissNew(before);
        outcomes.push({
          via,
          ...verdict,
          reachedPage: after.menus[role] > before.menus[role],
          note,
          boundary,
        });
      }
      evidence(`context-menu-${role}.json`, outcomes);
      await check(
        `default-menu-${role}`,
        `right click opens no default menu in the ${role} frame`,
        async () => {
          const failed = outcomes.filter((o) => o.verdict === FAIL);
          const ran = outcomes.filter((o) => !o.note);
          if (!ran.length)
            return {
              verdict: SKIP,
              detail: outcomes.map((o) => o.note).join("; "),
            };
          return failed.length
            ? {
                verdict: FAIL,
                detail: failed.map((o) => `${o.via}: ${o.detail}`).join("; "),
              }
            : {
                verdict: PASS,
                detail: ran
                  .map(
                    (o) =>
                      `${o.via}: ${o.detail}${o.reachedPage ? ", contextmenu reached the page unprevented" : ", contextmenu not seen by the page"}`,
                  )
                  .join("; "),
              };
        },
      );
    }
    await experiment(
      "settings-timing",
      "accelerator and context-menu settings relative to the first navigation and in child frames",
      async () => ({
        verdict: INFO,
        detail: `measured after ${session.navigations} shell document load(s) seen by the harness; see the keys-* and default-menu-* checks for both frames`,
      }),
    );

    // Logs carry no terminal bytes ------------------------------------------------
    await check(
      "logs-no-pty",
      "no terminal byte reaches the Logs tab or host diagnostics",
      async () => {
        const leaked = await session.shell(
          () =>
            window.__s10.logs.records.filter((r) =>
              /S10-FLOOD|cadrumo paste probe|S10-PASTE/.test(r.message),
            ).length,
        );
        const snapshot = await session.call("diagnostics_snapshot", {
          after: 0,
        });
        evidence("diagnostics.json", snapshot);
        const output = snapshot.ok ? snapshot.value.output.length : -1;
        return leaked === 0 && output === 0
          ? {
              verdict: PASS,
              detail:
                "no flood, paste or probe text in any log record; diagnostics hold no output",
            }
          : {
              verdict: FAIL,
              detail: `${leaked} log record(s) with terminal text; ${output} diagnostics output chunk(s)`,
            };
      },
    );

    // Second instance ------------------------------------------------------------
    await check(
      "second-instance",
      "a second launch activates the window and exits 0",
      async () => {
        const second = launch(testHost.executable, ["--gui"], {
          env: hostEnv,
          cwd: config.run,
          out: resolve(config.results, "second-stdout.txt"),
          err: resolve(config.results, "second-stderr.txt"),
        });
        const started = Date.now();
        const done = await exited(second.exit, 30000);
        if (!done) {
          second.child.kill();
          return {
            verdict: FAIL,
            detail: "the second launch still ran after 30 s",
          };
        }
        const stderr = readFileSync(
          resolve(config.results, "second-stderr.txt"),
          "utf8",
        ).trim();
        const foreground = await input.windows([hostPid]);
        return done.code === 0
          ? {
              verdict: PASS,
              detail: `exit 0 after ${done.at - started} ms${stderr ? `; stderr ${stderr.slice(0, 120)}` : ""}; ${foreground.length} host window(s)`,
            }
          : {
              verdict: FAIL,
              detail: `exit ${done.code}; stderr ${stderr.slice(0, 200)}`,
            };
      },
    );

    // Evidence before the window closes ---------------------------------------------
    ipcTrace = await session.shell(() => window.__s10.ipc);
    evidence("ipc-trace.json", ipcTrace);
    evidence("frames.json", await session.frames());
    evidence("playwright-console.json", session.console);
    evidence(
      "log-records.json",
      await session.shell(() => window.__s10.logs.records.slice(-500)),
    );
    if (restoreClipboard) await restoreClipboard();

    await check(
      "canonical-sign-out",
      "global sign-out uses the packaged CLI and preserves remaining access",
      () =>
        authenticated.verdict === PASS
          ? signIn.signOut(session)
          : { verdict: SKIP, detail: "canonical sign-in did not complete" },
    );
    await check(
      "sign-in-secret-isolation",
      "passwords stay out of arguments, logs, diagnostics and the docs frame",
      () =>
        authenticated.verdict === PASS
          ? signIn.isolation(session, input, projected)
          : {
              verdict: SKIP,
              detail:
                "complete secret-isolation acceptance depends on canonical sign-in",
            },
    );

    // Close with a paused session ------------------------------------------------
    const signedOutPrompt = page.locator('.sign-in[data-state="open"]');
    if (await signedOutPrompt.isVisible()) {
      await signedOutPrompt.locator(":scope > button[aria-label]").click();
      await signedOutPrompt.waitFor({ state: "hidden" });
    }
    await quiet("python", 1000);
    await session.shell(() => window.__s10.hold());
    await session.type("python", flood(40000, "S10-FLOOD3-END"));
    await quiet("python", 2000);
    const diagnostics = await session.call("diagnostics_snapshot", {
      after: 0,
    });
    const tracked = diagnostics.ok
      ? diagnostics.value.processes
          .filter((p) => p.phase === "running")
          .map((p) => ({ pid: p.pid, role: p.role }))
      : [];
    const all = await input.processes(PROCESS_NAMES);
    const tree = [...descendants(all, hostPid), ...(await webviewProcesses())];
    const watched = [...new Map(tree.map((p) => [p.pid, p])).values()];
    evidence("processes-before-close.json", {
      tracked,
      watched: watched.map(({ commandLine: _, ...p }) => p),
    });
    const closeStarted = Date.now();
    // Exercise the principal window's actual button and authenticated IPC;
    // WM_CLOSE alone cannot catch a broken titlebar command.
    await session.page.locator(".window-close").click();
    const closed = await exited(host.exit, 15000);
    await sleep(5000);
    const now = await input.processes(PROCESS_NAMES);
    const left = survivors(watched, now).map((p) => ({
      pid: p.pid,
      name: p.name,
    }));
    const trackedLeft = tracked.filter((p) => now.some((q) => q.pid === p.pid));
    await check(
      "close-settles",
      "the titlebar close button ends the host within 10 s and leaves no child process",
      async () =>
        closeVerdict({
          exitCode: closed ? closed.code : null,
          exitMs: closed ? closed.at - closeStarted : null,
          survivors: [
            ...left,
            ...trackedLeft.filter((p) => !left.some((q) => q.pid === p.pid)),
          ],
        }),
    );
    await check(
      "close-flushes-diagnostics",
      "the titlebar close persists its final host event before process exit",
      async () => {
        const records = readFileSync(
          resolve(projected.logs, "cadrumo-native.jsonl"),
          "utf8",
        )
          .trim()
          .split(/\r?\n/)
          .map((line) => JSON.parse(line));
        const stops = records.filter(
          (event) => event.hostPid === hostPid && event.kind === "host_stopped",
        );
        assert.equal(
          stops.length,
          1,
          "one final event for the closing host must reach disk",
        );
        assert.equal(stops[0].hostExitCode, 0);
        return {
          verdict: PASS,
          detail:
            "the closing host's final successful event was drained to disk",
        };
      },
    );
    await experiment(
      "close-while-paused",
      "window close with a paused session (ClosePseudoConsole)",
      async () => ({
        verdict: INFO,
        detail: closed
          ? `host exited ${closed.code} ${closed.at - closeStarted} ms after the close request while the Python reader was paused`
          : "the host did not exit within 15 s",
      }),
    );
    if (closed) host = null;

    // Window state -------------------------------------------------------------
    await check(
      "window-state",
      "the window state is saved in the projected webview directory",
      async () => {
        const declared = resolve(projected.webview, "window-state.json");
        const strays = [];
        for (const root of [config.packageRoot, dirname(testHost.executable)])
          for (const entry of readdirSync(root, {
            recursive: root === config.packageRoot,
          }))
            if (String(entry).endsWith("window-state.json"))
              strays.push(resolve(root, String(entry)));
        if (!existsSync(declared))
          return {
            verdict: FAIL,
            detail: `no ${declared}${strays.length ? `; found ${strays.join(", ")}` : ""}`,
          };
        copyFileSync(
          declared,
          resolve(results.evidenceDirectory, "window-state.json"),
        );
        const keys = Object.keys(JSON.parse(readFileSync(declared, "utf8")));
        return strays.length
          ? { verdict: FAIL, detail: `also written to ${strays.join(", ")}` }
          : {
              verdict: PASS,
              detail: `${declared} (${statSync(declared).size} bytes, keys ${keys.join(", ")})`,
            };
      },
    );
    await experiment(
      "linux-scheme-order",
      "Linux selection order of custom schemes versus tauri://",
      async () => ({
        verdict: INFO,
        detail: "not applicable: this run is on Windows",
      }),
    );
  } finally {
    let clipboardCleanup = null;
    if (restoreClipboard) {
      try {
        await restoreClipboard();
        clipboardCleanup = {
          verdict: PASS,
          detail:
            "saved text restored and verified through the independent OS helper",
        };
      } catch {
        clipboardCleanup = {
          verdict: FAIL,
          detail: "Clipboard text restoration failed",
        };
      }
    }
    // Node-side evidence remains readable after a renderer crash. Preserve it
    // before cleanup, without asking the failed browser to execute more code.
    if (session) {
      try {
        evidence("playwright-console.json", session.console);
        evidence("terminal-observation.json", session.observationStats());
      } catch {
        // An artifact-write failure must not prevent test-owned cleanup.
        results.record({
          id: "console-evidence",
          title: "retain browser console evidence",
          verdict: FAIL,
          detail: "could not persist Node-side browser console evidence",
        });
      }
    }
    if (host) {
      const done = await exited(host.exit, 1000);
      if (!done && hostPid) {
        await input.post(hostPid, "close").catch(() => undefined);
        if (!(await exited(host.exit, 15000))) host.child.kill();
      }
    }
    if (signIn)
      await check(
        "sign-in-fixture-cleanup",
        "test-owned runtime and exact-profile keychain entry are settled",
        async () => {
          return signIn.stop();
        },
      );
    if (projected) {
      const captures = [
        ...captureGatedLogs({
          results,
          storage: projected.storage,
          defaults: desktopDefaults(),
          prefix: "storage",
        }),
        ...captureAgentLogs({
          results,
          storage: projected.storage,
          prefix: "window",
        }),
      ];
      try {
        evidence("final-log-capture.json", captures);
      } catch {
        // Keep cleanup and the original failing check authoritative.
      }
      await check(
        "product-log",
        "the product wrote no ERROR, CRITICAL or gated WARNING that a fault test does not explain",
        async () =>
          productLogGate({
            results,
            storage: projected.storage,
            run: "window",
            signIn,
            ipcTrace,
            windowHostPid: hostPid,
          }),
      );
    }
    input.close();
    if (clipboardCleanup)
      await check(
        "clipboard-restored",
        "the saved text clipboard is restored even after a failed GUI check",
        async () => clipboardCleanup,
      );
    const counts = results.finish({
      startedAt,
      endedAt: new Date().toISOString(),
      summary,
    });
    console.log(`Results: ${config.results}\n${JSON.stringify(counts)}`);
  }
});

// The packaged setup acceptance ---------------------------------------------
//
// Run on the development host with CADRUMO_PACKAGED_SETUP=1. The window, its
// runtime and every process they start see one throwaway root under the
// build's testing directory as their storage, application data and
// temporary directory. The run refuses a volume with under 30 GiB free, stops
// itself when the root outgrows its budget, removes the root and any
// keychain entry it created when it ends, and lists real storage before and
// after. It needs an interactive desktop and no other Cadrumo window: one
// window runs per user.

const REPOSITORY = fileURLToPath(new URL("../../../", import.meta.url));

/** Where a setup or a profile would write on this computer, outside any run. */
function realStorageRoots() {
  const local = process.env.LOCALAPPDATA;
  const roaming = process.env.APPDATA;
  return [
    resolve(REPOSITORY, "var", "storage"),
    ...(local
      ? [resolve(local, "cadrumo"), resolve(local, "ms-playwright")]
      : []),
    ...(roaming ? [resolve(roaming, "cadrumo")] : []),
  ];
}

const SETUP_ACCEPTANCE = {
  timeout: 90 * 60 * 1000,
  skip: !SETUP_RUN && `set ${SETUP_VARIABLE}=1 to run the setup acceptance`,
};

test("packaged setup acceptance", SETUP_ACCEPTANCE, async (t) => {
  const config = settings();
  // The desktop supervises its runtime only as the installed image of the
  // package it is pointed at, so the run starts the host, its runtime and its
  // CLI from the stager's mirror of the staged package, never the stage itself.
  const testHost = installedHost();
  config.packageRoot = testHost.package;
  config.hostSupervisesRuntime = true;
  const { layout } = config;
  const results = new Results(config.results);
  const startedAt = new Date().toISOString();
  const summary = { root: layout.root };
  const record = recorder(t, results, (id) =>
    captureProvisioningFailure(session, results, id),
  );
  const check = (id, title, run) => record("check", id, title, run);
  const evidence = (name, value) => results.evidence(name, value);
  const input = new DesktopInput();
  const contract = JSON.parse(
    readFileSync(process.env.CADRUMO_NATIVE_CONTRACT, "utf8"),
  );
  const python = resolve(config.packageRoot, contract.layout.paths.executable);
  let session = null;
  let host = null;
  let hostPid = null;
  let signIn = null;
  let proxy = null;
  let driver = null;
  let watchdog = null;
  let before = null;
  let credentialsBefore = null;
  let started = false;
  const seen = new Map();
  const priorSetupFrames = [];
  const priorSetupConsole = [];

  /** Every process of this run: the host's and the runtime's trees, and anything naming the root. */
  const runProcesses = async () => {
    const all = await input.processes(TRACKED_PROCESSES);
    const roots = [
      hostPid,
      signIn?.child?.pid,
      signIn?.messages.find((message) => message.kind === "ready")?.pid,
    ].filter(Boolean);
    const root = layout.root.toLowerCase();
    for (const process of all)
      if (
        roots.includes(process.pid) ||
        process.commandLine?.toLowerCase().includes(root)
      )
        seen.set(process.pid, process);
    for (const pid of roots)
      for (const process of descendants(all, pid))
        seen.set(process.pid, process);
    for (const process of driver?.cutTree ?? []) seen.set(process.pid, process);
    return [...seen.values()];
  };
  /** Ends the run at once: the window, the runtime fixture and so the runtime's job. */
  const stopEverything = () => {
    for (const child of [host?.child, signIn?.child])
      try {
        child?.kill();
      } catch {
        // Already gone.
      }
  };

  try {
    const desktop = await input.session();
    summary.host = testHost.executable;
    summary.package = config.packageRoot;
    const preflight = await check(
      "preflight",
      "interactive desktop, test host, and no other Cadrumo window",
      async () => {
        const problems = [];
        if (!desktop.inputDesktop || desktop.sessionId === 0)
          problems.push(
            `session ${desktop.sessionId} has no interactive input desktop`,
          );
        const windows = (await input.processes(["cadrumo.exe"])).filter(
          (process) => !/\s--role\s/.test(process.commandLine ?? ""),
        );
        if (windows.length)
          problems.push(
            `another Cadrumo window runs (pid ${windows.map((process) => process.pid).join(", ")}); one window runs per user, so the test window would only activate it`,
          );
        return problems.length
          ? { verdict: FAIL, detail: problems.join("; ") }
          : {
              verdict: PASS,
              detail: `session ${desktop.sessionId}, host ${testHost.sha256.slice(0, 12)}`,
            };
      },
    );
    if (preflight.verdict !== PASS) return;

    mkdirSync(config.setupParent, { recursive: true });
    const volume = statfsSync(config.setupParent);
    summary.freeBytesBefore = Number(volume.bavail) * Number(volume.bsize);
    const space = await check(
      "setup-free-space",
      "the volume has at least 30 GiB free",
      async () => freeSpaceVerdict({ freeBytes: summary.freeBytesBefore }),
    );
    if (space.verdict !== PASS) return;
    for (const directory of [
      layout.storage,
      layout.local,
      layout.roaming,
      layout.temporary,
    ])
      mkdirSync(directory, { recursive: true });
    started = true;
    const gate = await check(
      "setup-host",
      "a clean storage root inside a throwaway root under the build's testing directory",
      async () =>
        setupHostVerdict({
          env: process.env,
          storageRoot: layout.storage,
          storageEntries: readdirSync(layout.storage),
          runDirectory: layout.root,
          testingRoot: buildPath("testing"),
        }),
    );
    if (gate.verdict !== PASS) return;

    before = fingerprint(realStorageRoots());
    summary.realStorageEntriesBefore = before.size;
    proxy = await new CountingProxy().start();
    const env = hostEnvironment(config).env;
    const runtimeEnv = { ...env, CADRUMO_PROXY_URL: proxy.url };
    credentialsBefore = probe(python, env, ["credentials"]);
    summary.peakScratchBytes = 0;
    watchdog = setInterval(() => {
      const bytes = treeBytes(layout.root);
      summary.peakScratchBytes = Math.max(summary.peakScratchBytes, bytes);
      if (bytes > SCRATCH_BUDGET_BYTES && !summary.budgetExceeded) {
        summary.budgetExceeded = bytes;
        driver?.abort(`the throwaway root reached ${bytes} bytes`);
        stopEverything();
      }
    }, 1000);

    const isolation = await check(
      "setup-isolation",
      "every Cadrumo location, the application data and temporary files resolve inside the root",
      async () => {
        const answer = probe(python, runtimeEnv, ["locations", layout.root]);
        evidence("setup-locations.json", answer);
        return answer.outside.length
          ? {
              verdict: FAIL,
              detail: `outside the root: ${answer.outside.join(", ")}`,
              data: answer,
            }
          : {
              verdict: PASS,
              detail: `${Object.keys(answer.resolved).length} locations inside ${layout.root}`,
            };
      },
    );
    if (isolation.verdict !== PASS) return;

    signIn = new SignInFixture({
      config,
      env: runtimeEnv,
      contract,
      results,
    });
    const fixture = await check(
      "sign-in-fixture",
      "canonical profile creation and explicitly owned packaged runtime",
      () => signIn.start(),
    );
    if (fixture.verdict !== PASS) return;

    const port = await freePort();
    const { env: hostEnv } = hostEnvironment(config, {
      [WORKSPACE_DEVTOOLS_PORT]: String(port),
      CADRUMO_PROXY_URL: proxy.url,
    });
    host = launch(testHost.executable, ["--gui"], {
      env: hostEnv,
      cwd: layout.root,
      out: resolve(config.results, "host-stdout.txt"),
      err: resolve(config.results, "host-stderr.txt"),
    });
    hostPid = host.child.pid;
    const tauri = JSON.parse(
      readFileSync(packagedHostPaths().configuration, "utf8"),
    );
    const window = tauri.app.windows[0];
    const scheme = window.useHttpsScheme ? "https" : "http";
    const captureSetupConnectionFailure = (prefix) => async (browser) => {
      const snapshots = [];
      for (const page of browser
        .contexts()
        .flatMap((context) => context.pages())) {
        const url = new URL(page.url());
        if (url.origin !== `${scheme}://tauri.localhost`) continue;
        const snapshot = { page: `${url.origin}${url.pathname}` };
        if (url.pathname.endsWith("/startup.html")) {
          snapshot.startup = await Promise.race([
            page.evaluate(() => ({
              phase: document.querySelector("main")?.dataset.phase ?? null,
              busy:
                document.querySelector("main")?.getAttribute("aria-busy") ??
                null,
              visibility: document.visibilityState,
              status:
                document.querySelector("#status")?.textContent?.slice(0, 300) ??
                null,
              failure:
                document
                  .querySelector("#failure")
                  ?.textContent?.slice(0, 300) ?? null,
            })),
            sleep(3000).then(() => ({ unavailable: true })),
          ]).catch(() => ({ unavailable: true }));
          await results.screenshot(page, prefix);
        }
        snapshots.push(snapshot);
      }
      evidence(`${prefix}-pages.json`, snapshots);
      const logRoot = resolve(layout.storage, contract.desktop_defaults.logs);
      evidence(`${prefix}-logs.json`, [
        results.logEvidence(
          `${prefix}-native.jsonl`,
          resolve(logRoot, "cadrumo-native.jsonl"),
        ),
        results.logEvidence(
          `${prefix}-startup.jsonl`,
          resolve(logRoot, "cadrumo-startup-outcomes.jsonl"),
        ),
      ]);
    };
    const launched = await check(
      "launch",
      "the window opens with the DevTools endpoint",
      async () => {
        const early = host.exit.then((done) => {
          throw new Error(`the host exited with ${done.code}`);
        });
        early.catch(() => undefined);
        const endpoint = await Promise.race([
          devtoolsEndpoint(port, 90000),
          early,
        ]);
        session = await connect({
          endpoint,
          shellOrigins: [`${scheme}://tauri.localhost`],
          documentObserver: observeProvisioning,
          onFailure: captureSetupConnectionFailure(
            "setup-initial-connection-failure",
          ),
          docsOrigin: docsOriginOf(window),
          ipcPrefix: `${scheme}://ipc.localhost/`,
          blockExternal: !config.allowBrowser,
        });
        return { verdict: PASS, detail: endpoint };
      },
    );
    if (launched.verdict !== PASS) return;
    // The host installs its sign-in state while startup assembles the workspace,
    // so nothing is asked of it before the workspace has loaded, as in the main suite.
    const workspace = await check(
      "setup-workspace-ready",
      "startup hands the window over to the workspace",
      async () => {
        try {
          await session.waitDocs(120000);
          return {
            verdict: PASS,
            detail: "the workspace's documentation frame loaded",
          };
        } catch (error) {
          const progress = await session
            .call("startup_status")
            .catch((failure) => ({ ok: false, error: String(failure) }));
          evidence("setup-startup-status.json", progress);
          await results
            .screenshot(session.page, "setup-00-startup")
            .catch(() => undefined);
          return {
            verdict: FAIL,
            detail: `${error.message}; startup reports ${JSON.stringify(progress).slice(0, 400)}`,
          };
        }
      },
    );
    if (workspace.verdict !== PASS) return;
    await session.page
      .locator('.sign-in[data-state="open"]')
      .waitFor({ state: "visible" });
    await session.page.locator(".sign-in > button[aria-label]").click();
    await session.page
      .locator('.setup-dialog[data-state="open"]')
      .waitFor({ state: "visible", timeout: 20000 });
    await check(
      "provisioning-1-startup",
      "signed-out startup defers the panel until sign-in is dismissed",
      async () => startupPanelVerdict(await startupObservation(session)),
    );
    await check(
      "provisioning-1-null-first",
      "an undecided first snapshot still leads to the startup panel",
      async () => firstNullSnapshotVerdict(await startupObservation(session)),
    );
    await check(
      "provisioning-1-elements",
      "each engine element has one status and its own action",
      async () => {
        const localAi = session.page.locator(
          '.setup-dialog [data-setup-element="local_ai"] > button',
        );
        if ((await localAi.getAttribute("aria-expanded")) !== "true")
          await localAi.click();
        const read = await session.call("desktop_setup_read");
        return panelRowsVerdict(
          read.value?.snapshot,
          await panelObservation(session),
        );
      },
    );
    await session.page.locator(".setup-dialog button[aria-label]").click();
    await session.page.locator(".profile-trigger").click();
    const chrome = JSON.parse(
      readFileSync(
        resolve(buildPath("desktop_frontend_generated"), "chrome-strings.json"),
        "utf8",
      ),
    );
    let words = chrome.en ?? chrome;
    const authenticated = await check(
      "canonical-sign-in",
      "real password form signs in to the throwaway profile",
      async () => {
        evidence(
          "setup-sign-in-menu.json",
          await session.shell(() => ({
            open:
              document
                .querySelector(".account-menu")
                ?.getAttribute("data-state") ?? null,
            items: [
              ...document.querySelectorAll(
                ".account-menu [data-slot=dropdown-menu-item]",
              ),
            ].map((node) => ({
              text: node.textContent.trim(),
              role: node.getAttribute("role"),
              disabled: node.hasAttribute("data-disabled"),
            })),
          })),
        );
        await session.page
          .locator(".account-menu")
          .getByRole("menuitem", {
            name: "Desktop Acceptance",
            exact: true,
          })
          .click();
        return signIn.signIn(session, input, hostPid);
      },
    );
    if (authenticated.verdict !== PASS) return;
    words =
      chrome[await session.shell(() => document.documentElement.lang)] ??
      chrome.en;
    await results.screenshot(session.page, "setup-01-signed-in");

    const restartAfterCrash = async (cut) => {
      const oldHost = host;
      const oldPid = hostPid;
      const oldSession = session;
      await runProcesses();
      const beforeCrash = await input.processes(TRACKED_PROCESSES);
      const tracked = [
        ...beforeCrash.filter((process) => process.pid === oldPid),
        ...descendants(beforeCrash, oldPid),
      ];
      const frames = await oldSession.frames();
      priorSetupFrames.push(...frames);
      priorSetupConsole.push(...oldSession.console);
      evidence("setup-before-crash-frames.json", frames);
      evidence(
        "setup-before-crash-ipc.json",
        await oldSession.shell(() => window.__s10.ipc),
      );
      oldSession.stopObservation();
      assert(oldHost.child.kill(), "the owned GUI must be interrupted");
      const stopped = await exited(oldHost.exit, 15000);
      assert(stopped, "the interrupted GUI must exit");
      await runProcesses();
      const afterCrash = await input.processes(TRACKED_PROCESSES);
      const crashTree = [...tracked];
      for (const process of tracked)
        crashTree.push(...descendants(afterCrash, process.pid));
      const waiting = probe(
        python,
        runtimeEnv,
        ["wait-exits"],
        [
          ...new Set(
            survivors(crashTree, afterCrash).map((process) => process.pid),
          ),
        ],
      );
      const left = survivors(
        crashTree,
        await input.processes(TRACKED_PROCESSES),
      );
      evidence("setup-crash-processes.json", {
        cut,
        oldPid,
        stopped,
        waiting,
        left,
      });
      assert.equal(
        waiting.length,
        0,
        "the crashed GUI's process handles must signal exit",
      );
      assert.equal(left.length, 0, "the crashed GUI must leave no owned child");
      await oldSession.browser.close().catch(() => undefined);

      const resumedPort = await freePort();
      const resumedEnvironment = hostEnvironment(config, {
        [WORKSPACE_DEVTOOLS_PORT]: String(resumedPort),
        CADRUMO_PROXY_URL: proxy.url,
      }).env;
      host = launch(testHost.executable, ["--gui"], {
        env: resumedEnvironment,
        cwd: layout.root,
        out: resolve(config.results, "host-resumed-stdout.txt"),
        err: resolve(config.results, "host-resumed-stderr.txt"),
      });
      hostPid = host.child.pid;
      const early = host.exit.then((done) => {
        throw new Error(`the relaunched host exited with ${done.code}`);
      });
      early.catch(() => undefined);
      const endpoint = await Promise.race([
        devtoolsEndpoint(resumedPort, 90000),
        early,
      ]);
      session = await connect({
        endpoint,
        shellOrigins: [`${scheme}://tauri.localhost`],
        documentObserver: observeProvisioning,
        onFailure: captureSetupConnectionFailure(
          "setup-relaunch-connection-failure",
        ),
        docsOrigin: docsOriginOf(window),
        ipcPrefix: `${scheme}://ipc.localhost/`,
        blockExternal: !config.allowBrowser,
      });
      await session.waitDocs(120000);
      const presence = await session.call("sign_in_status");
      assert.equal(presence.ok, true);
      if (presence.value.state === "absent") {
        await session.page.locator('.sign-in[data-state="open"]').waitFor({
          state: "visible",
          timeout: 30000,
        });
        const answer = await signIn.submit(
          session,
          signIn.secret,
          "crash-recovery",
        );
        assert.equal(answer.kind, "signed-in");
      }
      const ready = await session.call("sign_in_status");
      assert.equal(ready.ok, true);
      assert.equal(ready.value.state, "present");
      await session.page.locator(".sign-in").waitFor({ state: "hidden" });
      evidence("setup-relaunched-host.json", { oldPid, newPid: hostPid });
      return { session, oldPid, newPid: hostPid };
    };
    driver = new SetupDriver({
      session,
      input,
      signIn,
      layout,
      proxy,
      restartAfterCrash,
    });
    if (summary.budgetExceeded)
      driver.abort(
        `the throwaway root reached ${summary.budgetExceeded} bytes`,
      );
    await check(
      "provisioning-6-settings",
      "Settings has one provisioning section opening the same panel",
      () => runSettingsAcceptance(session),
    );
    await check(
      "setup-rows-before",
      "a clean root reads the browser as absent",
      () => driver.rowsBefore(),
    );
    await check(
      "provisioning-10-sede",
      "Sede without a browser offers setup and logs its refusal locally",
      () =>
        runSedeMissingAcceptance({
          session,
          driver,
          expectedSentence: words["desktop.browser.ended.component_not_ready"],
        }),
    );
    await check(
      "provisioning-9-failure",
      "a real setup failure has specific wording and exactly one local record",
      () =>
        runSetupFailureAcceptance({
          driver,
          expectedSentence: words["desktop.setup.failure.blocked_by_network"],
        }),
    );
    let model;
    await check(
      "provisioning-3-model-list",
      "local AI groups its program and catalog-derived custom model",
      async () => {
        model = await prepareSmallestModel({ session, driver });
        const custom = "cadrumo-acceptance-synthetic:local";
        await addCustomLocalModel({
          session,
          driver,
          lane: model.lane,
          model: custom,
        });
        await removeCustomLocalModel({
          session,
          driver,
          lane: model.lane,
          model: custom,
        });
        return {
          verdict: PASS,
          detail: `smallest catalog model ${model.model}`,
          data: model,
        };
      },
    );
    if (model) {
      await check(
        "provisioning-3-shared-component",
        "agent Ollama settings render the panel's Local AI component by test id",
        () =>
          assertLocalAiShared({
            session,
            driver,
            provider: model.provider,
            openAgentSettings: async () => {
              await session.showTab("agent");
              const button = session.page
                .locator(".pane-agent")
                .getByRole("button", {
                  name: words["desktop.agent.settings"],
                  exact: true,
                });
              if ((await button.getAttribute("aria-pressed")) !== "true")
                await button.click();
            },
          }),
      );
      await driver.openComponents();
      await check(
        "provisioning-4-5-concurrency-spinner",
        "browser and local AI transfer independently and drive the rail spinner",
        () =>
          runConcurrentSetup(driver, model, async (snapshot) => {
            await check(
              "provisioning-2-part-sizes",
              "each real plan part shows its own known size",
              () => assertPlanSizes(session, snapshot),
            );
            await check(
              "provisioning-3-program-model-steps",
              "Ollama and the selected model are separate plan steps",
              async () =>
                localAiPartsVerdict(
                  snapshot.runs.find((run) => run.item === "local_ai")?.review,
                  model.model,
                  await planPartsObservation(session, "local_ai"),
                ),
            );
          }),
      );
      await check(
        "provisioning-2-before-bytes",
        "no byte count appears before bytes arrive",
        () => assertPreByteProgress(session),
      );
    }
    await runSetupAcceptance({ driver, check, results });
    if (model) {
      await check(
        "provisioning-3-model-download",
        "the smallest model downloads through the local AI component",
        () => installSmallestModel({ driver, ...model }),
      );
      await check(
        "provisioning-7-remove-reinstall",
        "removal confirmation stays gone when the element is set up again",
        () => runRemovalAcceptance({ driver, model }),
      );
      await check(
        "provisioning-3-model-remove",
        "the downloaded model can be removed",
        () => removeSmallestModel({ driver, ...model }),
      );
    }
    await check(
      "csp-zero",
      "zero CSP violations during provisioning",
      async () =>
        cspVerdict(
          [...priorSetupFrames, ...(await session.frames())],
          [...priorSetupConsole, ...session.console].map((entry) => entry.text),
        ),
    );
    await results.screenshot(session.page, "setup-02-finished");
  } finally {
    clearInterval(watchdog);
    if (session) {
      try {
        evidence("playwright-console.json", session.console);
        evidence(
          "ipc-trace.json",
          await session.shell(() =>
            window.__s10.ipc.filter((entry) =>
              entry.cmd.startsWith("desktop_setup_"),
            ),
          ),
        );
      } catch {
        // A closed window keeps the Node-side evidence already written.
      }
    }
    if (proxy) {
      summary.wireDownstreamBytes = proxy.downstream;
      summary.wireUpstreamBytes = proxy.upstream;
      summary.tunnels = proxy.tunnels;
      summary.hosts = [...proxy.hosts].sort().join(", ");
    }
    if (started) {
      const tracked = await runProcesses().catch(() => []);
      if (host) {
        const done = await exited(host.exit, 1000);
        if (!done && hostPid) {
          await input.post(hostPid, "close").catch(() => undefined);
          if (!(await exited(host.exit, 15000))) host.child.kill();
        }
      }
      if (signIn)
        await check(
          "sign-in-fixture-cleanup",
          "test-owned runtime and exact-profile keychain entry are settled",
          () => signIn.stop(),
        );
      await proxy?.stop();
      await check(
        "setup-children-closed",
        "the window and every process it or its runtime started have ended",
        async () => {
          const left = survivors(
            [...tracked, ...(await runProcesses().catch(() => []))],
            await input.processes(TRACKED_PROCESSES),
          );
          const unique = [...new Map(left.map((p) => [p.pid, p])).values()];
          for (const process of unique)
            try {
              globalThis.process.kill(process.pid);
            } catch {
              // It ended between the listing and the kill.
            }
          return unique.length
            ? {
                verdict: FAIL,
                detail: `${unique.length} process(es) still ran and were ended: ${unique.map((p) => `${p.name} ${p.pid}`).join(", ")}`,
              }
            : {
                verdict: PASS,
                detail: `${new Set(tracked.map((p) => p.pid)).size} tracked processes, none left`,
              };
        },
      );
      const profileId = signIn?.messages.find(
        (message) => message.kind === "profile-ready",
      )?.profileId;
      await check(
        "setup-keychain-clean",
        "no keychain entry of this run remains",
        async () => {
          const key = ({ target, type, user }) => `${type}|${target}|${user}`;
          const known = new Set((credentialsBefore ?? []).map(key));
          const now = probe(python, hostEnvironment(config).env, [
            "credentials",
          ]);
          const created = now.filter((entry) => !known.has(key(entry)));
          const mine = created.filter(
            (entry) =>
              profileId &&
              `${entry.target} ${entry.user}`.toLowerCase().includes(profileId),
          );
          const remaining = mine.length
            ? probe(python, hostEnvironment(config).env, ["delete"], mine)
            : [];
          const others = created.filter((entry) => !mine.includes(entry));
          const data = {
            before: credentialsBefore?.length ?? null,
            after: now.length,
            deleted: mine.length - remaining.length,
            othersCreated: others.map(({ target, type }) => ({
              target,
              type,
            })),
          };
          if (remaining.length)
            return {
              verdict: FAIL,
              detail: `${remaining.length} entry(ies) of this profile could not be deleted`,
              data,
            };
          return {
            verdict: PASS,
            detail: `${now.length - created.length + others.length} Cadrumo entries before and after${mine.length ? `; deleted ${mine.length} of this profile` : ""}${others.length ? `; ${others.length} new entry(ies) name no profile of this run and were left` : ""}`,
            data,
          };
        },
      );
      const logCaptures = [
        ...captureGatedLogs({
          results,
          storage: layout.storage,
          defaults: contract.desktop_defaults,
          prefix: "setup-storage",
        }),
        ...captureAgentLogs({
          results,
          storage: layout.storage,
          prefix: "setup",
        }),
      ];
      try {
        evidence("setup-final-log-capture.json", logCaptures);
      } catch {
        // Keep cleanup and the original failing check authoritative.
      }
      await check(
        "setup-product-log",
        "the product wrote no ERROR, CRITICAL or gated WARNING that a fault test does not explain",
        async () =>
          productLogGate({
            results,
            storage: layout.storage,
            run: "setup",
            signIn,
          }),
      );
      await check(
        "setup-scratch-removed",
        "the throwaway root is removed",
        async () =>
          (await removeScratch(layout.root, config.setupParent))
            ? { verdict: PASS, detail: `${layout.root} is gone` }
            : { verdict: FAIL, detail: `${layout.root} still exists` },
      );
      const volume = statfsSync(config.setupParent);
      summary.freeBytesAfter = Number(volume.bavail) * Number(volume.bsize);
      if (before) {
        const after = fingerprint(realStorageRoots());
        summary.realStorageEntriesAfter = after.size;
        const changes = fingerprintChanges(before, after);
        const local = process.env.LOCALAPPDATA;
        const context = {
          roots: realStorageRoots(),
          marks: [layout.root, profileId],
          browserCache: local ? resolve(local, "ms-playwright") : null,
          runCommandLines: [...seen.values()].map(
            (tracked) => tracked.commandLine ?? "",
          ),
        };
        evidence("setup-real-storage-changes.json", changes);
        await check(
          "setup-real-storage-unchanged",
          "real storage, var/storage and the per-user browser and Cadrumo folders are unchanged",
          async () =>
            realStorageVerdict({
              guarded: changes.filter((change) =>
                guardedChange(change, context),
              ),
              observed: changes.filter(
                (change) => !guardedChange(change, context),
              ),
            }),
        );
      }
    }
    input.close();
    const counts = results.finish({
      startedAt,
      endedAt: new Date().toISOString(),
      summary,
    });
    console.log(`Results: ${config.results}\n${JSON.stringify(counts)}`);
  }
});
