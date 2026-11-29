// The product type check over the real frontend project. It needs no build
// tree: it binds no window projection and reads none.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { relative, resolve, sep } from "node:path";
import test from "node:test";
import { ALIAS } from "../fixture-alias.mjs";
import {
  PRODUCT_PAGES,
  parseProductProject,
  productEntries,
} from "../typecheck.mjs";

const frontend = resolve(import.meta.dirname, "..", "..");
// The development trees the product build's boundary refuses (dev/product-boundary.ts).
const DEVELOPMENT = [
  /^src\/dev\//,
  /^dev\//,
  /^\.storybook\//,
  /\.stories\.[jt]sx?$/,
];

function member(file) {
  return relative(frontend, resolve(file)).split(sep).join("/");
}

test("the product pages are the input Vite builds for the product", () => {
  const config = readFileSync(resolve(frontend, "vite.config.ts"), "utf8");
  for (const page of PRODUCT_PAGES) {
    const name = page.replace(/\.html$/, "");
    assert.ok(
      config.includes(`${name}: resolve(root, "${page}")`),
      `vite.config.ts builds no product page ${page}`,
    );
  }
  assert.deepEqual(productEntries().map(member), [
    "src/main.tsx",
    "src/startup.ts",
  ]);
});

test("the product check is rooted in the product pages' modules without the @fixtures alias", () => {
  const parsed = parseProductProject();
  const roots = parsed.fileNames.map(member);
  assert.deepEqual(roots.slice(0, 2), ["src/main.tsx", "src/startup.ts"]);
  for (const root of roots.slice(2)) {
    assert.ok(root.endsWith(".d.ts") && root.startsWith("src/"), root);
    assert.ok(!DEVELOPMENT.some((pattern) => pattern.test(root)), root);
  }
  assert.equal(parsed.options.paths[ALIAS], undefined);
  assert.deepEqual(parsed.options.paths["@/*"], ["./src/*"]);
});
