// A made-up profile's AEAT access, in the shapes the backend serves for it:
// its session probe, its named certificates and their check, its apoderado
// representation with the published scope catalogue, and its sign-in
// diagnostics. Served text (scope labels, the check's verdicts, the reasons a
// sign-in stopped, refusals) is the English recording. Every identifier is
// synthetic; no secret appears anywhere, and the represented NIF is served
// only in its redacted form, as the product serves it.

import type {
  AeatAccessManagementPort,
  AeatAccessOutcome,
  AeatLogoutResult,
  AeatSessionState,
  ApoderadoScopeCatalogue,
  ApoderadoStatus,
  AuthDiagnosticRow,
  CertificateCheckReport,
  CertificateSource,
  CertificateSourceList,
} from "../shell/aeatAccessContract";
import { fixtureInstant } from "./fixtureDates";

export const AEAT_METHOD_LABEL = "Electronic certificate";

export const CERTIFICATE_SOURCES: CertificateSourceList = {
  active_source: "personal",
  sources: [
    {
      name: "empresa",
      certificate_path: "D:\\Certificados\\taller-representante.pfx",
      friendly_name: "Workshop representative",
      active: false,
      registered_at: fixtureInstant(3, 2, "10:15:00Z"),
      has_secret: false,
    },
    {
      name: "personal",
      certificate_path: "D:\\Certificados\\fnmt-personal.p12",
      friendly_name: "",
      active: true,
      registered_at: fixtureInstant(1, 20, "09:00:00Z"),
      has_secret: true,
    },
  ],
};

export const NO_CERTIFICATES: CertificateSourceList = {
  active_source: "",
  sources: [],
};

export const CERTIFICATE_CHECK: CertificateCheckReport = {
  has_warnings: true,
  entries: [
    {
      name: "empresa",
      active: false,
      result: "expiring",
      summary: "Certificate expires in 12 days. Renew it before then.",
    },
    {
      name: "personal",
      active: true,
      result: "ok",
      summary: "Certificate is valid for 214 more days.",
    },
  ],
};

export const APODERADO_SCOPES: ApoderadoScopeCatalogue = {
  catalogue_version: "fixture",
  scopes: [
    {
      code: "CENSO",
      label:
        "Censo declarations (registration, modification, deregistration) (modelo 036)",
    },
    { code: "IVA", label: "IVA periodic and annual returns (modelo 303, 390)" },
    {
      code: "PAGOSF",
      label: "Quarterly self-employed instalments (modelo 130, 131)",
    },
    {
      code: "RENT",
      label: "Income tax and wealth declaration (modelo 100, 714)",
    },
    { code: "NOTIFIC", label: "Notifications and communications" },
  ],
};

/** The redacted form the product serves for a represented NIF. */
export const REPRESENTED_NIF_DISPLAY = "····678Z";

export const APODERADO_NONE: ApoderadoStatus = {
  configured: false,
  represented_nif_display: null,
  granted_scopes: [],
  catalogue_version: null,
  configured_at: null,
};

export const APODERADO_CONFIGURED: ApoderadoStatus = {
  configured: true,
  represented_nif_display: REPRESENTED_NIF_DISPLAY,
  granted_scopes: ["IVA", "PAGOSF"],
  catalogue_version: "fixture",
  configured_at: fixtureInstant(4, 8, "11:30:00Z"),
};

export const DIAGNOSTICS: AuthDiagnosticRow[] = [
  {
    diagnostic_id: "diag-fixture-2",
    reason: "push-wait-state-not-reached",
    reason_words:
      "The Cl@ve page never reached the step where it waits for your phone.",
    captured_at: fixtureInstant(10, 14, "08:42:00Z"),
    auth_mode: "non_qr",
    html_captured: true,
    screenshot_captured: true,
    phone_state: null,
    phone_state_source: null,
  },
  {
    diagnostic_id: "diag-fixture-1",
    reason: "post-auth-landing-timeout",
    reason_words:
      "AEAT did not show its signed-in page in time after the Cl@ve step.",
    captured_at: fixtureInstant(9, 30, "17:05:00Z"),
    auth_mode: "non_qr",
    html_captured: true,
    screenshot_captured: false,
    phone_state: "app_prompted_and_accepted",
    phone_state_source: "operator_report",
  },
];

declare global {
  interface Window {
    /** The made-up AEAT access, for scenarios: what was asked of it, never a
     * secret, and how its next change ends. */
    __scenarioAeatAccess?: {
      /** Each port call, by name, in order. */
      calls(): string[];
      /** How many secrets were handed over; never their values. */
      secretsSent(): number;
      /** The next change is refused with `code` and the served `words`. */
      refuseNext(code: string, words: string | null): void;
      /** The next change's outcome is not known. */
      unknownNext(): void;
    };
  }
}

/** The served refusal of the live apoderado check, as the product words it. */
export const CHECK_UNAVAILABLE_WORDS =
  "The live check of representatives is unavailable, or contact with the AEAT failed.";
/** The served refusal of a represented NIF that is not one. */
export const INVALID_NIF_WORDS =
  "The represented party's tax identifier is not a valid NIF, NIE, or CIF.";
const UNKNOWN_SCOPE_WORDS =
  "The representation scope provided is not in the available catalogue.";
const NOT_FOUND_WORDS = "The named certificate source is not registered.";

/** What signing out of every method served for a profile holding a
 * session, as recorded: the methods it names are the ones a teardown of
 * every method covers. */
const EVERY_PROVIDER_SIGN_OUT: AeatLogoutResult = {
  providers: ["certificate", "clave_movil", "clave_permanente"],
  removed_sessions: 1,
  cleared_session_state: true,
};

type Sources = {
  active_source: string;
  sources: CertificateSource[];
};

/** The made-up profile the access belongs to: its id, the sign-in method it
 * states, and the way a reset clears that method from it. */
export type AeatAccessProfile = {
  profile(): string;
  provider(): string;
  clearProvider(): void;
};

/**
 * A made-up profile's AEAT access behind the host's commands: it keeps its
 * state in memory and answers as the product does, for that profile only. A
 * secret is checked for presence and dropped at once.
 */
export function aeatAccessScenario({
  profile,
  provider,
  clearProvider,
}: AeatAccessProfile): AeatAccessManagementPort {
  const calls: string[] = [];
  let secrets = 0;
  let next: AeatAccessOutcome<never> | null = null;
  let session: AeatSessionState = "live";
  const sources = structuredClone(CERTIFICATE_SOURCES) as Sources;
  let apoderado: ApoderadoStatus = structuredClone(APODERADO_NONE);
  const diagnostics = structuredClone(DIAGNOSTICS);
  const controls = {
    calls: () => [...calls],
    secretsSent: () => secrets,
    refuseNext(code: string, words: string | null) {
      next = { kind: "refused", code, words };
    },
    unknownNext() {
      next = { kind: "unknown" };
    },
  };
  const asked = (name: string, asking: string) => {
    window.__scenarioAeatAccess = controls;
    calls.push(name);
    if (asking !== profile()) throw { code: "not_signed_in" };
  };
  /** The scripted end of a change, where one is set; else `run`'s. */
  const change = <Result>(
    run: () => AeatAccessOutcome<Result>,
  ): AeatAccessOutcome<Result> => {
    const scripted = next;
    next = null;
    return scripted ?? run();
  };
  const refused = (code: string, words: string) =>
    ({ kind: "refused", code, words }) as const;
  const named = (name: string) =>
    sources.sources.find((source) => source.name === name);
  const now = () => new Date().toISOString();
  return {
    async session(asking) {
      asked("session", asking);
      return {
        provider: provider(),
        persisted_session_state: provider() ? session : "no_provider",
      };
    },
    async signOut(asking, scope) {
      asked("signOut", asking);
      return change(() => {
        const removed = session === "no_session" ? 0 : 1;
        session = "no_session";
        return {
          kind: "completed",
          result: {
            providers:
              scope === "all_providers"
                ? EVERY_PROVIDER_SIGN_OUT.providers
                : [provider()],
            removed_sessions: removed,
            cleared_session_state: removed > 0,
          },
        };
      });
    },
    async reset(asking, scope, confirmed) {
      asked("reset", asking);
      if (!confirmed) throw { code: "invalid" };
      return change(() => {
        const providers =
          scope === "all_providers"
            ? EVERY_PROVIDER_SIGN_OUT.providers
            : [provider()];
        const certificate = providers.includes("certificate");
        const removedSources = certificate ? sources.sources.length : 0;
        const removedSecrets = certificate
          ? sources.sources.filter((source) => source.has_secret).length
          : 0;
        const removedSessions = session === "no_session" ? 0 : 1;
        if (certificate) {
          sources.sources = [];
          sources.active_source = "";
        }
        const cleared = provider() !== "";
        if (cleared) clearProvider();
        session = "no_session";
        return {
          kind: "completed",
          result: {
            providers,
            removed_sessions: removedSessions,
            cleared_provider_configuration: cleared,
            cleared_locks: 0,
            removed_certificate_sources: removedSources,
            removed_certificate_secrets: removedSecrets,
          },
        };
      });
    },
    async certificates(asking) {
      asked("certificates", asking);
      return structuredClone(sources);
    },
    async registerCertificate(asking, registration) {
      asked("registerCertificate", asking);
      return change(() => {
        const path = `D:\\Certificados\\${registration.name}.p12`;
        const known = named(registration.name);
        if (known) known.certificate_path = path;
        else {
          sources.sources.push({
            name: registration.name,
            certificate_path: path,
            friendly_name: registration.friendly_name ?? "",
            active: false,
            registered_at: now(),
            has_secret: false,
          });
          sources.sources.sort((a, b) => a.name.localeCompare(b.name));
        }
        return {
          kind: "completed",
          result: {
            name: registration.name,
            certificate_path: path,
            active: known?.active ?? false,
            removed: false,
          },
        };
      });
    },
    async selectCertificate(asking, name) {
      asked("selectCertificate", asking);
      return change(() => {
        const chosen = named(name);
        if (!chosen)
          return refused(
            "REFUSED_AUTH_CERTIFICATE_SOURCE_NOT_FOUND",
            NOT_FOUND_WORDS,
          );
        for (const source of sources.sources) source.active = source === chosen;
        sources.active_source = name;
        return {
          kind: "completed",
          result: {
            name,
            certificate_path: chosen.certificate_path,
            active: true,
            removed: false,
          },
        };
      });
    },
    async removeCertificate(asking, name, confirmed) {
      asked("removeCertificate", asking);
      if (!confirmed) throw { code: "invalid" };
      return change(() => {
        const gone = named(name);
        sources.sources = sources.sources.filter((source) => source !== gone);
        if (sources.active_source === name) sources.active_source = "";
        return {
          kind: "completed",
          result: {
            name,
            certificate_path: gone?.certificate_path ?? "",
            active: false,
            removed: gone !== undefined,
          },
        };
      });
    },
    async checkCertificates(asking, language) {
      asked(`checkCertificates:${language}`, asking);
      return change(() => ({
        kind: "completed",
        result: {
          has_warnings: false,
          entries: sources.sources.map((source) => ({
            name: source.name,
            active: source.active,
            result: "ok" as const,
            summary: "Certificate is valid for 214 more days.",
          })),
        },
      }));
    },
    async setCertificatePassword(asking, name, password) {
      asked("setCertificatePassword", asking);
      if (!password) throw { code: "invalid" };
      secrets++;
      return change(() => {
        const source = named(name);
        if (!source)
          return refused(
            "REFUSED_AUTH_CERTIFICATE_SOURCE_NOT_FOUND",
            NOT_FOUND_WORDS,
          );
        const rotated = source.has_secret;
        source.has_secret = true;
        return {
          kind: "completed",
          result: { name, has_secret: true, rotated, removed: false },
        };
      });
    },
    async removeCertificatePassword(asking, name, confirmed) {
      asked("removeCertificatePassword", asking);
      if (!confirmed) throw { code: "invalid" };
      return change(() => {
        const source = named(name);
        const removed = source?.has_secret ?? false;
        if (source) source.has_secret = false;
        return {
          kind: "completed",
          result: { name, has_secret: false, rotated: false, removed },
        };
      });
    },
    async apoderado(asking, language) {
      asked(`apoderado:${language}`, asking);
      return {
        status: structuredClone(apoderado),
        scopes: structuredClone(APODERADO_SCOPES),
      };
    },
    async configureApoderado(asking, language, scopeTokens, representedNif) {
      asked(`configureApoderado:${language}`, asking);
      if (!representedNif) throw { code: "invalid" };
      secrets++;
      return change(() => {
        // The product's own check of the NIF stands behind this one: the
        // fixture only tells a made-up NIF from one with the wrong shape.
        if (!/^[0-9XYZ][0-9]{7}[A-Z]$/.test(representedNif.toUpperCase()))
          return refused(
            "REFUSED_APODERADO_INVALID_REPRESENTED_NIF",
            INVALID_NIF_WORDS,
          );
        const known = new Set(
          APODERADO_SCOPES.scopes.map((scope) => scope.code),
        );
        if (scopeTokens.some((token) => !known.has(token)))
          return refused(
            "REFUSED_APODERADO_UNKNOWN_SCOPE",
            UNKNOWN_SCOPE_WORDS,
          );
        const configuredAt = now();
        apoderado = {
          configured: true,
          represented_nif_display: REPRESENTED_NIF_DISPLAY,
          granted_scopes: [...scopeTokens].sort(),
          catalogue_version: APODERADO_SCOPES.catalogue_version,
          configured_at: configuredAt,
        };
        return {
          kind: "completed",
          result: {
            represented_nif_display: REPRESENTED_NIF_DISPLAY,
            granted_scopes: apoderado.granted_scopes,
            configured_at: configuredAt,
          },
        };
      });
    },
    async clearApoderado(asking, language, confirmed) {
      asked(`clearApoderado:${language}`, asking);
      if (!confirmed) throw { code: "invalid" };
      return change(() => {
        const cleared = apoderado.configured;
        apoderado = structuredClone(APODERADO_NONE);
        return { kind: "completed", result: { cleared } };
      });
    },
    async checkApoderado(asking, language) {
      asked(`checkApoderado:${language}`, asking);
      return refused(
        "REFUSED_APODERADO_LIVE_CHECK_UNAVAILABLE",
        CHECK_UNAVAILABLE_WORDS,
      );
    },
    async diagnostics(asking, language) {
      asked(`diagnostics:${language}`, asking);
      return structuredClone(diagnostics);
    },
    async reportDiagnostic(asking, diagnosticId, phoneState, language) {
      asked(`reportDiagnostic:${language}`, asking);
      return change(() => {
        const row = diagnostics.find(
          (entry) => entry.diagnostic_id === diagnosticId,
        );
        if (!row)
          return refused(
            "REFUSED_AUTH_DIAGNOSTIC_NOT_FOUND",
            `Auth diagnostic not found: ${diagnosticId}.`,
          );
        const reportedAt = now();
        row.phone_state = phoneState;
        row.phone_state_source = "operator_report";
        return {
          kind: "completed",
          result: {
            diagnostic_id: diagnosticId,
            phone_state: phoneState,
            reported_at: reportedAt,
          },
        };
      });
    },
  };
}
