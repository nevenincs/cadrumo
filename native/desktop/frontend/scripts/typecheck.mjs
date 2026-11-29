// The frontend's type check: the TypeScript compiler over tsconfig.json, with
// the @fixtures alias bound to the selected build's own window projections.
//
// The alias is bound through scripts/fixture-alias.mjs, to the directory the
// build-path manifest names, the same one Vite serves and the seed writes, and
// the check refuses to start unless it holds the seeded set rather than
// reporting every fixture import as a missing module.
//
// `--product` checks the product alone: the modules the product pages load and
// everything they import, with the project's options and no @fixtures alias,
// so it reads no window projection and a product import of one fails.
import { readFileSync } from "node:fs";
import { dirname, isAbsolute, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  ALIAS,
  compiler,
  formatDiagnostics,
  parseConfiguration,
  parseProject,
} from "./fixture-alias.mjs";

const frontend = fileURLToPath(new URL("..", import.meta.url));
/** The product build's pages, the input vite.config.ts builds for the product. */
export const PRODUCT_PAGES = ["index.html", "startup.html"];
const SCRIPT_TAG = /<script\b([^>]*)>/g;
const MODULE_TYPE = /\btype\s*=\s*["']module["']/;
const ROOT_SOURCE = /\bsrc\s*=\s*["']\/([^"']+)["']/;

function inside(file, directory) {
  const member = relative(directory, file);
  return Boolean(member) && !member.startsWith("..") && !isAbsolute(member);
}

/** The module scripts the product pages under `root` load, as absolute paths. */
export function productEntries(root = frontend, pages = PRODUCT_PAGES) {
  return pages.flatMap((page) => {
    const html = readFileSync(resolve(root, page), "utf8");
    // Attribute order is free: a module script is any tag carrying both attributes.
    const entries = [...html.matchAll(SCRIPT_TAG)]
      .map((tag) => tag[1])
      .filter((attributes) => MODULE_TYPE.test(attributes))
      .map((attributes) => ROOT_SOURCE.exec(attributes)?.[1])
      .filter(Boolean)
      .map((source) => resolve(root, ...source.split("/")));
    if (!entries.length) throw new Error(`${page} loads no module script`);
    return entries;
  });
}

/**
 * Parse a project for the product check: the project's options without the
 * @fixtures alias, and as roots the product pages' modules and the declaration
 * files of the product sources (`src` outside `src/dev`).
 */
export function parseProductProject({
  project = resolve(frontend, "tsconfig.json"),
  ts = compiler(),
  pages = PRODUCT_PAGES,
} = {}) {
  const parsed = parseConfiguration({ project, ts });
  const root = dirname(project);
  const source = resolve(root, "src");
  const development = resolve(source, "dev");
  const declarations = parsed.fileNames.filter(
    (file) =>
      file.endsWith(".d.ts") &&
      inside(resolve(file), source) &&
      !inside(resolve(file), development),
  );
  const paths = { ...parsed.options.paths };
  delete paths[ALIAS];
  parsed.options.paths = paths;
  parsed.fileNames = [...productEntries(root, pages), ...declarations];
  return parsed;
}

/** Type check a project as `tsc --noEmit` does and return its diagnostics. */
export function typecheck(options = {}) {
  const ts = options.ts ?? compiler();
  const parsed = options.product
    ? parseProductProject({ ...options, ts })
    : parseProject({ ...options, ts });
  const program = ts.createProgram({
    rootNames: parsed.fileNames,
    options: { ...parsed.options, noEmit: true },
    projectReferences: parsed.projectReferences,
    configFileParsingDiagnostics: ts.getConfigFileParsingDiagnostics(parsed),
  });
  return { ts, program, diagnostics: ts.getPreEmitDiagnostics(program) };
}

if (
  process.argv[1] &&
  resolve(process.argv[1]) === fileURLToPath(import.meta.url)
) {
  try {
    const options = process.argv.slice(2);
    if (options.some((option) => option !== "--product"))
      throw new Error(`Unknown type check options: ${options.join(" ")}`);
    const { ts, diagnostics } = typecheck({
      product: options.includes("--product"),
    });
    if (diagnostics.length) {
      process.stderr.write(formatDiagnostics(ts, diagnostics));
      process.stderr.write(
        `${ts.sys.newLine}Found ${diagnostics.length} type check diagnostics.${ts.sys.newLine}`,
      );
      process.exitCode = 1;
    }
  } catch (error) {
    process.stderr.write(`${error.message}\n`);
    process.exitCode = 1;
  }
}
