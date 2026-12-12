// What left this computer to be read, kept by the evidence fixture the way
// the backend's consent ledger and draft store keep it, and served a page of
// one half at a time, each row named as the backend names it.

import type { JsonObject, JsonValue } from "../shell/ledger";
import type { FixtureLedger } from "./fixtures/ledger";
import { fixturePage } from "./fixturePages";

export type FixtureDispatch = {
  profile_bucket_id: string;
  evidence_content_address: string;
  provider: string;
  model: string;
  surface: string;
  recorded_at: string;
};

export type FixtureArtefact = {
  evidence_reference: string;
  provenance_stamp: string;
  transport: string | null;
  drafted_at: string;
};

const fileName = (path: string) => path.split(/[\\/]/).pop() || path;

/** One page of the dispatches or of the readings made from them, newest
 * first. An evidence id is named by its record, a document digest by the
 * oldest record keeping that document. */
export function consentHistoryPage(
  ledger: FixtureLedger,
  profileId: string,
  history: {
    dispatches: readonly FixtureDispatch[];
    artefacts: readonly FixtureArtefact[];
  },
  request: JsonObject,
): JsonObject {
  const part = request.part === "artefacts" ? "artefacts" : "dispatches";
  const named = (reference: string) => {
    const record = ledger.evidence.find(
      (found) => found.evidence_id === reference,
    );
    const keeper =
      record ??
      ledger.evidence.find((found) => found.source_sha256 === reference);
    return {
      reference_kind: record ? "evidence" : "attachment",
      source_file_name: keeper ? fileName(keeper.source_path) : null,
    };
  };
  const rows: JsonValue[] =
    part === "dispatches"
      ? [...history.dispatches].reverse().map((dispatch) => ({
          kind: "dispatch",
          ...dispatch,
          ...named(dispatch.evidence_content_address),
        }))
      : [...history.artefacts].reverse().map((artefact) => ({
          kind: "artefact",
          ...artefact,
          ...named(artefact.evidence_reference),
        }));
  return {
    profile_id: profileId,
    part,
    transmitted_bytes_are_unrecallable: true,
    ...fixturePage(rows, request),
  };
}
