import type { LedgerOutcome } from "../../../shell/ledger";
import {
  MODELO_ACTOR,
  calculateWorkRequest,
  type ModeloPort,
  type ModeloResult,
} from "../../../shell/modelo";
import type { ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 } from "../../../shell/modeloContract/modelo";
import type { ModeloWorkM303AttestationPublicResultV2 } from "../../../shell/modeloContract/modeloWorkM303Attestation";
import type { ModeloWorkbenchFormProjectionV1 } from "../../../shell/modeloContract/modeloWorkForm";
import type { ModeloWriteHolds } from "../../../shell/modeloWriteHolds";
import type { OperationRun } from "../dialogs/operationRun";

export type CalculationEvidenceAnswer = {
  jointReturn: boolean;
  observedAt: string | null;
};
type Receipt = ModeloWorkM303AttestationPublicResultV2;
type Memory = { receipt?: Receipt; blocked: boolean };
// Session-owned custody receipts survive closing and reopening a declaration.
// No operator answer is retained here. An unread receipt must be recovered,
// never replaced by silently authoring another attestation.
const memories = new WeakMap<ModeloWriteHolds, Map<string, Memory>>();
export function calculationEvidenceMemory(
  holds: ModeloWriteHolds,
  profile: string,
  work: string,
): Memory {
  let session = memories.get(holds);
  if (!session) memories.set(holds, (session = new Map()));
  const key = JSON.stringify([profile, work]);
  let memory = session.get(key);
  if (!memory) session.set(key, (memory = { blocked: false }));
  return memory;
}
type CalculateResult = ModeloResult<"modelo.work.calculate">;
type EvidenceRun =
  OperationRun<CalculateResult> | { kind: "evidence_unavailable" } | null;
export type EvidenceWriter = <Result>(
  send: () => Promise<LedgerOutcome<Result>>,
  current: () => boolean,
) => Promise<OperationRun<Result> | null>;

/** How Calculate begins on the served form: it asks the filing answers, says
 * the served reason the Modelo 390 confirmation cannot be given yet, or sends
 * the calculation. Whether that confirmation can be given now is the
 * backend's judgement; the window only renders it. */
export type CalculationStart =
  { kind: "ask" } | { kind: "held"; words: string } | { kind: "calculate" };
export function calculationStart(
  envelope: ModeloWorkbenchFormProjectionV1,
): CalculationStart {
  if (!envelope.asks_m303_evidence) return { kind: "calculate" };
  const hold = envelope.modelo_390_hold;
  return hold ? { kind: "held", words: hold.words } : { kind: "ask" };
}

/** Whether an applied edit carries the filing answers: the served form asks
 * them while the declaration holds no calculation that recorded them, and an
 * edit applied then is the calculation that records them. */
export function editAsksFilingAnswers(
  envelope: ModeloWorkbenchFormProjectionV1,
): boolean {
  return envelope.asks_m303_evidence;
}

type FilingAnswersRun =
  | {
      kind: "answers";
      answers: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2;
    }
  | { kind: "evidence_unavailable" }
  | Exclude<OperationRun<Receipt>, { kind: "settled" }>
  | null;

/** The filing answers as the calculation receives them. Where the Modelo 390
 * confirmation is asked it is first written, under the same declaration
 * hold, and its receipt read before the answers are sent. */
export async function filingAnswers({
  envelope,
  answer,
  memory,
  port,
  write,
  reread,
  current,
}: {
  envelope: ModeloWorkbenchFormProjectionV1;
  answer: CalculationEvidenceAnswer;
  memory: Memory;
  port: ModeloPort;
  write: EvidenceWriter;
  reread(): Promise<boolean>;
  current(): boolean;
}): Promise<FilingAnswersRun> {
  let receipt = memory.receipt;
  if (envelope.asks_modelo_390) {
    if (memory.blocked) return { kind: "evidence_unavailable" };
    if (!receipt) {
      const observedAt = answer.observedAt;
      if (!observedAt) return null;
      const admitted = await write(() => {
        // Mark only after shared write admission, before sending: a lost
        // response cannot turn a later Calculate into a mutation retry.
        memory.blocked = true;
        return port.submit("modelo.work.m303_attestation", {
          work_unit_id: envelope.work_unit_id,
          asserted_value: "not_applicable",
          observed_at: observedAt,
          actor: MODELO_ACTOR,
        });
      }, current);
      if (!admitted) return null;
      if (admitted.kind !== "settled") {
        if (admitted.kind === "refused" || admitted.kind === "not_sent")
          memory.blocked = false;
        return admitted;
      }
      receipt = admitted.result;
      if (
        receipt.profile_id !== envelope.profile_id ||
        receipt.work_unit_id !== envelope.work_unit_id
      )
        return { kind: "evidence_unavailable" };
      memory.receipt = receipt;
      memory.blocked = false;
      if (!(await reread()) || !current()) return null;
    }
    if (
      receipt.profile_id !== envelope.profile_id ||
      receipt.work_unit_id !== envelope.work_unit_id
    )
      return { kind: "evidence_unavailable" };
  }
  if (!current()) return null;
  return {
    kind: "answers",
    answers: {
      joint_return_elected: answer.jointReturn,
      ...(envelope.asks_modelo_390 && receipt
        ? {
            m303_exonerado_390_attachment_id: receipt.attachment_id,
            m303_exonerado_390_sha256: receipt.sha256,
          }
        : {}),
    },
  };
}

/** The admitted form alone decides whether to ask. Each write uses the same
 * declaration hold; a successful attestation is read before calculation. */
export async function calculateWithEvidence({
  envelope,
  answer,
  memory,
  port,
  write,
  reread,
  current,
}: {
  envelope: ModeloWorkbenchFormProjectionV1;
  answer: CalculationEvidenceAnswer | null;
  memory: Memory;
  port: ModeloPort;
  write: EvidenceWriter;
  reread(): Promise<boolean>;
  current(): boolean;
}): Promise<EvidenceRun> {
  if (!current()) return null;
  if (!envelope.asks_m303_evidence)
    return write(
      () =>
        port.submit(
          "modelo.work.calculate",
          calculateWorkRequest(envelope.work_unit_id),
        ),
      current,
    );
  if (!answer) return null;
  const answered = await filingAnswers({
    envelope,
    answer,
    memory,
    port,
    write,
    reread,
    current,
  });
  if (!answered || answered.kind !== "answers") return answered;
  return write(
    () =>
      port.submit("modelo.work.calculate", {
        work_unit_id: envelope.work_unit_id,
        actor: MODELO_ACTOR,
        ordinary_m303_filing_evidence: answered.answers,
      }),
    current,
  );
}
