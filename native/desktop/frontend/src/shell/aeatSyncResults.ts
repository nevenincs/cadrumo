import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";
import type { AeatSyncAreaId } from "./aeatSync";
import type { NotificationDocumentViewPublicResultV1 } from "./notificationDocumentContract";
import type {
  AeatSyncOutcome,
  AeatSyncReason,
  AeatSyncRunPart,
  FiledRowAction,
  FiledRowActionSettled,
  FiledRowActionView,
} from "./aeatSyncContract";
import type { BorradorGuidePort } from "./borradorGuideContract";

// What the AEAT data window shows after data was read from AEAT: a summary
// for each kind of data, the filed declarations set against the profile's own
// records, the notification list and the Borrador import. Everything here is
// read from AEAT or from the profile; nothing is filed or sent. The host
// serves closed states and counts, never an operation or record identifier,
// except the AEAT reference a read notification's document is opened by.

/** One part of a read that failed: the year of filed declarations, where
 * the part is one year. */
export type AeatSyncFailedPart = {
  /** The retry's address for this part. */
  part: number;
  year: number | null;
  /** The kind of part, where the area's parts are not years. */
  kind: AeatSyncRunPart | null;
  reason: AeatSyncReason;
};

/** What the last read of one kind of data came to. */
export type AeatSyncResult = {
  area: AeatSyncAreaId;
  outcome: AeatSyncOutcome;
  /** An ISO instant; null if nothing was read. */
  at: string | null;
  /** Entries that were not in the profile before. */
  new_count: number;
  /** Entries that differ from what the profile held. */
  changed_count: number;
  failed: AeatSyncFailedPart[];
  /** Parts the backend served as not available, so none was asked of AEAT. */
  not_available: AeatSyncFailedPart[];
  /** Census only: a comparison with the profile waits for the person. */
  review_pending: boolean;
  /** Declaration register only: how many declarations its latest read
   * lists; null elsewhere or before any read. */
  register_count: number | null;
};

/** How a filed declaration at AEAT stands against the profile's own record. */
export type FiledMatch = "matched" | "aeat_only" | "local_only" | "differing";

/** What differs, where the two disagree: the stored captures establish
 * the status, which AEAT shows inactive, of unknown state or filed more
 * than once. */
export type FiledDifference = "status";

/** Why a row action could not start, from a rejection's `{ code }`: `busy`
 * while an update goes on or the action runs, `unknown` after an unknown
 * outcome the person was not told of, `invalid` for a row the host no longer
 * serves; anything else is unavailable. */
export function rowActionFailure(
  error: unknown,
): "busy" | "unknown" | "invalid" | "unavailable" {
  const code = (error as { code?: unknown } | null)?.code;
  return code === "busy" || code === "unknown" || code === "invalid"
    ? code
    : "unavailable";
}

export type FiledRow = {
  /** A modelo number such as "303". */
  form: string;
  year: number;
  /** A period such as "1T"; null for an annual form. */
  period: string | null;
  match: FiledMatch;
  /** The profile's own record: a draft, or marked as filed on this computer.
   * A draft alone is never a row; it shows beside what AEAT showed. */
  record: { status: "draft" | "marked_filed"; on: string } | null;
  /** What AEAT showed when it was last read; null if it showed nothing. */
  aeat: { seen_on: string } | null;
  /** Whether AEAT's receipt for it was checked and confirmed. */
  receipt: "confirmed" | "not_confirmed";
  differences: FiledDifference[];
  /** The host's own name for the row, which an action names; null when the
   * host offers no action on it. */
  key: string | null;
  /** The reads of AEAT the backend offered on the row, with where each
   * stands. */
  actions: FiledRowActionView[];
};

export type NotificationRow = {
  subject: string;
  /** An ISO date the notification reached the person's mailbox at AEAT. */
  received_on: string;
  read: boolean;
  /** An ISO date; null while unread. */
  read_on: string | null;
  /** The AEAT reference its document is opened by; null while unread, as
   * opening the document could count as receiving the notification. */
  document: string | null;
};

/** Where one read notification's document stands: held, with the product's
 * projection of it, or not yet brought from AEAT. */

export type AeatSyncResults = {
  areas: AeatSyncResult[];
  filed: FiledRow[];
  notifications: NotificationRow[];
  /** The filing years a Borrador import offers, latest first, as the host
   * chose them. */
  borrador_years: number[];
  /** The official Renta page the person gets the draft from themselves, as
   * the host serves it; null where it serves none. */
  borrador_page: string | null;
};

export type AeatSyncResultsPort = {
  /** Reads the profile's own records of what was read from AEAT; it reaches
   * no network. */
  results(profile: string, language: string): Promise<AeatSyncResults>;
  /** Reads one kind of data again, or one failed part of it. Data whose last
   * outcome is unknown is read again only when `acknowledgedUnknown` says the
   * person was told it may already have been brought. A rejection is read by
   * `aeatSyncFailure`; after `unknown` it is not retried. */
  retry(
    profile: string,
    area: AeatSyncAreaId,
    part: number | null,
    acknowledgedUnknown: boolean,
  ): Promise<void>;
  /** Reads AEAT for one declaration: `row` is the key the host served and
   * `action` one it offered on the row. An action whose last outcome is
   * unknown runs again only when `acknowledgedUnknown` says the person was
   * told it may already have been brought. A rejection is read by
   * `rowActionFailure`; it is never retried by itself. */
  rowAction(
    profile: string,
    row: string,
    action: FiledRowAction,
    acknowledgedUnknown: boolean,
  ): Promise<FiledRowActionSettled>;
  /** Opens the document of a read notification by the reference the list
   * served; it reaches no network. A rejection is read by
   * `rowActionFailure`. */
  openDocument?(
    profile: string,
    document: string,
  ): Promise<NotificationDocumentViewPublicResultV1 | null>;
  /** Brings from AEAT a read notification's document the profile does not
   * hold yet. A rejection is read by `rowActionFailure`; an unknown outcome
   * is settled by opening the document again, never by retrying blind. */
  captureDocument?(
    profile: string,
    document: string,
  ): Promise<FiledRowActionSettled>;
} & BorradorGuidePort;

type State = {
  data: AeatSyncResults | null;
  loading: boolean;
  failed: boolean;
};
const EMPTY: State = { data: null, loading: true, failed: false };

/** One profile's results in one language, as every reader of them sees it:
 * the AEAT sync tab and Past filings read the same results, so a read one
 * of them asks for is what both show. */
type Shared = {
  state: State;
  /** The read whose answer stands; an older one settling is dropped. */
  latest: number;
  reading: boolean;
  listeners: Set<() => void>;
};

const shared = new WeakMap<AeatSyncResultsPort, Map<string, Shared>>();

function sharedResults(
  port: AeatSyncResultsPort,
  profile: string,
  language: string,
): Shared {
  let ofPort = shared.get(port);
  if (!ofPort) shared.set(port, (ofPort = new Map()));
  const key = JSON.stringify([profile, language]);
  let held = ofPort.get(key);
  if (!held) {
    held = { state: EMPTY, latest: 0, reading: false, listeners: new Set() };
    ofPort.set(key, held);
  }
  return held;
}

function readShared(
  held: Shared,
  port: AeatSyncResultsPort,
  profile: string,
  language: string,
) {
  const mine = ++held.latest;
  const update = (patch: Partial<State>) => {
    held.state = { ...held.state, ...patch };
    for (const listener of held.listeners) listener();
  };
  held.reading = true;
  update({ loading: true });
  port.results(profile, language).then(
    (data) => {
      if (mine !== held.latest) return;
      held.reading = false;
      update({ data, failed: false, loading: false });
    },
    () => {
      if (mine !== held.latest) return;
      held.reading = false;
      update({ failed: true, loading: false });
    },
  );
}

/** The results for one profile and language, shared by every reader of
 * them. Each reader that mounts reads them again unless a read is already
 * going; what was read stays shown meanwhile. Another profile, language or
 * port has results of its own. */
export function useAeatSyncResults(
  port: AeatSyncResultsPort | undefined,
  profile: string | null,
  language: string,
) {
  const held = useMemo(
    () =>
      port && profile !== null ? sharedResults(port, profile, language) : null,
    [port, profile, language],
  );
  const subscribe = useCallback(
    (changed: () => void) => {
      if (!held) return () => undefined;
      held.listeners.add(changed);
      return () => void held.listeners.delete(changed);
    },
    [held],
  );
  const state = useSyncExternalStore(subscribe, () => held?.state ?? EMPTY);
  useEffect(() => {
    if (held && port && profile !== null && !held.reading)
      readShared(held, port, profile, language);
  }, [held, port, profile, language]);
  const refresh = useCallback(() => {
    if (held && port && profile !== null)
      readShared(held, port, profile, language);
  }, [held, port, profile, language]);
  return { ...state, refresh };
}
