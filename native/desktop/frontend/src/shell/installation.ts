// The Instalación port: the runtime's sessionless installation acts, as the
// command line serves them. The window renders the served catalogue and
// outcomes and nothing else; it holds no act, form rule or wording of its own.
//
// A form and any password travel once, as the raw body of the call that runs
// the act, in a buffer overwritten as soon as the call settles; the act, its
// confirmation, the language and whether it hands out a code travel as
// headers. A recovery code the act hands out comes back once to be shown, and
// the person's copy goes back once as the raw body of the read-back. A file an
// act reads is chosen in the host's native dialog; the window shows its name.

import type { ShellToken } from "../ipc/contract";
import type {
  InstallationActAnswer,
  InstallationPickedFile,
  InstallationPort,
} from "./installationHostContract";
import type {
  InstallationCatalogue,
  InstallationReadBackDocument,
} from "./installationContract";
import { observedInvoke } from "./hostCall";

const TOKEN_HEADER = "x-cadrumo-token";
const ACT_HEADER = "x-cadrumo-act";
const CONFIRMED_HEADER = "x-cadrumo-confirmed";
const HANDS_OVER_HEADER = "x-cadrumo-hands-over";
const LANGUAGE_HEADER = "x-cadrumo-language";

export function tauriInstallation(token: ShellToken | null): InstallationPort {
  const missing = () =>
    Promise.reject(new Error("Missing desktop launch token."));
  const raw = async (
    command: "installation_act" | "installation_recovery_read_back",
    body: Uint8Array,
    headers: Record<string, string>,
  ): Promise<InstallationActAnswer> => {
    if (!token) return missing();
    try {
      return await observedInvoke<InstallationActAnswer>(token, command, body, {
        headers: { [TOKEN_HEADER]: token, ...headers },
      });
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
    pickFile: (filterLabel, kinds) =>
      token
        ? observedInvoke<InstallationPickedFile | null>(
            token,
            "installation_pick_file",
            { token, filterLabel, kinds },
          )
        : missing(),
    pickFolder: () =>
      token
        ? observedInvoke<InstallationPickedFile | null>(
            token,
            "installation_pick_folder",
            { token },
          )
        : missing(),
    revealLogs: () =>
      token ? observedInvoke<null>(token, "logs_reveal", { token }) : missing(),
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
