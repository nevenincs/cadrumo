// One page of a fixture's rows as a paged operation serves it: at most the
// request's `limit` (50 when it names none) after its cursor, which in a
// fixture is the place the page before it stopped, and the cursor of the
// page after it, null after the last row.

import type { JsonObject, JsonValue } from "../shell/ledger";

export function fixturePage(
  rows: readonly JsonValue[],
  request: JsonObject,
): { items: JsonValue[]; next_cursor: string | null } {
  const at = typeof request.cursor === "string" ? Number(request.cursor) : 0;
  const end = at + (typeof request.limit === "number" ? request.limit : 50);
  return {
    items: rows.slice(at, end),
    next_cursor: end < rows.length ? String(end) : null,
  };
}
