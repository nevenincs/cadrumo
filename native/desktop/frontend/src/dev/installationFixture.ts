import fixtures from "@fixtures/desktop-installation/installation.json" with { type: "json" };
import type {
  InstallationActAnswer,
  InstallationPort,
} from "../shell/installationHostContract";
import type {
  InstallationCatalogue,
  InstallationOutcome,
} from "../shell/installationContract";
import type { Host } from "../shell/host";

// What `config installation catalogue` and `config installation act` served
// through the served layer, in every language. Regenerate with
// dev.desktop_installation_fixture; never invent an act, field or word here.
// The made-up runtime answers an act needing confirmation, sent unconfirmed,
// with the served refusal that shows what it would do; a read with its own
// served document, or the served settled outcome of a read or of a change; an act handing out a code
// with a made-up synthetic code; and its read-back with the served change
// when the copy matches, the served failure otherwise.

/** How the made-up installation acts answer. */
export const INSTALLATION_MODES = ["ready", "invalid", "unavailable"] as const;
export type InstallationMode = (typeof INSTALLATION_MODES)[number];

/** Delay a synthetic act answer while the real controller protects running. */
type InstallationFixtureControls = {
  holdRun(): void;
  releaseRun(): void;
};

declare global {
  interface Window {
    /** Delay only synthetic answers; never grants native installation authority. */
    __scenarioInstallation?: InstallationFixtureControls;
  }
}

type Served = {
  catalogue: InstallationCatalogue;
  outcomes: Record<
    "listed" | "enrolled" | "refused_preview" | "failed" | "invalid",
    InstallationOutcome
  >;
  /** The settled document of each read the screen offers, by act. */
  reads: Partial<Record<string, InstallationOutcome>>;
};

const SERVED = fixtures as unknown as Record<string, Served>;

/** The synthetic file the made-up dialog answers with: its path, which the
 * form carries, and its name, which the field shows. */
export const FIXTURE_PICKED_PATH = "synthetic-folder/resumen-sintetico.pdf";
export const FIXTURE_PICKED_NAME = "resumen-sintetico.pdf";
export const FIXTURE_EXPORTED_ARCHIVE = "profile.cadrumo-bucket.tar.gz";
export const FIXTURE_PICKED_FOLDER_PATH = "synthetic-folder/copia-sintetica";
export const FIXTURE_PICKED_FOLDER_NAME = "copia-sintetica";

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
  let gate: Promise<void> | null = null;
  let release: (() => void) | null = null;
  window.__scenarioInstallation = {
    holdRun() {
      if (!gate)
        gate = new Promise<void>((done) => {
          release = done;
        });
    },
    releaseRun() {
      release?.();
      gate = null;
      release = null;
    },
  };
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
    async run({ act, confirmed, handsOver, language: asked }) {
      say(`installation.act:${act}${confirmed ? ":confirmed" : ""}`);
      if (gate) await gate;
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
          offer?.reads_only
            ? (served.reads[act] ?? served.outcomes.listed)
            : served.outcomes.enrolled,
        ),
      );
    },
    pickFile(_filterLabel, kinds) {
      say(`installation.pick_file:${(kinds ?? []).join(",")}`);
      if (kinds?.includes("gz"))
        return Promise.resolve({
          path: `synthetic-folder/${FIXTURE_EXPORTED_ARCHIVE}`,
          name: FIXTURE_EXPORTED_ARCHIVE,
        });
      return Promise.resolve({
        path: FIXTURE_PICKED_PATH,
        name: FIXTURE_PICKED_NAME,
      });
    },
    pickFolder() {
      say("installation.pick_folder");
      return Promise.resolve({
        path: FIXTURE_PICKED_FOLDER_PATH,
        name: FIXTURE_PICKED_FOLDER_NAME,
      });
    },
    revealLogs() {
      say("installation.reveal_logs");
      return Promise.resolve(null);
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
): Pick<Host, "installation" | "exportProfileArchive"> {
  if (!mode) return {};
  return {
    installation: installationFixture({ mode, say }),
    exportProfileArchive() {
      say("profile.archive.export");
      return Promise.resolve(FIXTURE_EXPORTED_ARCHIVE);
    },
  };
}
