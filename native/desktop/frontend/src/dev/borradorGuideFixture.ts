import {
  SERVED_BORRADOR_IMPORT_YEARS,
  servedTaxIdMismatch,
} from "./servedBorradorGuide";
import type {
  BorradorGuideImport,
  BorradorGuidePort,
  BorradorImportedSnapshot,
  BorradorServedOutcome,
} from "../shell/borradorGuideContract";

/** What the demo import comes to. */
export type BorradorGuideMode =
  | BorradorServedOutcome
  | "nothing_found"
  /** Refused, with the application's sentence for a draft of someone else. */
  | "refused"
  /** Refused without a served sentence. */
  | "refused_bare"
  /** The host could not settle the import. */
  | "unknown"
  /** The import does not answer. */
  | "pending"
  /** The file dialog does not open. */
  | "pick_failed";

/** The lifecycle state each stored outcome leaves its draft in. */
const OUTCOME_STATE: Record<
  BorradorServedOutcome,
  BorradorImportedSnapshot["state"]
> = {
  captured: "active",
  captured_superseded: "superseded",
  already_active: "active",
  resolved_superseded: "superseded",
  resolved_discarded: "discarded",
};

const DAY = 24 * 60 * 60 * 1000;

/** The guide's host port over demo data. An import is recorded and changes
 * nothing; the picked file is always the demo one unless `cancelled`. */
export function borradorGuideFixture({
  mode,
  language,
  say,
  cancelled = false,
  unowned = 0,
}: {
  mode: BorradorGuideMode;
  language: string;
  say: (line: string) => void;
  cancelled?: boolean;
  unowned?: number;
}): BorradorGuidePort {
  return {
    pickBorrador() {
      say("borradorGuide.pick");
      if (mode === "pick_failed")
        return Promise.reject({ code: "unavailable" });
      return Promise.resolve(
        cancelled
          ? null
          : {
              token: "synthetic",
              name: `borrador-${SERVED_BORRADOR_IMPORT_YEARS[0]}.pdf`,
            },
      );
    },
    importBorrador(_profile, _file, year) {
      say(`borradorGuide.import ${year}`);
      switch (mode) {
        case "pending":
        case "pick_failed":
          return new Promise<BorradorGuideImport>(() => undefined);
        case "unknown":
          return Promise.reject({ code: "unknown" });
        case "refused_bare":
          return Promise.resolve({ outcome: "refused", reason: null });
        case "refused":
          return Promise.resolve({
            outcome: "refused",
            reason: servedTaxIdMismatch(language),
          });
        case "nothing_found":
          return Promise.resolve({ outcome: "nothing_found" });
        default: {
          // A draft resolved to an earlier import was stored days before.
          const earlier =
            mode.startsWith("resolved") || mode === "already_active";
          return Promise.resolve({
            outcome: mode,
            unowned,
            snapshot: {
              filing_year: year,
              captured_at: new Date(
                Date.now() - (earlier ? 6 * DAY : 0),
              ).toISOString(),
              binding_count: 38,
              printed_observation_count: 12,
              state: OUTCOME_STATE[mode],
            },
          });
        }
      }
    },
  };
}
