// The Instalación port: the runtime's sessionless installation acts, as the
// command line serves them. The window renders the served catalogue and
// outcomes and nothing else; it holds no act, form rule or wording of its own.
//
// A form and any password travel once, as the raw body of the call that runs
// the act, in a buffer overwritten as soon as the call settles; the act, its
// confirmation, the language and whether it hands out a code travel as
// headers. A recovery code the act hands out comes back once to be shown, and
// the person's copy goes back once as the raw body of the read-back.

import type { ShellToken } from "../ipc/contract";
import type { InstallationActAnswer } from "./installationHostContract";
import type {
  InstallationAct,
  InstallationActDocument,
  InstallationCatalogue,
  InstallationOutcome,
  InstallationReadBackDocument,
} from "./installationContract";
import { observedInvoke } from "./hostCall";

/** How one act answered: settled, with the served outcome the command line
 * printed, or a code the person must copy and type back first. */
export type InstallationAnswer =
  | Exclude<InstallationActAnswer, { kind: "settled" }>
  | { kind: "settled"; outcome: InstallationOutcome };

/** One act as the window sends it. */
export type InstallationRun = {
  act: InstallationAct;
  /** Sent confirmed, after the person saw its preview. */
  confirmed: boolean;
  /** The catalogue says the act hands out a recovery code. */
  handsOver: boolean;
  language: string;
  document: InstallationActDocument;
};

export interface Installation {
  /** Every act the runtime serves, worded in `language`. */
  catalogue(language: string): Promise<InstallationCatalogue>;
  run(request: InstallationRun): Promise<InstallationAnswer>;
  /** The person's copy of a handed-out code, or null to decline it. */
  readBack(copy: string | null): Promise<InstallationAnswer>;
}

const TOKEN_HEADER = "x-cadrumo-token";
const ACT_HEADER = "x-cadrumo-act";
const CONFIRMED_HEADER = "x-cadrumo-confirmed";
const HANDS_OVER_HEADER = "x-cadrumo-hands-over";
const LANGUAGE_HEADER = "x-cadrumo-language";

/** The host relays the command line's served outcome unchanged. */
const served = (answer: InstallationActAnswer): InstallationAnswer =>
  answer.kind === "settled"
    ? { kind: "settled", outcome: answer.outcome as InstallationOutcome }
    : answer;

export function tauriInstallation(token: ShellToken | null): Installation {
  const missing = () =>
    Promise.reject(new Error("Missing desktop launch token."));
  const raw = async (
    command: "installation_act" | "installation_recovery_read_back",
    body: Uint8Array,
    headers: Record<string, string>,
  ): Promise<InstallationAnswer> => {
    if (!token) return missing();
    try {
      return served(
        await observedInvoke<InstallationActAnswer>(token, command, body, {
          headers: { [TOKEN_HEADER]: token, ...headers },
        }),
      );
    } finally {
      body.fill(0);
    }
  };
  return {
    catalogue: (language) =>
      token
        ? observedInvoke<InstallationCatalogue>(
            token,
            "installation_catalogue",
            { token, language },
          )
        : missing(),
    run: ({ act, confirmed, handsOver, language, document }) =>
      raw(
        "installation_act",
        new TextEncoder().encode(JSON.stringify(document)),
        {
          [ACT_HEADER]: act,
          [LANGUAGE_HEADER]: language,
          ...(confirmed ? { [CONFIRMED_HEADER]: "1" } : {}),
          ...(handsOver ? { [HANDS_OVER_HEADER]: "1" } : {}),
        },
      ),
    readBack: (copy) =>
      raw(
        "installation_recovery_read_back",
        copy === null
          ? new Uint8Array()
          : new TextEncoder().encode(
              JSON.stringify({
                recovery_code: copy,
              } satisfies InstallationReadBackDocument),
            ),
        {},
      ),
  };
}
