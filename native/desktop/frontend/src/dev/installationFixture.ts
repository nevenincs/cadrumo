import fixtures from "@fixtures/desktop-installation/installation.json" with { type: "json" };
import type {
  InstallationActAnswer,
  InstallationPort,
} from "../shell/installationHostContract";
import type {
  InstallationCatalogue,
  InstallationOutcome,
} from "../shell/installationContract";

// What `config installation catalogue` and `config installation act` served
// through the served layer, in every language. Regenerate with
// dev.desktop_installation_fixture; never invent an act, field or word here.
// The made-up runtime answers an act needing confirmation, sent unconfirmed,
// with the served refusal that shows what it would do; any other act with the
// served settled outcome of a read or of a change; an act handing out a code
// with a made-up synthetic code; and its read-back with the served change
// when the copy matches, the served failure otherwise.

/** How the made-up installation acts answer. */
export const INSTALLATION_MODES = ["ready", "invalid", "unavailable"] as const;
export type InstallationMode = (typeof INSTALLATION_MODES)[number];

type Served = {
  catalogue: InstallationCatalogue;
  outcomes: Record<
    "listed" | "enrolled" | "refused_preview" | "failed" | "invalid",
    InstallationOutcome
  >;
};

const SERVED = fixtures as unknown as Record<string, Served>;

/** The synthetic code the made-up runtime hands out. */
export const FIXTURE_RECOVERY_CODE = "SYNTH-0000-0000-0000";

export function servedInstallation(language: string): Served {
  return SERVED[language] ?? SERVED.en!;
}

export function installationFixture({
  mode,
  say,
}: {
  mode: InstallationMode;
  say: (call: string) => void;
}): InstallationPort {
  let language = "en";
  const settled = (outcome: InstallationOutcome): InstallationActAnswer => ({
    kind: "settled",
    outcome,
  });
  return {
    catalogue(asked) {
      say("installation.catalogue");
      language = asked;
      return mode === "unavailable"
        ? Promise.reject({ code: "cli_unavailable" })
        : Promise.resolve(servedInstallation(asked).catalogue);
    },
    run({ act, confirmed, handsOver, language: asked }) {
      say(`installation.act:${act}${confirmed ? ":confirmed" : ""}`);
      language = asked;
      const served = servedInstallation(asked);
      const offer = served.catalogue.families
        .flatMap((family) => family.acts)
        .find((each) => each.act === act);
      if (mode === "invalid")
        return Promise.resolve(settled(served.outcomes.invalid));
      if (offer?.asks_confirmation && !confirmed)
        return Promise.resolve(settled(served.outcomes.refused_preview));
      if (handsOver)
        return Promise.resolve({
          kind: "handover",
          recoveryCode: FIXTURE_RECOVERY_CODE,
        });
      return Promise.resolve(
        settled(
          offer?.reads_only ? served.outcomes.listed : served.outcomes.enrolled,
        ),
      );
    },
    readBack(copy) {
      say(`installation.read_back:${copy === null ? "declined" : "copy"}`);
      const served = servedInstallation(language);
      return Promise.resolve(
        settled(
          copy === FIXTURE_RECOVERY_CODE
            ? served.outcomes.enrolled
            : served.outcomes.failed,
        ),
      );
    },
  };
}

/** The made-up installation port, where a scenario names its mode. */
export function installationPort(
  mode: InstallationMode | undefined,
  say: (call: string) => void,
): { installation?: InstallationPort } {
  return mode ? { installation: installationFixture({ mode, say }) } : {};
}
