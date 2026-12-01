// Regenerates one desktop host module's wire types from the JSON schema of the
// host's own types, through scripts/host_contract.py, and formats what it
// writes as the frontend's formatter does. `--module` names the host module.
// `--check` writes nothing: it fails when the module's generated file, or the
// file `--target` names, differs from fresh output. It refuses, writing and
// comparing nothing, when the formatted module would be longer than the
// module bound the producer reports.
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import { format, resolveConfig } from "prettier";
import { refuseOversizedModules } from "./generated-module-bound.mjs";
import { producerEnvironment } from "./producer-environment.mjs";

const { values } = parseArgs({
  options: {
    module: { type: "string" },
    check: { type: "boolean", default: false },
    target: { type: "string" },
  },
});
if (!values.module) throw new Error("Name the host module with --module.");

const frontend = fileURLToPath(new URL("..", import.meta.url));
const repository = resolve(frontend, "../../..");
const producer = resolve(frontend, "scripts/host_contract.py");

const run = spawnSync(
  "uv",
  ["run", "--no-sync", "python", "-B", producer, values.module],
  {
    cwd: repository,
    env: producerEnvironment(repository),
    encoding: "utf8",
    maxBuffer: 16 * 1024 * 1024,
    windowsHide: true,
    stdio: ["ignore", "pipe", "inherit"],
  },
);
if (run.error) throw run.error;
if ((run.status ?? 1) !== 0) process.exit(run.status ?? 1);

const { bound, target, module } = JSON.parse(run.stdout);
const named = values.target ?? target;
const contract = values.target
  ? resolve(values.target)
  : resolve(frontend, target);
const options = (await resolveConfig(contract)) ?? {};
const fresh = await format(module, { ...options, filepath: contract });
refuseOversizedModules(
  [[basename(contract), fresh]],
  bound,
  "split what scripts/host_contract.py emits",
);

if (values.check) {
  const stored = existsSync(contract)
    ? readFileSync(contract, "utf8").replaceAll("\r\n", "\n")
    : "";
  if (stored !== fresh) {
    console.error(
      `${named} is stale; run node scripts/host-contract.mjs --module ${values.module}`,
    );
    process.exit(1);
  }
  process.exit(0);
}

writeFileSync(contract, fresh);
console.log(`wrote ${named}`);
