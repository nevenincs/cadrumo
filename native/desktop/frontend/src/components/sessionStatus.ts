import { facts } from "../shell/compose";
import { sessionFailedText } from "../shell/sessionWords";
import type { Translate } from "../shell/strings";
import type { TerminalStatus } from "./TerminalPane";

/** The exit code of a session that has exited, null when it is unknown. */
const exitCode = (status: TerminalStatus): number | null | undefined =>
  status.phase === "exited" ? status.code : undefined;

/** The host's code for why a session could not start or carry on, when it has
 * failed; `sessionFailedText` words it. */
const failure = (status: TerminalStatus): string | undefined =>
  status.phase === "failed" ? status.message : undefined;

/** What a session's header says beside its state: how it ended, or why it
 * could not start. */
export function sessionNote(
  t: Translate,
  status: TerminalStatus,
): string | undefined {
  const reason = failure(status);
  if (reason !== undefined) return sessionFailedText(t, reason);
  const code = exitCode(status);
  if (code === undefined) return undefined;
  return facts(t, [
    t("desktop.session.exited", { code: code ?? "?" }),
    t("desktop.session.enter_restarts"),
  ]);
}
