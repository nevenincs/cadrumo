import type {
  AeatAccessOutcome,
  AeatLogoutResult,
  AeatResetResult,
  ApoderadoCleared,
  ApoderadoConfiguration,
  AuthDiagnosticReport,
  CertificateCheckReport,
  CertificateSecretMutation,
  CertificateSourceMutation,
} from "./aeatAccessContract";

// The profile's AEAT access beyond its sign-in method: the stored session,
// the named certificates and their passwords, the apoderado representation
// and the sign-in diagnostics. The host's own types are generated in
// aeatAccessContract.ts; these are the window's states around them, and the window words its tokens and computes
// nothing. A secret (a certificate password, the represented taxpayer's NIF)
// is never part of these shapes: it travels on the runtime's secret frame.

/** A read the host answers: not answered yet, refused, or its served value. */
export type AeatRead<Value> =
  | { kind: "loading" }
  | { kind: "unavailable"; code: string }
  | { kind: "known"; value: Value };

export type AeatSessionAction = "sign_out" | "reset";

export type AeatSessionOutcome =
  | { action: "sign_out"; outcome: AeatAccessOutcome<AeatLogoutResult> }
  | { action: "reset"; outcome: AeatAccessOutcome<AeatResetResult> };

/** A certificate file the person chose, by the token the host issued for it. */
export type ChosenCertificate = { token: string; name: string };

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

/** The served refusal of the live check, which the product does not offer
 * yet: said as information, not as a failure. */
export const APODERADO_CHECK_UNAVAILABLE =
  "REFUSED_APODERADO_LIVE_CHECK_UNAVAILABLE";

export type ApoderadoAction = "configure" | "clear" | "check";

export type ApoderadoOutcome =
  | {
      action: "configure";
      outcome: AeatAccessOutcome<ApoderadoConfiguration>;
    }
  | { action: "clear"; outcome: AeatAccessOutcome<ApoderadoCleared> }
  /** The live check has no completed result today: it is refused. */
  | { action: "check"; outcome: AeatAccessOutcome<ApoderadoCleared> };

export type AuthDiagnosticOutcome = {
  diagnostic_id: string;
  outcome: AeatAccessOutcome<AuthDiagnosticReport>;
};
