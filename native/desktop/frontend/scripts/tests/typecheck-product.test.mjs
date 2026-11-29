// The product type check over the real frontend project. It needs no build
// tree: it binds no window projection and reads none.
import assert from "node:assert/strict";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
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

// The product branch of vite.config.ts's input map: the pages the product build bundles.
function viteProductPages() {
  const config = readFileSync(resolve(frontend, "vite.config.ts"), "utf8");
  const map =
    /const input\b[^=]*=\s*scenarios\s*\?\s*\{[^}]*\}\s*:\s*\{([^}]*)\}/.exec(
      config,
    );
  assert.ok(map, "vite.config.ts has no product input map");
  return [...map[1].matchAll(/resolve\(root,\s*"([^"]+)"\)/g)].map(
    (match) => match[1],
  );
}

test("the product check covers exactly the pages Vite builds for the product", () => {
  assert.deepEqual([...viteProductPages()].sort(), [...PRODUCT_PAGES].sort());
  assert.deepEqual(productEntries().map(member), [
    "src/main.tsx",
    "src/startup.ts",
  ]);
});

test("a module script is found whatever the order of its attributes", (t) => {
  // Scratch belongs to the checkout's .tmp: this test runs without a build tree.
  const scratch = resolve(frontend, "..", "..", "..", ".tmp");
  mkdirSync(scratch, { recursive: true });
  const root = mkdtempSync(resolve(scratch, "product-pages-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  writeFileSync(
    resolve(root, "page.html"),
    '<script src="/src/a.ts" type="module"></script>\n' +
      "<script type='module' src='/src/b.ts'></script>\n" +
      '<script src="/src/classic.js"></script>\n',
  );
  assert.deepEqual(
    productEntries(root, ["page.html"]).map((file) =>
      relative(root, file).split(sep).join("/"),
    ),
    ["src/a.ts", "src/b.ts"],
  );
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
