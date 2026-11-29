// The profile's AEAT access beyond its sign-in method: the stored session,
// the named certificates and their passwords, the apoderado representation
// and the sign-in diagnostics. Every shape here is a result the backend
// serves, named by its own fields; the window words its tokens and computes
// nothing. A secret (a certificate password, the represented taxpayer's NIF)
// is never part of these shapes: it travels on the runtime's secret frame.

/** A read the host answers: not answered yet, refused, or its served value. */
export type AeatRead<Value> =
  | { kind: "loading" }
  | { kind: "unavailable"; code: string }
  | { kind: "known"; value: Value };

/** How one registered operation ended, as its terminal receipt says. */
export type AeatAccessOutcome<Result> =
  | { kind: "completed"; result: Result }
  /** Settled without writing anything: the served refusal code, and the
   * sentence the product served for it, where it served one. */
  | { kind: "refused"; code: string; words: string | null }
  /** The host could not tell whether it took effect, so nothing is retried. */
  | { kind: "unknown" };

/** `auth.local-read` kind `test`: the on-disk session probe's state. */
export type AeatSessionState =
  "live" | "expired" | "no_session" | "no_provider";

/** `auth.local-read` kind `test` (`AuthTestSnapshot`), as far as the session
 * line reads it. */
export type AeatSessionRead = {
  provider: string;
  persisted_session_state: AeatSessionState;
};

/** `AuthTeardownOperationRequest`: the configured method, or every method. */
export type AeatTeardownScope = "provider" | "all_providers";

/** `auth.session.logout` (`AuthLogoutResult`). */
export type AeatLogoutResult = {
  providers: readonly string[];
  removed_sessions: number;
  cleared_session_state: boolean;
};

/** `auth.session.reset` (`AuthResetResult`). */
export type AeatResetResult = {
  providers: readonly string[];
  removed_sessions: number;
  cleared_provider_configuration: boolean;
  cleared_locks: number;
  removed_certificate_sources: number;
  removed_certificate_secrets: number;
};

export type AeatSessionAction = "sign_out" | "reset";

export type AeatSessionOutcome =
  | { action: "sign_out"; outcome: AeatAccessOutcome<AeatLogoutResult> }
  | { action: "reset"; outcome: AeatAccessOutcome<AeatResetResult> };

/** One registered source of `auth.certificate.source.list`
 * (`CertificateSourcePayload`). `has_secret` says whether the secure store
 * holds a password under the source's name; its value never reaches here. */
export type CertificateSource = {
  name: string;
  certificate_path: string;
  friendly_name: string;
  active: boolean;
  registered_at: string;
  has_secret: boolean;
};

/** `auth.certificate.source.list` (`CertificateSourceListResult`). */
export type CertificateSourceList = {
  sources: readonly CertificateSource[];
  active_source: string;
};

/** `ProviderProbeResult`, the local health of one certificate file. */
export type CertificateProbeResult =
  | "ok"
  | "expiring"
  | "expired"
  | "corrupt"
  | "unreadable"
  | "file_missing"
  | "no_path_set";

/** One entry of `auth.certificate.source.check` (`CertificateSourceCheckEntry`). */
export type CertificateCheckEntry = {
  name: string;
  active: boolean;
  result: CertificateProbeResult;
  /** The served one-line verdict, in the window's language. */
  summary: string;
};

/** `auth.certificate.source.check` (`CertificateSourceCheckReport`). */
export type CertificateCheckReport = {
  entries: readonly CertificateCheckEntry[];
  has_warnings: boolean;
};

/** `auth.certificate.source.register`, `.select` and `.remove`
 * (`CertificateSourceMutationResult`). */
export type CertificateSourceMutation = {
  name: string;
  certificate_path: string;
  active: boolean;
  removed: boolean;
};

/** `auth.certificate.secret.set` and `.remove`
 * (`CertificateSourceSecretMutationResult`). */
export type CertificateSecretMutation = {
  name: string;
  has_secret: boolean;
  rotated: boolean;
  removed: boolean;
};

/** A certificate file the person chose, by the token the host issued for it. */
export type ChosenCertificate = { token: string; name: string };

/** `CertificateSourceRegisterRequest`, with the file by its token. */
export type CertificateRegistration = {
  name: string;
  friendly_name: string | null;
  certificate: string;
};

export type CertificateAction =
  "register" | "select" | "check" | "remove" | "set_secret" | "remove_secret";

export type CertificateOutcome =
  | {
      action: "register" | "select" | "remove";
      name: string;
      outcome: AeatAccessOutcome<CertificateSourceMutation>;
    }
  | {
      action: "set_secret" | "remove_secret";
      name: string;
      outcome: AeatAccessOutcome<CertificateSecretMutation>;
    }
  | {
      action: "check";
      name: null;
      outcome: AeatAccessOutcome<CertificateCheckReport>;
    };

/** `auth.apoderado.status` (`ApoderadoStatusSnapshot`). The represented
 * taxpayer's NIF is served only redacted, as `represented_nif_display`. */
export type ApoderadoStatus = {
  configured: boolean;
  represented_nif_display: string | null;
  granted_scopes: readonly string[];
  catalogue_version: string | null;
  configured_at: string | null;
};

/** One scope of the published apoderamientos catalogue (`ApoderadoScope`),
 * with its label in the window's language. */
export type ApoderadoScope = { code: string; label: string };

/** `ApoderadoScopeCatalogueSnapshot`, served with the status. */
export type ApoderadoScopeCatalogue = {
  catalogue_version: string;
  scopes: readonly ApoderadoScope[];
};

/** `auth.apoderado.configure` (`ApoderadoConfigurationSnapshot`). */
export type ApoderadoConfiguration = {
  represented_nif_display: string | null;
  granted_scopes: readonly string[];
  configured_at: string;
};

/** The served refusal of the live check, which the product does not offer
 * yet: said as information, not as a failure. */
export const APODERADO_CHECK_UNAVAILABLE =
  "REFUSED_APODERADO_LIVE_CHECK_UNAVAILABLE";

/** `auth.apoderado.status` with the scopes a person can grant. */
export type ApoderadoRead = {
  status: ApoderadoStatus;
  scopes: ApoderadoScopeCatalogue;
};

export type ApoderadoAction = "configure" | "clear" | "check";

export type ApoderadoOutcome =
  | {
      action: "configure";
      outcome: AeatAccessOutcome<ApoderadoConfiguration>;
    }
  | { action: "clear"; outcome: AeatAccessOutcome<{ cleared: boolean }> }
  /** The live check has no completed result today: it is refused. */
  | { action: "check"; outcome: AeatAccessOutcome<never> };

/** `AuthDiagnosticPhoneState`: what the person saw the Cl@ve app do. */
export type AuthDiagnosticPhoneState =
  | "app_prompted_and_accepted"
  | "app_prompted_not_accepted"
  | "app_did_not_prompt"
  | "operator_did_not_check";

/** `AuthDiagnosticPhoneStateSource`. */
export type AuthDiagnosticPhoneStateSource =
  "aeat_authenticated_landing" | "operator_report";

/** One row of `auth.local-read` kind `diagnostics_list`
 * (`AuthDiagnosticSummarySnapshot`), as far as the list reads it.
 * `reason_words` is the product's sentence for `reason` in the window's
 * language, null where it has none; a record kept without an id cannot be
 * reported on. */
export type AuthDiagnosticRow = {
  diagnostic_id: string | null;
  reason: string;
  reason_words: string | null;
  captured_at: string;
  auth_mode: string;
  html_captured: boolean;
  screenshot_captured: boolean;
  phone_state: AuthDiagnosticPhoneState | null;
  phone_state_source: AuthDiagnosticPhoneStateSource | null;
};

/** `auth.diagnostics.phone-state-report` (`AuthDiagnosticReportResult`). */
export type AuthDiagnosticReport = {
  diagnostic_id: string;
  phone_state: AuthDiagnosticPhoneState;
  reported_at: string;
};

export type AuthDiagnosticOutcome = {
  diagnostic_id: string;
  outcome: AeatAccessOutcome<AuthDiagnosticReport>;
};

/**
 * The host's commands for the profile's AEAT access. Each names the exact
 * profile, submits one registered operation and answers how it ended; nothing
 * is retried and nothing reaches the AEAT. A read rejects with `{ code }`. A
 * removal is sent only with `confirmed: true`, once the person confirmed it.
 * A password or the represented NIF travels only in a raw body, which the
 * host sends on the runtime's secret frame.
 */
export type AeatAccessManagementPort = {
  session(profile: string): Promise<AeatSessionRead>;
  signOut(
    profile: string,
    scope: AeatTeardownScope,
  ): Promise<AeatAccessOutcome<AeatLogoutResult>>;
  reset(
    profile: string,
    scope: AeatTeardownScope,
    confirmed: true,
  ): Promise<AeatAccessOutcome<AeatResetResult>>;
  certificates(profile: string): Promise<CertificateSourceList>;
  registerCertificate(
    profile: string,
    registration: CertificateRegistration,
  ): Promise<AeatAccessOutcome<CertificateSourceMutation>>;
  selectCertificate(
    profile: string,
    name: string,
  ): Promise<AeatAccessOutcome<CertificateSourceMutation>>;
  removeCertificate(
    profile: string,
    name: string,
    confirmed: true,
  ): Promise<AeatAccessOutcome<CertificateSourceMutation>>;
  checkCertificates(
    profile: string,
    language: string,
  ): Promise<AeatAccessOutcome<CertificateCheckReport>>;
  setCertificatePassword(
    profile: string,
    name: string,
    password: string,
  ): Promise<AeatAccessOutcome<CertificateSecretMutation>>;
  removeCertificatePassword(
    profile: string,
    name: string,
    confirmed: true,
  ): Promise<AeatAccessOutcome<CertificateSecretMutation>>;
  apoderado(profile: string, language: string): Promise<ApoderadoRead>;
  configureApoderado(
    profile: string,
    language: string,
    scopeTokens: readonly string[],
    representedNif: string,
  ): Promise<AeatAccessOutcome<ApoderadoConfiguration>>;
  clearApoderado(
    profile: string,
    language: string,
    confirmed: true,
  ): Promise<AeatAccessOutcome<{ cleared: boolean }>>;
  checkApoderado(
    profile: string,
    language: string,
  ): Promise<AeatAccessOutcome<never>>;
  diagnostics(
    profile: string,
    language: string,
  ): Promise<readonly AuthDiagnosticRow[]>;
  reportDiagnostic(
    profile: string,
    diagnosticId: string,
    phoneState: AuthDiagnosticPhoneState,
    language: string,
  ): Promise<AeatAccessOutcome<AuthDiagnosticReport>>;
};
