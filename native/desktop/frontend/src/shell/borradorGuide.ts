import type { Borrador100QuerySummary } from "./borradorContract";

// The guided way to a Renta draft: the person opens the official AEAT Renta
// page in their own browser, saves the draft there and imports the PDF here.
// Cadrumo never contacts the AEAT for it. The page's address, the filing
// years and every outcome are the host's; the window words them only.

/** A draft PDF chosen in the native dialog: a token the host resolves and
 * the file's name; the path never reaches the window. */
export type BorradorFile = { token: string; name: string };

/** The outcomes the backend serves for a draft that was read: whether it
 * was stored as the active one, or resolved to one already stored. */
export type BorradorServedOutcome =
  | "captured"
  | "captured_superseded"
  | "already_active"
  | "resolved_superseded"
  | "resolved_discarded";

/** The draft an import stored or resolved to, as the import served it:
 * its year, when it was stored and how many values it kept. Never its
 * identity or its values. */
export type BorradorImportedSnapshot = Pick<
  Borrador100QuerySummary,
  | "filing_year"
  | "captured_at"
  | "binding_count"
  | "printed_observation_count"
  | "state"
>;

/** What importing a saved draft came to. A draft was stored or resolved to
 * one already stored, with the snapshot it came to; the file held no draft;
 * or the application refused it, with its own sentence where it served one.
 * An import the host could not settle is a rejection with `{ code:
 * "unknown" }` instead. */
export type BorradorGuideImport =
  | {
      outcome: BorradorServedOutcome;
      /** Boxes the draft printed that its revision does not declare: read
       * but not kept. */
      unowned: number;
      snapshot: BorradorImportedSnapshot;
    }
  | { outcome: "nothing_found" }
  | {
      outcome: "refused";
      /** The application's sentence for the refusal, as served; null where
       * it served none. */
      reason: string | null;
    };

/** The host side of the guide. Opening the page uses the shell's system
 * browser; the PDF reaches the profile only through the import. */
export type BorradorGuidePort = {
  /** Null when the person closes the dialog without choosing. */
  pickBorrador(): Promise<BorradorFile | null>;
  /** Imports the chosen PDF, named by its token, for the filing `year` the
   * person chose among the served ones. */
  importBorrador(
    profile: string,
    file: string,
    year: number,
  ): Promise<BorradorGuideImport>;
};
