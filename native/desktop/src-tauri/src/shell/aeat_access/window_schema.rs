//! The schema the window's AEAT access types are generated from.

use super::*;
use crate::shell::host_schema::{
    Arguments, HostSchema, assert_current, catalogued, command, confirmed, method,
};
use std::collections::BTreeSet;

/// The schema the window's generated types are written from.
const SCHEMA_FILE: &str = include_str!("aeat_access.schema.json");
/// Where a refreshed schema is written, when set to an absolute path.
const WRITE_TO: &str = "CADRUMO_AEAT_ACCESS_SCHEMA_OUT";
const OUTCOME: &str = "AeatAccessOutcome";

fn schema() -> String {
    let mut schema = HostSchema::new();
    schema
        .instance::<Outcome<LogoutResult>, LogoutResult>(OUTCOME, "Result")
        .instance::<Outcome<ResetResult>, ResetResult>(OUTCOME, "Result")
        .instance::<Outcome<SourceMutation>, SourceMutation>(OUTCOME, "Result")
        .instance::<Outcome<CheckReport>, CheckReport>(OUTCOME, "Result")
        .instance::<Outcome<SecretMutation>, SecretMutation>(OUTCOME, "Result")
        .instance::<Outcome<ApoderadoConfiguration>, ApoderadoConfiguration>(OUTCOME, "Result")
        .instance::<Outcome<Cleared>, Cleared>(OUTCOME, "Result")
        .instance::<Outcome<DiagnosticReport>, DiagnosticReport>(OUTCOME, "Result");
    let text = schema.of::<String>();
    let tokens = schema.of::<Vec<String>>();
    let scope = schema.of::<Scope>();
    let phone = schema.of::<PhoneState>();
    let registration = schema.of::<Registration>();
    let flag = schema.of::<bool>();
    let session = schema.of::<SessionRead>();
    let logout = schema.of::<Outcome<LogoutResult>>();
    let reset = schema.of::<Outcome<ResetResult>>();
    let list = schema.of::<CertificateList>();
    let source = schema.of::<Outcome<SourceMutation>>();
    let check = schema.of::<Outcome<CheckReport>>();
    let secret = schema.of::<Outcome<SecretMutation>>();
    let apoderado = schema.of::<ApoderadoRead>();
    let configured = schema.of::<Outcome<ApoderadoConfiguration>>();
    let cleared = schema.of::<Outcome<Cleared>>();
    let rows = schema.of::<Vec<DiagnosticRow>>();
    let report = schema.of::<Outcome<DiagnosticReport>>();
    let profile = || ("profile", text.clone());
    let language = || ("language", text.clone());
    let name = || ("name", text.clone());
    schema.port(
        "AeatAccessManagementPort",
        "The host's commands for the profile's AEAT access. Each names the exact profile, \
         submits one registered operation and answers how it ended; nothing is retried and \
         nothing reaches the AEAT. A read rejects with `{ code }`. A removal is sent only \
         with `confirmed: true`, once the person confirmed it. A password or the represented \
         NIF travels only in a raw body, which the host sends on the runtime's secret frame.",
        vec![
            method(
                "session",
                "The stored session's local probe.",
                vec![profile()],
                session.clone(),
            ),
            method(
                "signOut",
                "Signs out of the configured method, or every method.",
                vec![profile(), ("scope", scope.clone())],
                logout.clone(),
            ),
            method(
                "reset",
                "Clears the configured method's sign-in, or every method's.",
                vec![
                    profile(),
                    ("scope", scope.clone()),
                    ("confirmed", confirmed()),
                ],
                reset.clone(),
            ),
            method(
                "certificates",
                "The registered certificate sources.",
                vec![profile()],
                list.clone(),
            ),
            method(
                "registerCertificate",
                "Registers the chosen certificate file under a name.",
                vec![profile(), ("registration", registration.clone())],
                source.clone(),
            ),
            method(
                "selectCertificate",
                "Makes the named source the one sign-in uses.",
                vec![profile(), name()],
                source.clone(),
            ),
            method(
                "removeCertificate",
                "Removes the named source.",
                vec![profile(), name(), ("confirmed", confirmed())],
                source.clone(),
            ),
            method(
                "checkCertificates",
                "Checks every registered certificate file locally.",
                vec![profile(), language()],
                check.clone(),
            ),
            method(
                "setCertificatePassword",
                "Stores the named certificate's password.",
                vec![profile(), name(), ("password", text.clone())],
                secret.clone(),
            ),
            method(
                "removeCertificatePassword",
                "Removes the named certificate's password.",
                vec![profile(), name(), ("confirmed", confirmed())],
                secret.clone(),
            ),
            method(
                "apoderado",
                "The representation, with the scopes a person can grant.",
                vec![profile(), language()],
                apoderado.clone(),
            ),
            method(
                "configureApoderado",
                "Sets up the representation.",
                vec![
                    profile(),
                    language(),
                    ("scopeTokens", tokens.clone()),
                    ("representedNif", text.clone()),
                ],
                configured.clone(),
            ),
            method(
                "clearApoderado",
                "Clears the representation.",
                vec![profile(), language(), ("confirmed", confirmed())],
                cleared.clone(),
            ),
            method(
                "checkApoderado",
                "The live check of the representation, which the product refuses today.",
                vec![profile(), language()],
                cleared.clone(),
            ),
            method(
                "diagnostics",
                "The kept records of sign-ins that did not finish.",
                vec![profile(), language()],
                rows.clone(),
            ),
            method(
                "reportDiagnostic",
                "Reports what the person saw the Cl@ve app do.",
                vec![
                    profile(),
                    ("diagnosticId", text.clone()),
                    ("phoneState", phone.clone()),
                    language(),
                ],
                report.clone(),
            ),
        ],
    );
    let args = |items: Arguments| Some(items);
    schema.commands(
        "AeatAccessCommands",
        "The host's commands for the profile's AEAT access, part of `HostCommands`. A read \
         rejects with `{ code }` (`not_signed_in`, `refused`, `invalid` or `unavailable`). A \
         change resolves with how it ended, which is never retried. A removal is refused as \
         `invalid` unless `confirmed`.",
        vec![
            command(
                "profile_aeat_access_session",
                "",
                args(vec![profile()]),
                session,
            ),
            command(
                "profile_aeat_access_sign_out",
                "",
                args(vec![profile(), ("scope", scope.clone())]),
                logout,
            ),
            command(
                "profile_aeat_access_reset",
                "",
                args(vec![
                    profile(),
                    ("scope", scope),
                    ("confirmed", flag.clone()),
                ]),
                reset,
            ),
            command(
                "profile_aeat_access_certificates",
                "",
                args(vec![profile()]),
                list,
            ),
            command(
                "profile_aeat_access_certificate_register",
                "The file is named by the token `profile_aeat_certificate_pick` issued; a \
                 token this session did not pick is refused.",
                args(vec![profile(), ("registration", registration)]),
                source.clone(),
            ),
            command(
                "profile_aeat_access_certificate_select",
                "",
                args(vec![profile(), name()]),
                source.clone(),
            ),
            command(
                "profile_aeat_access_certificate_remove",
                "",
                args(vec![profile(), name(), ("confirmed", flag.clone())]),
                source,
            ),
            command(
                "profile_aeat_access_certificate_check",
                "",
                args(vec![profile(), language()]),
                check,
            ),
            command(
                "profile_aeat_access_certificate_password_set",
                "Raw body only: one UTF-8 JSON object with exactly `profile_id`, `name` and \
                 `password`; the password goes to the runtime on its secret frame.",
                None,
                secret.clone(),
            ),
            command(
                "profile_aeat_access_certificate_password_remove",
                "",
                args(vec![profile(), name(), ("confirmed", flag.clone())]),
                secret,
            ),
            command(
                "profile_aeat_access_apoderado",
                "The represented NIF is served only redacted.",
                args(vec![profile(), language()]),
                apoderado,
            ),
            command(
                "profile_aeat_access_apoderado_configure",
                "Raw body only: one UTF-8 JSON object with exactly `profile_id`, `language`, \
                 `scope_tokens` and `represented_nif`; the NIF goes to the runtime on its \
                 secret frame.",
                None,
                configured,
            ),
            command(
                "profile_aeat_access_apoderado_clear",
                "",
                args(vec![profile(), language(), ("confirmed", flag)]),
                cleared.clone(),
            ),
            command(
                "profile_aeat_access_apoderado_check",
                "",
                args(vec![profile(), language()]),
                cleared,
            ),
            command(
                "profile_aeat_access_diagnostics",
                "",
                args(vec![profile(), language()]),
                rows,
            ),
            command(
                "profile_aeat_access_diagnostic_report",
                "",
                args(vec![
                    profile(),
                    ("diagnostic", text.clone()),
                    ("phoneState", phone),
                    language(),
                ]),
                report,
            ),
        ],
    );
    schema.document()
}

#[test]
fn the_catalogue_lists_exactly_the_registered_commands() {
    let registered: BTreeSet<String> = commands::<tauri::test::MockRuntime>()
        .names()
        .into_iter()
        .map(|name| name.to_string())
        .collect();
    let listed: BTreeSet<String> = catalogued(&schema()).into_iter().collect();
    assert_eq!(listed, registered);
}

#[test]
fn the_aeat_access_schema_file_is_current() {
    assert_current(
        SCHEMA_FILE,
        &schema(),
        WRITE_TO,
        "src/shell/aeat_access/aeat_access.schema.json",
    );
}
