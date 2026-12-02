// How a write sent from a view ends on that view. The view says it is busy
// only while its own write runs: whatever the write came to, and also when
// the view learned nothing of it, the busy notice for that write goes when it
// ends, and the end is logged by its closed kind and code alone.

import type { OperationRun } from "./operationRun";

/** The notice to keep once `write` has ended: the same one, unless it is
 * still the busy notice of that write, which goes. */
export function endBusy<Notice extends { kind: string; write?: unknown }>(
  shown: Notice | null,
  write: unknown,
): Notice | null {
  return shown?.kind === "busy" && shown.write === write ? null : shown;
}

/** One log line for how `write` ended: the outcome's kind and its closed
 * code, never a value it carried. `null` is a write whose outcome this view
 * was not given, because it never began or the view's scope changed. */
export function writeEndLine(
  write: string,
  outcome: OperationRun<unknown> | null,
): string {
  if (!outcome) return `modelo write ${write}: no outcome for this view`;
  const code =
    outcome.kind === "refused"
      ? (outcome.reason ?? "none")
      : outcome.kind === "not_sent"
        ? (outcome.reason ?? outcome.code)
        : outcome.kind === "unknown"
          ? (outcome.terminalFailure?.effect ?? "unseen")
          : null;
  return code === null
    ? `modelo write ${write}: ${outcome.kind}`
    : `modelo write ${write}: ${outcome.kind} (${code})`;
}
