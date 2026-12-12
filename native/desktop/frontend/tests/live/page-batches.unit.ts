import assert from "node:assert/strict";
import test from "node:test";
import { readAllPages, type PageAnswer } from "../../src/shell/pageBatches.ts";

type Row = { id: number };
type Served = { items: Row[]; next_cursor: string | null };

function pagedStore(rows: Row[], size: number) {
  const asked: (string | null)[] = [];
  const fetch = async (
    cursor: string | null,
  ): Promise<PageAnswer<Served, string>> => {
    asked.push(cursor);
    const start = cursor === null ? 0 : Number(cursor);
    const end = start + size;
    return {
      kind: "answer",
      result: {
        items: rows.slice(start, end),
        next_cursor: end < rows.length ? String(end) : null,
      },
    };
  };
  return { asked, fetch };
}

test("every row is read once, in order, by following each next cursor", async () => {
  const rows = Array.from({ length: 7 }, (_, id) => ({ id }));
  const store = pagedStore(rows, 3);
  const all = await readAllPages(store.fetch);
  assert.deepEqual(all, { kind: "read", items: rows });
  assert.deepEqual(store.asked, [null, "3", "6"]);
});

test("an empty listing is read as no rows after one page", async () => {
  const store = pagedStore([], 3);
  assert.deepEqual(await readAllPages(store.fetch), {
    kind: "read",
    items: [],
  });
  assert.deepEqual(store.asked, [null]);
});

test("a failed page stops the reading with its failure", async () => {
  const rows = Array.from({ length: 5 }, (_, id) => ({ id }));
  const store = pagedStore(rows, 2);
  let calls = 0;
  const all = await readAllPages<Row, string>(async (cursor) => {
    calls += 1;
    return calls === 2
      ? { kind: "failed", failure: "unavailable" }
      : store.fetch(cursor);
  });
  assert.deepEqual(all, { kind: "failed", failure: "unavailable" });
  assert.equal(calls, 2);
});

test("a cursor served twice stops the reading instead of looping", async () => {
  let calls = 0;
  const all = await readAllPages<Row, string>(async () => {
    calls += 1;
    return { kind: "answer", result: { items: [], next_cursor: "same" } };
  });
  assert.deepEqual(all, { kind: "repeated" });
  assert.equal(calls, 2);
});
