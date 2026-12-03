import { buildPath } from "../scripts/build-paths.mjs";
import { registerGeneratedInputs } from "./dev/generated-inputs.ts";
import { writeAliasProject } from "./scripts/fixture-alias.mjs";
import {
  testRunDirectory,
  reserveTestRunPorts,
} from "./scripts/test-run-directory.mjs";
import { defineConfig } from "@playwright/test";
import { resolve } from "node:path";

const results = testRunDirectory(buildPath("desktop_results"));
const { previewPort, scenariosPort, hotPort } = await reserveTestRunPorts(
  buildPath("desktop_results"),
);
const preview = `http://127.0.0.1:${previewPort}`;
const scenarios = `http://127.0.0.1:${scenariosPort}`;
const hot = `http://127.0.0.1:${hotPort}`;
const viewport = { width: 1440, height: 1050 };
const run = process.env.CADRUMO_DESKTOP_TEST_RUN!;
// The specs import the window projections through @fixtures. tsconfig.json can
// only list candidate build trees, so the specs resolve the alias through a
// project file bound to this build's own projections, in this build's tree.
const tsconfig = writeAliasProject(
  resolve(buildPath("desktop_testing"), "playwright-tsconfig.json"),
);
// A spec that imports a product module loads it in the runner itself, which
// knows nothing of the build's virtual modules; this resolves them in every
// process that loads this file, as the production build does.
registerGeneratedInputs(buildPath("desktop_frontend_generated"));
// The record `--last-failed` reads sits beside the runs, not in one of them.
process.env.PLAYWRIGHT_LAST_RUN_OUTPUT_FILE = resolve(
  buildPath("desktop_results"),
  "last-run.json",
);

// Three projects, three servers, none of them the display `just dev` serves.
// A test never reuses a running server and never meets the developer's: each
// has a port of its own and a run that finds it taken fails.
//
// `product` drives the production build through `vite preview`, with no host
// or with a faked Tauri transport. `scenarios` drives the scenario host and
// the documentation fixture, which exist only in the development entry, as a
// build of it (`--mode scenarios`) served by `vite preview`: nothing watches
// the source tree, so a file saved while the tests run cannot reload a page
// in the middle of one. `hot-reload` is the one spec that needs Vite's own
// client, so it alone runs on a development server.
export default defineConfig({
  testDir: "./tests",
  tsconfig,
  // Playwright empties this directory when a run starts, so it is the run's
  // own, under `runs/` of the build's test results: a concurrent run keeps
  // its traces, and the benchmark, the catalogue screenshots and the
  // packaged run keep theirs beside it.
  outputDir: resolve(results, "browser"),
  reporter: [
    ["list"],
    ["json", { outputFile: resolve(results, "results.json") }],
  ],
  use: { viewport, trace: "retain-on-failure" },
  projects: [
    {
      name: "product",
      testIgnore: /(scenarios|hot-reload)\//,
      use: { baseURL: preview },
    },
    {
      name: "scenarios",
      testMatch: /scenarios\/.*\.spec\.ts/,
      use: { baseURL: scenarios },
    },
    {
      name: "hot-reload",
      testMatch: /hot-reload\/.*\.spec\.ts/,
      use: { baseURL: hot },
    },
  ],
  webServer: [
    {
      name: "product",
      // Built by the run that tests it, so the product project and the
      // bundle check never read a stale build.
      command: "node scripts/test-server.mjs product",
      wait: { stdout: new RegExp(`^CADRUMO_TEST_READY ${run} product$`, "m") },
      timeout: 120_000,
    },
    {
      name: "scenarios",
      // Built by the run that tests it, into the testing directory beside
      // the benchmark's, never the product's.
      command: "node scripts/test-server.mjs scenarios",
      wait: {
        stdout: new RegExp(`^CADRUMO_TEST_READY ${run} scenarios$`, "m"),
      },
      timeout: 120_000,
    },
    {
      name: "hot-reload",
      command: "node scripts/test-server.mjs hot",
      wait: { stdout: new RegExp(`^CADRUMO_TEST_READY ${run} hot$`, "m") },
      timeout: 120_000,
    },
  ],
});
