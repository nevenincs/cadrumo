import assert from "node:assert/strict";
import test from "node:test";
import {
  endBusy,
  writeEndLine,
} from "../../src/components/modelo/dialogs/writeEnd.ts";

type Notice =
  | { kind: "busy"; write: string }
  | { kind: "published"; url: string }
  | { kind: "not_sent"; write: string };

test("the busy notice of the write that ended goes", () => {
  const busy: Notice = { kind: "busy", write: "google" };
  assert.equal(endBusy(busy, "google"), null);
});

test("an outcome already shown, or another write's busy notice, stays", () => {
  const shown: Notice = { kind: "published", url: "https://example.test/" };
  assert.equal(endBusy(shown, "google"), shown);
  const other: Notice = { kind: "busy", write: "export" };
  assert.equal(endBusy(other, "google"), other);
  const notSent: Notice = { kind: "not_sent", write: "google" };
  assert.equal(endBusy(notSent, "google"), notSent);
  assert.equal(endBusy<Notice>(null, "google"), null);
});

test("the log line names the end by kind and closed code only", () => {
  assert.equal(
    writeEndLine("google", null),
    "modelo write google: no outcome for this view",
  );
  assert.equal(
    writeEndLine("google", { kind: "settled", result: { secret: "x" } }),
    "modelo write google: settled",
  );
  assert.equal(
    writeEndLine("google", {
      kind: "refused",
      operationId: "a".repeat(64),
      reason: "operation_denied",
      words: "A served sentence with a value 1234",
      step: null,
      detail: null,
    }),
    "modelo write google: refused (operation_denied)",
  );
  assert.equal(
    writeEndLine("google", { kind: "not_sent", code: "not_signed_in" }),
    "modelo write google: not_sent (not_signed_in)",
  );
  assert.equal(
    writeEndLine("google", { kind: "unknown", operationId: null }),
    "modelo write google: unknown (unseen)",
  );
});
