import { useCallback, useEffect, useMemo, useRef, useState } from "react";

/** The areas of a person's AEAT data the window shows, by the name the host
 * serves them under. */
export type AeatSyncAreaId =
  | "census"
  | "filed"
  | "expedientes"
  | "notifications"
  | "vat"
  | "borrador"
  | "identity";

/** The order the overview draws the areas in. */
export const AEAT_SYNC_AREAS: readonly AeatSyncAreaId[] = [
  "census",
  "filed",
  "expedientes",
  "notifications",
  "vat",
  "borrador",
  "identity",
];

/** How current an area is, as the host judged it: it keeps the staleness
 * horizons, the window only words the answer. */
export type AeatSyncState =
  | "never_brought"
  | "current"
  | "possibly_stale"
  | "unavailable"
  | "capture_refused";

/** How the last try at an area ended. `not_available` is a read the
 * backend served as not offered now, so nothing was asked of AEAT;
 * `partial` kept something while another part of the read failed. */
export type AeatSyncOutcome =
  | "brought"
  | "partial"
  | "nothing_found"
  | "failed"
  | "not_available"
  | "unknown";

/** A number the host serves beside an area. */
export type AeatSyncCountKind =
  | "unread_notifications"
  | "filed_matched"
  | "filed_aeat_only"
  | "filed_local_only"
  | "filed_differing"
  | "expediente_declarations"
  | "borrador_refused";

export type AeatSyncArea = {
  area: AeatSyncAreaId;
  state: AeatSyncState;
  /** An ISO instant: when the area was last brought; null if never. */
  captured_at: string | null;
  last_attempt: { at: string; outcome: AeatSyncOutcome } | null;
  counts: { kind: AeatSyncCountKind; value: number }[];
  /** `bring` areas are updated from AEAT; `import` ones, from a file. */
  update: "bring" | "import";
};

export type AeatSyncStatus = {
  profile_id: string;
  areas: AeatSyncArea[];
  /** The filing years a Borrador import offers, latest first, as the host
   * chose them. */
  borrador_years: number[];
  /** The official Renta page the person gets the draft from themselves, as
   * the host serves it; null where it serves none. */
  borrador_page: string | null;
};

/** The areas an update reads from AEAT; Borrador 100 is only imported from a
 * file, and the host refuses it in a start. */
export type AeatSyncBringArea = Exclude<AeatSyncAreaId, "borrador">;

/** What the window asks the host to bring: the areas the person chose for
 * an update from AEAT, or one area for its own update. Without `filed` the
 * filed declarations read every year and modelo AEAT lists; with it, only
 * the years and modelos named by the keys the scope served them under. */
export type AeatSyncStart = {
  areas: AeatSyncBringArea[];
  filed?: { years: string[]; forms: string[] };
};

/** What the person may choose before an update, as the host serves it: the
 * areas an update reads, and the years and modelos of filed declarations,
 * each under a key the host minted. The window computes none of them. */
export type AeatSyncScope = {
  areas: AeatSyncBringArea[];
  filed: {
    years: { key: string; year: number }[];
    forms: { key: string; form: string }[];
  };
};

export type AeatSyncPort = {
  /** What was brought and when, from the profile's own records; it reaches
   * no network. */
  status(language: string): Promise<AeatSyncStatus>;
  /** Calls `changed` whenever what status serves may have changed. */
  observe(changed: () => void): Promise<() => void>;
  /** Asks the host to bring the areas for `profile`, the `profile_id` the
   * status served. A rejection is read by `aeatSyncFailure`; after
   * `unknown` it is not retried. */
  start(profile: string, request: AeatSyncStart): Promise<void>;
  /** What the person may choose before an update; it reaches no network. */
  scope(profile: string): Promise<AeatSyncScope>;
  /** Asks the host to bring the whole filed history, the VAT balance and
   * the notifications in one step, which cannot be stopped once started.
   * Refused while an update goes on. */
  startWholeHistory(profile: string): Promise<void>;
};

export type AeatSyncFailure =
  "unavailable" | "not_signed_in" | "refused" | "unknown";

/** A rejected call's `{ code }` as the failure the window words. */
export function aeatSyncFailure(error: unknown): AeatSyncFailure {
  const code = (error as { code?: unknown } | null)?.code;
  return code === "not_signed_in" || code === "refused" || code === "unknown"
    ? code
    : "unavailable";
}

type State = {
  data: AeatSyncStatus | null;
  loading: boolean;
  error: AeatSyncFailure | null;
};
const EMPTY: State = { data: null, loading: true, error: null };

/** One mounted reader of the overview. Pushes coalesce behind a single
 * read, and what was read is dropped when the profile, language or port
 * changes. */
export function useAeatSync(
  port: AeatSyncPort | undefined,
  reader: string | null,
  language: string,
  shown: boolean,
) {
  const identity = useMemo(
    () => ({ port, reader, language, shown }),
    [port, reader, language, shown],
  );
  const [stored, setStored] = useState({ identity, state: EMPTY });
  const control = useRef<{ refresh(): void } | null>(null);
  useEffect(() => {
    control.current = null;
    if (!port || reader === null || !shown) return;
    let alive = true,
      reading = false,
      again = false;
    let unsubscribe: (() => void) | undefined;
    let state = EMPTY;
    const update = (patch: Partial<State>) => {
      if (!alive) return;
      state = { ...state, ...patch };
      setStored({ identity, state });
    };
    const refresh = async () => {
      if (!alive) return;
      if (reading) {
        again = true;
        return;
      }
      reading = true;
      do {
        again = false;
        update({ loading: true });
        try {
          update({ data: await port.status(language), error: null });
        } catch (error) {
          const code = aeatSyncFailure(error);
          update({
            data: code === "not_signed_in" ? null : state.data,
            error: code,
          });
        }
      } while (alive && again);
      reading = false;
      update({ loading: false });
    };
    control.current = { refresh: () => void refresh() };
    void port
      .observe(() => void refresh())
      .then((stop) => {
        if (!alive) {
          stop();
          return;
        }
        unsubscribe = stop;
        void refresh();
      })
      .catch(() => update({ loading: false, error: "unavailable" }));
    return () => {
      alive = false;
      unsubscribe?.();
      control.current = null;
    };
  }, [identity, port, reader, language, shown]);
  const refresh = useCallback(() => control.current?.refresh(), []);
  const state =
    stored.identity === identity && reader !== null && shown
      ? stored.state
      : EMPTY;
  return { ...state, refresh };
}
