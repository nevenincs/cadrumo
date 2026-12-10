// Builds the host for the packaged end-to-end test: the shipped sources with
// the `webview2-remote-debugging` and `native-automation` features. The former
// admits exactly one `--remote-debugging-port=<port>` in
// WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS.
// It has its own source snapshot and Cargo directory under the desktop testing
// directory, so it never replaces the image desktop-host-build declares for
// packaging, and it is never staged, packaged or distributed.
//
// `--served` builds a second such host whose shell is served by the desktop
// development server instead of embedded, for iterating on the shell against
// a real host. It has a directory of its own beside the first.
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  writeFileSync,
} from "node:fs";
import { delimiter, isAbsolute, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import {
  hostSnapshot,
  snapshotHostSources,
} from "../../scripts/backend-snapshot.mjs";
import { buildPath } from "../../scripts/build-paths.mjs";
import { contentBuild } from "../../scripts/content-build.mjs";
import {
  buildStamp,
  identity as readIdentity,
  profile,
  tauriConfig,
} from "../../scripts/configuration.mjs";
import { developmentServer } from "../../scripts/development-server.mjs";
import { frozenHostSelection } from "./frozen-host.mjs";

export const FEATURE = "webview2-remote-debugging";
export const AUTOMATION_FEATURE = "native-automation";
export const FEATURES = Object.freeze([FEATURE, AUTOMATION_FEATURE]);
const BINARY = "cadrumo";

/** The two test hosts: the shell embedded, or served by the development server. */
export const VARIANTS = Object.freeze({
  embedded: "packaged",
  served: "served",
});

/** The directories this test host owns, all inside the desktop testing directory. */
export function packagedHostPaths(variant = VARIANTS.embedded) {
  if (!Object.values(VARIANTS).includes(variant))
    throw new Error(`Unknown packaged test host: ${variant}`);
  const root = resolve(buildPath("desktop_testing"), variant);
  const snapshot = resolve(root, "host");
  return {
    root,
    snapshot,
    configuration: resolve(hostSnapshot(snapshot).crate, "tauri.conf.json"),
    cargo: resolve(root, "cargo"),
    icons: resolve(root, "icons"),
    record: resolve(root, "host.json"),
  };
}

/** The test host recorded by the last build, refused when it no longer matches. */
export function packagedHost(variant = VARIANTS.embedded) {
  const { record, cargo } = packagedHostPaths(variant);
  const value = JSON.parse(readFileSync(record, "utf8"));
  if (
    typeof value.executable !== "string" ||
    !isAbsolute(value.executable) ||
    !resolve(value.executable).startsWith(cargo) ||
    !Array.isArray(value.features) ||
    !FEATURES.every((feature) => value.features.includes(feature))
  )
    throw new Error(`The packaged test host record is invalid: ${record}`);
  if (sha256(value.executable) !== value.sha256)
    throw new Error("The packaged test host changed after it was recorded.");
  return value;
}

/**
 * The test host as the installed desktop image of a mirror of the staged
 * package, and that mirror's root. The desktop supervises its runtime only as
 * the installed image of the package it is pointed at, which the host in its
 * Cargo directory is not. The lane's own stager builds the mirror.
 */
export function installedHost(variant = VARIANTS.embedded) {
  const frozen = frozenHostSelection(variant);
  if (frozen) return frozen;
  const host = packagedHost(variant);
  const repository = fileURLToPath(new URL("../../../../", import.meta.url));
  const args = [
    "run",
    "--no-sync",
    "python",
    "-m",
    "dev.desktop_agent_live.stage_host",
  ];
  if (variant === VARIANTS.served) args.push("--served");
  const staged = spawnSync("uv", args, {
    cwd: repository,
    encoding: "utf8",
    windowsHide: true,
  });
  const line = (staged.stdout ?? "").trim().split(/\r?\n/).pop() ?? "";
  if (staged.status !== 0)
    throw new Error(
      `The test host package could not be staged: ${line || staged.stderr}`,
    );
  const { package: root, executable } = JSON.parse(line);
  return { ...host, executable, package: root };
}

function sha256(file) {
  return createHash("sha256").update(readFileSync(file)).digest("hex");
}

/** The desktop binary's fingerprint files in either Cargo layout: the flat
 * `.fingerprint/cadrumo-desktop-<hash>/` one, or the build-directory layout
 * `build/cadrumo-desktop/<hash>/fingerprint/` that newer Cargo writes. */
function desktopFingerprints(cargo, directory) {
  const files = [];
  const flat = resolve(cargo, directory, ".fingerprint");
  if (existsSync(flat))
    for (const entry of readdirSync(flat))
      if (entry.startsWith("cadrumo-desktop-"))
        files.push(resolve(flat, entry, `bin-${BINARY}.json`));
  const unit = resolve(cargo, directory, "build", "cadrumo-desktop");
  if (existsSync(unit))
    for (const entry of readdirSync(unit))
      files.push(resolve(unit, entry, "fingerprint", `bin-${BINARY}.json`));
  return files.filter((file) => existsSync(file));
}

/** The features Cargo compiled the desktop binary with, from its fingerprint. */
export function compiledFeatures(cargo, directory) {
  const files = desktopFingerprints(cargo, directory);
  if (files.length === 0)
    throw new Error(
      `No desktop build fingerprint was found under ${resolve(cargo, directory)}.`,
    );
  const found = new Set();
  for (const file of files) {
    const features = JSON.parse(
      JSON.parse(readFileSync(file, "utf8")).features,
    );
    found.add(JSON.stringify([...features].sort()));
  }
  return [...found].map((text) => JSON.parse(text));
}

/** The development server's shell address, which a served host loads. */
export function servedShell() {
  const { devPort } = developmentServer();
  return `http://127.0.0.1:${devPort}/`;
}

function build(variant) {
  const desktop = fileURLToPath(new URL("../../", import.meta.url));
  const paths = packagedHostPaths(variant);
  const selected = profile();
  const identity = readIdentity();
  const stamp = buildStamp(selected.debug, identity);
  const contract = process.env.CADRUMO_NATIVE_CONTRACT;
  if (!contract || !isAbsolute(contract))
    throw new Error(
      "Set CADRUMO_NATIVE_CONTRACT to the generated native contract.json.",
    );
  // Preserve unchanged source timestamps so Cargo can reuse its compiled inputs.
  const snapshot = snapshotHostSources(resolve(desktop, ".."), paths.snapshot, {
    incremental: true,
  });
  // tauri-build watches this directory even when no capabilities are declared; without
  // it Cargo reruns the build script and recompiles the host on every build.
  mkdirSync(resolve(snapshot.crate, "capabilities"), { recursive: true });
  const config = tauriConfig(
    JSON.parse(
      readFileSync(resolve(desktop, "src-tauri/tauri.conf.json.in"), "utf8"),
    ),
    { ...identity, version: stamp.displayVersion },
    {
      configDirectory: snapshot.crate,
      frontend: buildPath("desktop_frontend"),
      icons: paths.icons,
    },
  );
  // Test windows must not activate or close an operator's running desktop.
  config.identifier += ".desktop-tests";
  config.app.security.capabilities.push({
    identifier: "native-automation",
    windows: ["main", "startup"],
    permissions: ["wdio-webdriver:default"],
  });
  // Tauri reads a URL frontend as a remote shell; the host then admits that
  // origin as its shell and loads nothing embedded.
  if (variant === VARIANTS.served) config.build.frontendDist = servedShell();
  const configuration = JSON.stringify(config, null, 2);
  if (
    !existsSync(paths.configuration) ||
    readFileSync(paths.configuration, "utf8") !== configuration
  )
    writeFileSync(paths.configuration, configuration);
  const environment = {
    ...process.env,
    ...selected.environment,
    CARGO_TARGET_DIR: paths.cargo,
    CADRUMO_NATIVE_CONTRACT: contract,
    CADRUMO_DESKTOP_ICON: resolve(paths.icons, "icon.icns"),
    CADRUMO_CONTRACT_RS: resolve(contract, "../contract.rs"),
    CADRUMO_PROCESS_MANIFEST: resolve(
      contract,
      `../process-${selected.debug ? "development" : "release"}.manifest`,
    ),
    CADRUMO_ID_NAME: identity.name,
    CADRUMO_ID_APPLICATION_ID: identity.application_id,
    CADRUMO_ID_VERSION: identity.version,
    CADRUMO_ID_MANAGER_ID: identity.manager_id,
    CADRUMO_ID_MANAGER_NAME: identity.manager_name,
    ...stamp.environment,
  };
  environment.CARGO_BUILD_BUILD_DIR = environment.CARGO_TARGET_DIR;
  environment.CARGO_BUILD_TARGET_DIR = environment.CARGO_TARGET_DIR;
  if (process.env.CADRUMO_DESKTOP_RUST_BIN) {
    const key =
      Object.keys(environment).find((name) => name.toUpperCase() === "PATH") ??
      "PATH";
    environment[key] =
      process.env.CADRUMO_DESKTOP_RUST_BIN +
      delimiter +
      (environment[key] ?? "");
  }
  const cli = resolve(
    desktop,
    "frontend/node_modules/@tauri-apps/cli/tauri.js",
  );
  const run = (args) => {
    const result = spawnSync(process.execPath, [cli, ...args], {
      cwd: snapshot.project,
      env: environment,
      stdio: "inherit",
      windowsHide: true,
    });
    if (result.error) throw result.error;
    if (result.status !== 0) process.exit(result.status ?? 1);
  };
  // Regenerating identical icons would still touch the files Tauri's build script watches,
  // and recompile the host on every build; regenerate them only when their inputs change.
  const icon = resolve(desktop, "../../docs/_static/cadrumo-icon.svg");
  const tauriPackages = resolve(desktop, "frontend/node_modules/@tauri-apps");
  contentBuild(
    {
      inputs: [
        process.execPath,
        fileURLToPath(import.meta.url),
        icon,
        ...readdirSync(tauriPackages)
          .filter((name) => name === "cli" || name.startsWith("cli-"))
          .map((name) => resolve(tauriPackages, name)),
      ],
      outputs: [
        paths.icons,
        resolve(paths.icons, "icon.ico"),
        resolve(paths.icons, "icon.png"),
        resolve(paths.icons, "icon.icns"),
      ],
      record: resolve(paths.root, "icons-build.json"),
      identity: {
        node: process.version,
        platform: process.platform,
        arch: process.arch,
      },
    },
    () => run(["icon", icon, "--output", paths.icons]),
  );
  // `tauri build`, unlike a plain Cargo build, enables custom-protocol, so the
  // host is a packaged build: it serves the documentation from the package
  // and enforces the WebView2 environment check.
  run([
    "build",
    "--no-bundle",
    ...(selected.debug ? ["--debug"] : []),
    "--features",
    FEATURES.join(","),
    "--",
    "--locked",
  ]);
  const executable = resolve(
    paths.cargo,
    selected.directory,
    BINARY + (process.platform === "win32" ? ".exe" : ""),
  );
  // Cargo retains fingerprints for earlier feature combinations in this directory.
  const compiled = compiledFeatures(paths.cargo, selected.directory).filter(
    (features) => FEATURES.every((feature) => features.includes(feature)),
  );
  if (compiled.length !== 1)
    throw new Error(
      `The test host was not compiled unambiguously with ${FEATURES.join(", ")}: ${JSON.stringify(compiled)}`,
    );
  const record = {
    executable,
    variant,
    shell: variant === VARIANTS.served ? servedShell() : null,
    features: compiled[0],
    configuration: process.env.CADRUMO_BUILD_CONFIG,
    sha256: sha256(executable),
  };
  writeFileSync(paths.record, JSON.stringify(record, null, 2));
  console.log(
    `Packaged test host: ${executable}\n  features: ${record.features.join(", ")}\n  sha256: ${record.sha256}`,
  );
}

if (
  process.argv[1] &&
  resolve(process.argv[1]) === fileURLToPath(import.meta.url)
) {
  const options = process.argv.slice(2);
  if (options.some((option) => option !== "--served"))
    throw new Error("The packaged test host takes only --served.");
  build(options.includes("--served") ? VARIANTS.served : VARIANTS.embedded);
}
