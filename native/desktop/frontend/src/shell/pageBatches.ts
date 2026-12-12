// Reads every row of a paged operation by following its cursors in batches.
// A paged read never serves every row at once; a caller that needs them all,
// such as an export, reads page after page until the operation answers with
// no `next_cursor`. `fetch` reads one page from the cursor it is given (null
// for the first page) and is the caller's own call, so the request, its
// `limit` and how a failure reads stay with the caller. A view shows one page
// and asks for the next on demand; it does not use this.

/** What a paged result serves: its rows and the cursor of the page after it. */
export type ServedPage<Item> = {
  items: readonly Item[];
  next_cursor?: string | null;
};

/** One page as the caller read it, or why it could not be read. */
export type PageAnswer<Page, Failure> =
  { kind: "answer"; result: Page } | { kind: "failed"; failure: Failure };

/** Every row read, or the failure that stopped the reading. */
export type AllPages<Item, Failure> =
  | { kind: "read"; items: Item[] }
  | { kind: "failed"; failure: Failure }
  | { kind: "repeated" };

/** Reads page after page until one names no next cursor. A page that names a
 * cursor an earlier page named stops the reading as `repeated`, since
 * following it would never end. */
export async function readAllPages<Item, Failure>(
  fetch: (
    cursor: string | null,
  ) => Promise<PageAnswer<ServedPage<Item>, Failure>>,
): Promise<AllPages<Item, Failure>> {
  const items: Item[] = [];
  const seen = new Set<string>();
  let cursor: string | null = null;
  for (;;) {
    const answer = await fetch(cursor);
    if (answer.kind === "failed")
      return { kind: "failed", failure: answer.failure };
    items.push(...answer.result.items);
    const next = answer.result.next_cursor ?? null;
    if (next === null) return { kind: "read", items };
    if (seen.has(next)) return { kind: "repeated" };
    seen.add(next);
    cursor = next;
  }
}
