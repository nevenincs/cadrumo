// One paged ledger list a view shows: its first page is read while the view
// is wanted, and each further page only when the person asks for more. The
// pages read so far stay on screen together; a failed page is said as
// failed, never as an empty list, and an answer to a read no longer asked is
// dropped. A new key, or a re-read, starts again from the first page.

import { useCallback, useEffect, useRef, useState } from "react";
import type {
  LedgerDefinitionId,
  LedgerPort,
  LedgerRequest,
  LedgerResult,
} from "../../shell/ledger";
import {
  readAnswer,
  readFailure,
  type LedgerReadFailure,
  type ReadAnswer,
} from "../../shell/ledgerWindow";
import { readAllPages, type ServedPage } from "../../shell/pageBatches";

/** The largest page a list serves, read in batches when every row is needed. */
export const PAGE_LIMIT_MAX = 500;

/** The row a paged definition serves. */
export type PageItem<D extends LedgerDefinitionId> =
  LedgerResult<D> extends ServedPage<infer Item> ? Item : never;

export type LedgerPages<Item, Page = unknown> = {
  /** The rows of every page read so far, in the order served; null before the first page answers. */
  items: readonly Item[] | null;
  /** The page answered last, for what a list says beside its rows; null before the first page answers. */
  page: Page | null;
  /** Whether a page is being read. */
  reading: boolean;
  /** Why the page asked for last could not be read, or null. */
  failure: LedgerReadFailure | null;
  /** Reads the next page; null when the last page read was the list's last. */
  more: (() => void) | null;
  /** Reads the list again from its first page. */
  reread(): void;
};

type Held<Item, Page> = {
  key: string;
  items: Item[] | null;
  page: Page | null;
  next: string | null;
  reading: boolean;
  failure: LedgerReadFailure | null;
};

/**
 * Reads `definition` with `request` one page at a time while `wanted`
 * holds. `key` names the request and the window's read it belongs to.
 */
export function useLedgerPages<D extends LedgerDefinitionId>(
  port: LedgerPort,
  definition: D,
  request: LedgerRequest<D> | null,
  key: string,
  wanted: boolean,
): LedgerPages<PageItem<D>, LedgerResult<D>> {
  type Item = PageItem<D>;
  const [held, setHeld] = useState<Held<Item, LedgerResult<D>> | null>(null);
  const [round, setRound] = useState(0);
  // The request is named by the key; its object is new on every render.
  const latest = useRef(request);
  useEffect(() => {
    latest.current = request;
  });
  const generation = useRef(0);
  const on = wanted && request !== null;

  const read = useCallback(
    (readKey: string, cursor: string | null) => {
      const payload = latest.current;
      if (payload === null) return;
      const mine = ++generation.current;
      // A re-read of the same list keeps the rows read so far on screen
      // until its first page answers, so a view open on one of them (and
      // what it says) is not taken down by the read.
      setHeld((before) => ({
        key: readKey,
        items: before?.key === readKey ? before.items : null,
        page: before?.key === readKey ? before.page : null,
        next: before?.key === readKey ? before.next : null,
        reading: true,
        failure: null,
      }));
      const asking = { ...payload, cursor } as LedgerRequest<D>;
      void (async () => {
        let page: ServedPage<Item> | null = null;
        let served: LedgerResult<D> | null = null;
        let failure: LedgerReadFailure | null = null;
        try {
          const answer = readAnswer(await port.submit(definition, asking));
          if (answer.kind === "answer") {
            served = answer.result;
            page = answer.result as unknown as ServedPage<Item>;
          } else failure = answer.failure;
        } catch (error) {
          failure = readFailure(error);
        }
        if (mine !== generation.current) return;
        setHeld((before) => {
          const kept =
            before?.key === readKey && cursor !== null
              ? (before.items ?? [])
              : [];
          return page === null
            ? {
                key: readKey,
                items: cursor === null ? null : kept,
                page: cursor === null ? null : (before?.page ?? null),
                next: cursor,
                reading: false,
                failure,
              }
            : {
                key: readKey,
                items: [...kept, ...page.items],
                page: served,
                next: page.next_cursor ?? null,
                reading: false,
                failure: null,
              };
        });
      })();
    },
    [port, definition],
  );

  useEffect(() => {
    if (!on) return;
    read(key, null);
    return () => {
      generation.current += 1;
    };
  }, [on, key, round, read]);

  const mine = on && held?.key === key ? held : null;
  const next = mine !== null && !mine.reading ? mine.next : null;
  const more = useCallback(() => {
    if (next !== null) read(key, next);
  }, [read, key, next]);
  const reread = useCallback(() => setRound((count) => count + 1), []);
  return {
    items: mine?.items ?? null,
    page: mine?.page ?? null,
    reading: on && (mine === null || mine.reading),
    failure: mine?.failure ?? null,
    more: next === null ? null : more,
    reread,
  };
}

export type AllPagesRead<Item> =
  | { kind: "reading" }
  | { kind: "ready"; items: readonly Item[] }
  | { kind: "failed"; failure: LedgerReadFailure };

/**
 * Reads every page of `definition` with `request` while `wanted` holds,
 * once per `key`, following the cursors through the shell's batch helper:
 * for a view that looks rows up or searches them, which a page alone
 * cannot answer. Null while it is not wanted.
 */
/** Every row of a paged ledger list, read in batches of the largest page
 * and following each cursor; never throws. A cursor served twice settles as
 * an invalid answer rather than reading forever. */
export async function readLedgerAllPages<D extends LedgerDefinitionId>(
  port: LedgerPort,
  definition: D,
  request: LedgerRequest<D>,
): Promise<ReadAnswer<PageItem<D>[]>> {
  type Item = PageItem<D>;
  const all = await readAllPages<Item, LedgerReadFailure>(async (cursor) => {
    try {
      const answer = readAnswer(
        await port.submit(definition, {
          ...request,
          limit: PAGE_LIMIT_MAX,
          cursor,
        } as LedgerRequest<D>),
      );
      return answer.kind === "answer"
        ? {
            kind: "answer",
            result: answer.result as unknown as ServedPage<Item>,
          }
        : { kind: "failed", failure: answer.failure };
    } catch (error) {
      return { kind: "failed", failure: readFailure(error) };
    }
  });
  if (all.kind === "read") return { kind: "answer", result: all.items };
  if (all.kind === "failed") return { kind: "failed", failure: all.failure };
  return {
    kind: "failed",
    failure: { kind: "failed", code: "invalid", reason: null },
  };
}

/** The most keys one keyed narrowing of a list names. */
export const KEYED_NARROWING_MAX = 64;

/** The request fields of `definition` that narrow its list to named keys. */
type NarrowingField<D extends LedgerDefinitionId> = {
  [Field in keyof LedgerRequest<D>]-?: NonNullable<
    LedgerRequest<D>[Field]
  > extends readonly string[]
    ? Field
    : never;
}[keyof LedgerRequest<D>];

/** The rows `definition` keeps under `keys`, read by key through its
 * `field` narrowing, as many keys at a time as one narrowing names; no key
 * reads nothing. Never throws, and the first slice that fails is the answer. */
export async function readLedgerKeyed<D extends LedgerDefinitionId>(
  port: LedgerPort,
  definition: D,
  request: LedgerRequest<D>,
  field: NarrowingField<D>,
  keys: readonly string[],
): Promise<ReadAnswer<PageItem<D>[]>> {
  type Item = PageItem<D>;
  const named = [...new Set(keys)];
  const rows: Item[] = [];
  for (let at = 0; at < named.length; at += KEYED_NARROWING_MAX) {
    try {
      const answer = readAnswer(
        await port.submit(definition, {
          ...request,
          [field]: named.slice(at, at + KEYED_NARROWING_MAX),
          limit: PAGE_LIMIT_MAX,
        } as LedgerRequest<D>),
      );
      if (answer.kind !== "answer")
        return { kind: "failed", failure: answer.failure };
      rows.push(...(answer.result as unknown as ServedPage<Item>).items);
    } catch (error) {
      return { kind: "failed", failure: readFailure(error) };
    }
  }
  return { kind: "answer", result: rows };
}

export function useLedgerAllPages<D extends LedgerDefinitionId>(
  port: LedgerPort,
  definition: D,
  request: LedgerRequest<D> | null,
  key: string,
  wanted: boolean,
): AllPagesRead<PageItem<D>> | null {
  type Item = PageItem<D>;
  const [state, setState] = useState<{
    key: string;
    read: AllPagesRead<Item>;
  } | null>(null);
  const latest = useRef(request);
  useEffect(() => {
    latest.current = request;
  });
  const on = wanted && request !== null;
  useEffect(() => {
    const payload = latest.current;
    if (!on || payload === null) return;
    let active = true;
    setState({ key, read: { kind: "reading" } });
    void (async () => {
      const all = await readLedgerAllPages(port, definition, payload);
      if (!active) return;
      setState({
        key,
        read:
          all.kind === "answer"
            ? { kind: "ready", items: all.result }
            : { kind: "failed", failure: all.failure },
      });
    })();
    return () => {
      active = false;
    };
  }, [port, definition, key, on]);
  if (!on) return null;
  return state?.key === key ? state.read : { kind: "reading" };
}
