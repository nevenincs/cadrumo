// The scenario host's Google publication of a saved calculation: the review
// the operation pauses for and the answer that settles it, as the host relays
// them. Nothing reaches Google here, so the review and the published copy are
// this fixture's own values in the registered contract's shapes. A scenario
// opts in through `window.__googlePublication`; otherwise the publication is
// not served, as before.

import type {
  JsonObject,
  LedgerDecision,
  LedgerOutcome,
  LedgerReview,
} from "../shell/ledger";
import type {
  GoogleReviewProjection,
  GoogleReviewRequest,
  GoogleReviewResult,
} from "../shell/modeloContract/modeloExport";
import type { ModeloPort } from "../shell/modelo";
import { hex64 } from "./fixtures/ledger";

declare global {
  interface Window {
    /** How the scenario's Google publication answers once it is reviewed:
     * `publishes` settles with the published copy, `refuses` settles
     * without writing anything. Unset, a publication is not served. */
    __googlePublication?: "publishes" | "refuses";
  }
}

/** The Drive folder the scenario's profile publishes into. */
export const FIXTURE_GOOGLE_FOLDER_ID = "fixture-google-folder";
/** The name the backend serves for that folder. */
export const FIXTURE_GOOGLE_FOLDER_NAME = "Cadrumo - Perfil de prueba";
/** The profile the host names in the request the window sends without one. */
const PROFILE = "00000000-0000-4000-8000-00000000f154";

type Paused = {
  request: GoogleReviewRequest;
  document: LedgerReview<GoogleReviewProjection>;
};

/** Has `port` serve the Google publication where a scenario opts in, as
 * `say` names each call; every other call is the port's own. The port is
 * changed in place, so a scenario that replaces one of its calls replaces
 * this one. */
export function servingGooglePublications(
  port: ModeloPort,
  nextOperation: () => string,
  say: (call: string) => void,
): ModeloPort {
  const google = googlePublications(nextOperation);
  const { submit, observe, review, answer } = port;
  port.submit = (async (definition, payload, ...workUnit) => {
    if (definition === "export.google-review") {
      const paused = google.submit(
        payload as Omit<GoogleReviewRequest, "profile_id">,
      );
      if (paused) {
        say(`modelo submit ${definition}`);
        return paused;
      }
    }
    return submit(definition, payload, ...workUnit);
  }) as ModeloPort["submit"];
  port.observe = async (operation) => {
    const outcome = google.observe(operation);
    if (!outcome) return observe(operation);
    say("modelo observe");
    return outcome;
  };
  port.review = (async (operation: string) => {
    const document = google.review(operation);
    if (!document) return review(operation);
    say("modelo review");
    return document;
  }) as ModeloPort["review"];
  port.answer = async (operation, digest, decision) => {
    const outcome = google.answer(operation, digest, decision);
    if (!outcome) return answer(operation, digest, decision);
    say(`modelo answer ${decision}`);
    return outcome;
  };
  return port;
}

/** The publications one scenario port has paused at their review. */
function googlePublications(nextOperation: () => string) {
  const paused = new Map<string, Paused>();
  const settled = new Map<string, LedgerOutcome>();
  return {
    /** Pauses a publication at its review, or null where none is served. */
    submit(
      sent: Omit<GoogleReviewRequest, "profile_id">,
    ): LedgerOutcome | null {
      if (typeof window === "undefined" || !window.__googlePublication)
        return null;
      const request: GoogleReviewRequest = { ...sent, profile_id: PROFILE };
      const operation = nextOperation();
      const digest = hex64(`google-review:${operation}`);
      paused.set(operation, {
        request,
        document: {
          operation_id: operation,
          revision: 2,
          review_digest: digest,
          expires_at: null,
          review: {
            identity: {
              operation_id: operation,
              definition_id: "export.google-review",
              subject_ref: `profile:${request.profile_id}`,
            },
            revision: 2,
            profile_id: request.profile_id,
            publication_id: request.publication_id,
            calculation_revision_id: request.calculation_revision_id,
            root_folder_id: FIXTURE_GOOGLE_FOLDER_ID,
            root_folder_name: FIXTURE_GOOGLE_FOLDER_NAME,
            snapshot_digest: hex64(`google-snapshot:${operation}`),
            payload_categories: ["calculation"],
            readable_by_authorized_users: true,
            reviewed_proposal_digest: digest,
          },
        },
      });
      return {
        kind: "review",
        operation_id: operation,
        revision: 2,
        cancellable: false,
      };
    },
    /** The review a paused publication shows, or null for another operation. */
    review(operation: string): LedgerReview<GoogleReviewProjection> | null {
      return paused.get(operation)?.document ?? null;
    },
    /** Settles a paused publication with the person's answer, or null for an
     * operation that is not paused here or a review that is not the shown one. */
    answer(
      operation: string,
      digest: string,
      decision: LedgerDecision,
    ): LedgerOutcome | null {
      const held = paused.get(operation);
      if (!held || held.document.review_digest !== digest) return null;
      paused.delete(operation);
      const outcome: LedgerOutcome =
        decision === "apply" && window.__googlePublication === "publishes"
          ? {
              kind: "settled",
              operation_id: operation,
              revision: 4,
              result: published(held) as unknown as JsonObject,
            }
          : {
              kind: "refused",
              operation_id: operation,
              revision: 4,
              reason: decision === "apply" ? "operation_denied" : null,
              detail: null,
            };
      settled.set(operation, outcome);
      return outcome;
    },
    /** Where a publication answered here stands now, or null. */
    observe(operation: string): LedgerOutcome | null {
      return settled.get(operation) ?? null;
    },
  };
}

function published({ request, document }: Paused): GoogleReviewResult {
  const spreadsheet = hex64(`google-sheet:${document.operation_id}`).slice(
    0,
    32,
  );
  return {
    profile_id: request.profile_id,
    publication_id: request.publication_id,
    snapshot_digest: document.review.snapshot_digest,
    root_folder_id: FIXTURE_GOOGLE_FOLDER_ID,
    spreadsheet_id: spreadsheet,
    spreadsheet_url: `https://docs.google.com/spreadsheets/d/${spreadsheet}`,
  };
}
