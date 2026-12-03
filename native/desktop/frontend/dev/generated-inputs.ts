import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { chromeCatalogueModule } from "./chrome-catalogue.ts";

/** The generated chrome catalogue the shell's strings are built from. */
export const CHROME_FILE = "chrome-strings.json";

/** The shell's generated inputs, by the names the shell imports them under.
 * They are outputs of the build directory in use, so one build's are never
 * another's and nothing generated is written into the source tree. */
export const GENERATED_INPUTS: Readonly<Record<string, string>> = {
  "virtual:operational-settings": "operational-settings.ts",
  "virtual:desktop-strings": CHROME_FILE,
  "virtual:desktop-palette.css": "palette.css",
  "virtual:desktop-provider-icons": "provider-icons.json",
  "virtual:desktop-navigation": "navigation.json",
};

/** The generated file behind `id` in `generated`, refused when it has not
 * been generated; `undefined` when `id` names no generated input. */
export function generatedInputFile(
  id: string,
  generated: string,
): string | undefined {
  const name = GENERATED_INPUTS[id];
  if (name === undefined) return undefined;
  const file = resolve(generated, name);
  if (!existsSync(file))
    throw new Error(
      `${name} has not been generated in ${generated}. Build the desktop-frontend-generated target, or run just dev.`,
    );
  return file;
}

/** The module the production build serves for the chrome catalogue `file`. */
export function chromeStringsModule(file: string): string {
  return chromeCatalogueModule(JSON.parse(readFileSync(file, "utf8")));
}

const BUILT = "cadrumo-generated:";

/**
 * Resolve the shell's generated inputs for modules Node itself loads, as the
 * test runner loads the product modules a spec imports: the chrome catalogue
 * as the production build serves it, a generated JSON document as its
 * default export, a generated stylesheet as nothing, and a generated script
 * as its own file.
 */
export function registerGeneratedInputs(generated: string): void {
  registerHooks({
    resolve(specifier, context, nextResolve) {
      const file = generatedInputFile(specifier, generated);
      if (file === undefined) return nextResolve(specifier, context);
      if (file.endsWith(".ts"))
        return { url: pathToFileURL(file).href, shortCircuit: true };
      return {
        url: `${BUILT}${specifier}`,
        format: "module",
        shortCircuit: true,
      };
    },
    load(url, context, nextLoad) {
      if (!url.startsWith(BUILT)) return nextLoad(url, context);
      const specifier = url.slice(BUILT.length);
      const file = generatedInputFile(specifier, generated)!;
      const source =
        specifier === "virtual:desktop-strings"
          ? chromeStringsModule(file)
          : file.endsWith(".json")
            ? `export default ${readFileSync(file, "utf8")};`
            : "";
      return { format: "module", source, shortCircuit: true };
    },
  });
}
