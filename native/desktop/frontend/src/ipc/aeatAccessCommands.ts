import type * as Access from "../shell/aeatAccess";
import type { Authorized } from "./contract";

/** The host's commands for the profile's AEAT access, part of `HostCommands`. */
export interface AeatAccessCommands {
  /**
   * The profile's AEAT access: one registered operation each, for exactly
   * `profile`, reaching no network. A read rejects with `{ code }`
   * (`not_signed_in`, `refused`, `invalid` or `unavailable`). A change
   * resolves with how it ended: completed, refused with the served code and
   * words, or unknown, which is never retried. A removal is refused as
   * `invalid` unless `confirmed`.
   */
  profile_aeat_access_session: {
    args: { profile: string };
    result: Access.AeatSessionRead;
  };
  profile_aeat_access_sign_out: {
    args: {
      profile: string;
      scope: Access.AeatTeardownScope;
    };
    result: Access.AeatAccessOutcome<Access.AeatLogoutResult>;
  };
  profile_aeat_access_reset: {
    args: {
      profile: string;
      scope: Access.AeatTeardownScope;
      confirmed: boolean;
    };
    result: Access.AeatAccessOutcome<Access.AeatResetResult>;
  };
  profile_aeat_access_certificates: {
    args: { profile: string };
    result: Access.CertificateSourceList;
  };
  /** The file is named by the token `profile_aeat_certificate_pick` issued;
   * a token this session did not pick is refused. */
  profile_aeat_access_certificate_register: {
    args: {
      profile: string;
      registration: Access.CertificateRegistration;
    };
    result: Access.AeatAccessOutcome<Access.CertificateSourceMutation>;
  };
  profile_aeat_access_certificate_select: {
    args: { profile: string; name: string };
    result: Access.AeatAccessOutcome<Access.CertificateSourceMutation>;
  };
  profile_aeat_access_certificate_remove: {
    args: { profile: string; name: string; confirmed: boolean };
    result: Access.AeatAccessOutcome<Access.CertificateSourceMutation>;
  };
  profile_aeat_access_certificate_check: {
    args: { profile: string; language: string };
    result: Access.AeatAccessOutcome<Access.CertificateCheckReport>;
  };
  /** Raw body only: one UTF-8 JSON object with exactly `profile_id`, `name`
   * and `password`; the password goes to the runtime on its secret frame. */
  profile_aeat_access_certificate_password_set: {
    args: Authorized;
    result: Access.AeatAccessOutcome<Access.CertificateSecretMutation>;
  };
  profile_aeat_access_certificate_password_remove: {
    args: { profile: string; name: string; confirmed: boolean };
    result: Access.AeatAccessOutcome<Access.CertificateSecretMutation>;
  };
  /** The represented NIF is served only redacted. */
  profile_aeat_access_apoderado: {
    args: { profile: string; language: string };
    result: Access.ApoderadoRead;
  };
  /** Raw body only: one UTF-8 JSON object with exactly `profile_id`,
   * `language`, `scope_tokens` and `represented_nif`; the NIF goes to the
   * runtime on its secret frame. */
  profile_aeat_access_apoderado_configure: {
    args: Authorized;
    result: Access.AeatAccessOutcome<Access.ApoderadoConfiguration>;
  };
  profile_aeat_access_apoderado_clear: {
    args: { profile: string; language: string; confirmed: boolean };
    result: Access.AeatAccessOutcome<{
      cleared: boolean;
    }>;
  };
  profile_aeat_access_apoderado_check: {
    args: { profile: string; language: string };
    result: Access.AeatAccessOutcome<never>;
  };
  profile_aeat_access_diagnostics: {
    args: { profile: string; language: string };
    result: Access.AuthDiagnosticRow[];
  };
  profile_aeat_access_diagnostic_report: {
    args: {
      profile: string;
      diagnostic: string;
      phoneState: Access.AuthDiagnosticPhoneState;
      language: string;
    };
    result: Access.AeatAccessOutcome<Access.AuthDiagnosticReport>;
  };
}
