import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, test } from "node:test";

import { compiledFeatures } from "./host.mjs";

function fingerprint(directory, features) {
  mkdirSync(directory, { recursive: true });
  writeFileSync(
    join(directory, "bin-cadrumo.json"),
    JSON.stringify({ features: JSON.stringify(features) }),
  );
}

describe("the test host's compiled features", () => {
  test("are read from the flat fingerprint layout", () => {
    const cargo = mkdtempSync(join(tmpdir(), "compiled-features-"));
    try {
      fingerprint(join(cargo, "release", ".fingerprint", "cadrumo-desktop-1"), [
        "native-automation",
        "webview2-remote-debugging",
      ]);
      fingerprint(join(cargo, "release", ".fingerprint", "other-crate-2"), [
        "unrelated",
      ]);
      assert.deepEqual(compiledFeatures(cargo, "release"), [
        ["native-automation", "webview2-remote-debugging"],
      ]);
    } finally {
      rmSync(cargo, { recursive: true, force: true });
    }
  });

  test("are read from the build-directory layout", () => {
    const cargo = mkdtempSync(join(tmpdir(), "compiled-features-"));
    try {
      fingerprint(
        join(cargo, "release", "build", "cadrumo-desktop", "a1", "fingerprint"),
        ["webview2-remote-debugging", "native-automation"],
      );
      fingerprint(
        join(cargo, "release", "build", "cadrumo-desktop", "b2", "fingerprint"),
        [],
      );
      assert.deepEqual(
        compiledFeatures(cargo, "release").sort((a, b) => a.length - b.length),
        [[], ["native-automation", "webview2-remote-debugging"]],
      );
    } finally {
      rmSync(cargo, { recursive: true, force: true });
    }
  });

  test("are refused when no fingerprint exists", () => {
    const cargo = mkdtempSync(join(tmpdir(), "compiled-features-"));
    try {
      mkdirSync(join(cargo, "release"), { recursive: true });
      assert.throws(
        () => compiledFeatures(cargo, "release"),
        /No desktop build fingerprint/,
      );
    } finally {
      rmSync(cargo, { recursive: true, force: true });
    }
  });
});
