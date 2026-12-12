//! The profile's AEAT access beyond its sign-in method, for the profile page:
//! the AEAT session it keeps, its named certificates and their passwords, the
//! apoderado representation and the sign-in diagnostics. Each command submits
//! one admitted registered operation for the window's signed-in profile and
//! answers how it ended, as its terminal receipt says: completed, refused with
//! the served code and words, or unknown. Nothing is retried, and nothing
//! here reaches the AEAT.
//!
//! A secret (a certificate password, the represented taxpayer's NIF) arrives
//! only in a command's raw body and leaves only on the runtime's secret frame;
//! it is overwritten once sent and never enters a request, a reply, a log or
//! the host's state. The represented NIF is answered to the window only in the
//! redacted form the product serves. A command that removes something runs
//! only when the window says the person confirmed it.
mod admitted;
#[cfg(test)]
mod tests;
#[cfg(test)]
mod window_schema;

use super::picked_files::{self, Purpose};
use super::relay::{self, Failure, Result, protocol};
use super::user_profile::ProfileHost;
use crate::agent::person::{HeldPerson, PersonEvent};
use admitted::{Kind, admitted};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::{sync::Arc, time::Duration};
use tauri::{State, ipc::InvokeBody, ipc::Request};
use zeroize::Zeroizing;

/// How long a command waits for the profile's relay before it is refused.
const ADMISSION_LIMIT: Duration = Duration::from_secs(15);
/// The longest raw body a secret-bearing command takes.
const SECRET_BODY_LIMIT: usize = 8 * 1024;
/// The most scopes one representation names, as the product bounds them.
const SCOPE_TOKENS_LIMIT: usize = 64;

fn invalid() -> Failure {
    Failure::new("invalid")
}

/// How one action ended, as its terminal receipt says.
#[derive(Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatAccessOutcome_for_{T}")
)]
pub enum Outcome<T> {
    Completed {
        result: T,
    },
    /// Settled without writing anything: the runtime's or the product's code,
    /// and the sentence the product served for it, where it served one.
    Refused {
        code: String,
        words: Option<String>,
    },
    /// The host could not tell whether it took effect. Nothing is retried.
    Unknown,
}

/// How a submitted operation settled, before its result is read.
#[derive(Debug, PartialEq)]
enum Settled {
    Succeeded(Value),
    Refused { code: String, words: Option<String> },
    Unknown,
}

/// The outcome of a settled operation, its result read by `read`. A result
/// that does not say what the action asked is unknown for a change, which did
/// take effect, and refused as unreadable for a read.
fn outcome<T>(
    settled: Settled,
    mutation: bool,
    read: impl FnOnce(&Value) -> Option<T>,
) -> Result<Outcome<T>> {
    match settled {
        Settled::Succeeded(projection) => match read(&projection) {
            Some(result) => Ok(Outcome::Completed { result }),
            None if mutation => Ok(Outcome::Unknown),
            None => Err(protocol()),
        },
        Settled::Refused { code, words } => Ok(Outcome::Refused { code, words }),
        Settled::Unknown => Ok(Outcome::Unknown),
    }
}

/// The answer to a read: its result, or the reason it has none.
fn known<T>(settled: Settled, read: impl FnOnce(&Value) -> Option<T>) -> Result<T> {
    match settled {
        Settled::Succeeded(projection) => read(&projection).ok_or_else(protocol),
        Settled::Refused { .. } => Err(Failure::new("refused")),
        Settled::Unknown => Err(Failure::new("unavailable")),
    }
}

/// What a lost answer means: a change may have happened, a read did not.
fn lost(mutation: bool) -> Result<Settled> {
    if mutation {
        Ok(Settled::Unknown)
    } else {
        Err(Failure::new("unavailable"))
    }
}

/// A submission the relay did not take, or whose answer it lost. The relay
/// refuses as `unavailable` a read whose answer it lost: nothing was read.
fn not_submitted(failure: Failure) -> Result<Settled> {
    match failure.code {
        "unknown" => Ok(Settled::Unknown),
        "refused" if failure.reason.as_deref() == Some("unavailable") => {
            Err(Failure::new("unavailable"))
        }
        "refused" => Ok(Settled::Refused {
            code: failure.reason.unwrap_or_else(|| "refused".into()),
            words: None,
        }),
        _ => Err(failure),
    }
}

/// Submits `payload` for the admitted `definition` and follows it to its
/// terminal receipt. `secret`, for a definition that takes one, is moved into
/// the runtime's secret frame and overwritten once sent. `serial`, the lock
/// the submission is made under, is held to the end for a mutation and given
/// up once a read is taken, so a read makes no other view wait; a read not
/// settled in time is abandoned.
async fn settle(
    events: &mut tokio::sync::broadcast::Receiver<PersonEvent>,
    person: &HeldPerson,
    definition: &str,
    payload: Value,
    secret: Option<&mut Zeroizing<String>>,
    serial: Option<tokio::sync::MutexGuard<'_, ()>>,
) -> Result<Settled> {
    let (id, kind) = admitted(definition).ok_or_else(protocol)?;
    if secret.is_some() != (kind == Kind::SecretChange) {
        return Err(protocol());
    }
    let mutation = kind.mutation();
    let subject = relay::subject(&relay::profile_of(person).await?);
    let submitted = match secret {
        Some(secret) => {
            relay::submit_secret(person, id, &subject, payload, std::mem::take(&mut **secret)).await
        }
        None => relay::submit(person, id, &subject, payload, mutation).await,
    };
    let _serial = serial.filter(|_| mutation);
    let operation = match submitted {
        Ok(operation) => operation,
        Err(failure) => return not_submitted(failure),
    };
    let relayed = relay::Relayed {
        person,
        operation,
        definition: id,
        subject,
    };
    let followed = tokio::time::timeout(
        relay::SETTLE_LIMIT,
        relay::follow(events, &relayed, |_| false),
    )
    .await;
    let p = match followed {
        Ok(Ok(p)) => p,
        Err(_) if !mutation => {
            relay::abandon(&relayed).await;
            return lost(mutation);
        }
        _ => return lost(mutation),
    };
    if p["terminal_condition"] == "succeeded" {
        return match relay::result(&relayed).await {
            Ok(document) => Ok(Settled::Succeeded(document["projection"].clone())),
            Err(_) => lost(mutation),
        };
    }
    if p["effect"] != "none" {
        return Ok(Settled::Unknown);
    }
    let code = p["refusal_ref"]
        .as_str()
        .or_else(|| p["failure_error_code"].as_str())
        .unwrap_or("refused")
        .to_owned();
    let words = relay::result(&relayed)
        .await
        .ok()
        .and_then(|document| relay::refusal_words(&document["projection"]));
    Ok(Settled::Refused { code, words })
}

/// The profile's relay, serialised with every other profile operation, for
/// exactly `profile`.
async fn admit<'a>(
    host: &'a ProfileHost,
    profile: &str,
) -> Result<(tokio::sync::MutexGuard<'a, ()>, HeldPerson)> {
    tokio::time::timeout(ADMISSION_LIMIT, async {
        let serial = host.serial().await;
        let person = host.person(Some(profile)).await?;
        Ok::<_, Failure>((serial, person))
    })
    .await
    .map_err(|_| protocol())?
}

/// Submits one operation for `profile` and answers how it settled.
async fn run(
    host: &ProfileHost,
    profile: &str,
    definition: &str,
    payload: Value,
    secret: Option<&mut Zeroizing<String>>,
) -> Result<Settled> {
    let (serial, person) = admit(host, profile).await?;
    let mut events = host.sign_in().person_events();
    settle(
        &mut events,
        &person,
        definition,
        payload,
        secret,
        Some(serial),
    )
    .await
}

fn supported(language: &str) -> Result<()> {
    if super::language::supported(language) {
        Ok(())
    } else {
        Err(invalid())
    }
}

/// `projection`'s `field`, read as `T`, where it is there and reads.
fn field<T: DeserializeOwned>(projection: &Value, field: &str) -> Option<T> {
    serde_json::from_value(projection.get(field)?.clone()).ok()
}

/// Whether `projection` names exactly `profile`.
fn names(projection: &Value, key: &str, profile: &str) -> bool {
    projection[key] == profile
}

/// Which methods a sign-out or reset covers: the configured one, or all.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatTeardownScope")
)]
pub enum Scope {
    Provider,
    AllProviders,
}
fn teardown(scope: Scope) -> Value {
    json!({ "all_providers": scope == Scope::AllProviders })
}

/// The on-disk session probe's state.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatSessionState")
)]
enum SessionState {
    Live,
    Expired,
    NoSession,
    NoProvider,
}

/// The local probe of the stored AEAT session.
#[derive(Debug, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatSessionRead")
)]
pub struct SessionRead {
    provider: String,
    persisted_session_state: SessionState,
}
fn session_read(projection: &Value, profile: &str) -> Option<SessionRead> {
    if !names(projection, "profile_id", profile) || projection["kind"] != "test" {
        return None;
    }
    let test = &projection["test"];
    Some(SessionRead {
        provider: test["provider"].as_str()?.to_owned(),
        persisted_session_state: field(test, "persisted_session_state")?,
    })
}

/// `auth.session.logout`, as far as the window reads it.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatLogoutResult")
)]
pub struct LogoutResult {
    providers: Vec<String>,
    removed_sessions: u64,
    cleared_session_state: bool,
}
/// `auth.session.reset`, as far as the window reads it.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatResetResult")
)]
pub struct ResetResult {
    providers: Vec<String>,
    removed_sessions: u64,
    cleared_provider_configuration: bool,
    cleared_locks: u64,
    removed_certificate_sources: u64,
    removed_certificate_secrets: u64,
}
/// A teardown result, for exactly `profile`.
fn teardown_result<T: DeserializeOwned>(projection: &Value, profile: &str) -> Option<T> {
    if !names(projection, "bucket_id", profile) {
        return None;
    }
    serde_json::from_value(projection.clone()).ok()
}

/// One registered certificate source. `has_secret` says whether the secure
/// store holds a password under its name; its value never reaches here.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "CertificateSource")
)]
pub struct CertificateSource {
    name: String,
    certificate_path: String,
    friendly_name: String,
    active: bool,
    registered_at: String,
    has_secret: bool,
}
/// The profile's registered certificate sources.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "CertificateSourceList")
)]
pub struct CertificateList {
    sources: Vec<CertificateSource>,
    active_source: String,
}
/// A certificate source registered, selected or removed.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "CertificateSourceMutation")
)]
pub struct SourceMutation {
    name: String,
    certificate_path: String,
    active: bool,
    removed: bool,
}
/// The local health of one certificate file.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "CertificateProbeResult")
)]
enum ProbeResult {
    Ok,
    Expiring,
    Expired,
    Corrupt,
    Unreadable,
    FileMissing,
    NoPathSet,
}
/// One source's check, with the served one-line verdict in the window's
/// language.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "CertificateCheckEntry")
)]
pub struct CheckEntry {
    name: String,
    active: bool,
    result: ProbeResult,
    summary: String,
}
/// The check of every registered certificate source.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "CertificateCheckReport")
)]
pub struct CheckReport {
    entries: Vec<CheckEntry>,
    has_warnings: bool,
}
/// A certificate password stored or removed; never the password.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "CertificateSecretMutation")
)]
pub struct SecretMutation {
    name: String,
    has_secret: bool,
    rotated: bool,
    removed: bool,
}
/// A certificate operation's `result`, for exactly `profile`, and, where the
/// action named a source, for that source.
fn certificate_result<T: DeserializeOwned>(
    projection: &Value,
    profile: &str,
    name: Option<&str>,
) -> Option<T> {
    if !names(projection, "profile_id", profile)
        || name.is_some_and(|name| projection["result"]["name"] != name)
    {
        return None;
    }
    field(projection, "result")
}

/// The represented party's NIF is never read from a result: only the
/// redacted display the product serves for it.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "ApoderadoStatus")
)]
pub struct ApoderadoStatus {
    configured: bool,
    represented_nif_display: Option<String>,
    granted_scopes: Vec<String>,
    catalogue_version: Option<String>,
    configured_at: Option<String>,
}
/// One scope of the published apoderamientos catalogue, with its label in
/// the window's language.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "ApoderadoScope")
)]
pub struct ApoderadoScope {
    code: String,
    label: String,
}
/// The published apoderamientos catalogue.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "ApoderadoScopeCatalogue")
)]
pub struct ApoderadoScopes {
    catalogue_version: String,
    scopes: Vec<ApoderadoScope>,
}
/// The representation, with the scopes a person can grant.
#[derive(Debug, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "ApoderadoRead"))]
pub struct ApoderadoRead {
    status: ApoderadoStatus,
    scopes: ApoderadoScopes,
}
/// A representation configured; the represented NIF only redacted.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "ApoderadoConfiguration")
)]
pub struct ApoderadoConfiguration {
    represented_nif_display: Option<String>,
    granted_scopes: Vec<String>,
    configured_at: String,
}
/// Whether the representation was cleared.
#[derive(Debug, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "ApoderadoCleared")
)]
pub struct Cleared {
    cleared: bool,
}
/// An apoderado projection that completed `definition` for exactly `profile`.
fn apoderado_completed(projection: &Value, profile: &str, definition: &str) -> bool {
    names(projection, "profile_id", profile)
        && projection["operation_id"] == definition
        && projection["outcome"] == "completed"
}
fn apoderado_read(projection: &Value, profile: &str, language: &str) -> Option<ApoderadoRead> {
    let status = &projection["status"];
    let scopes = &status["scope_catalogue"];
    if !apoderado_completed(projection, profile, admitted::APODERADO_STATUS)
        || !names(status, "bucket_id", profile)
        || scopes["language"] != language
    {
        return None;
    }
    Some(ApoderadoRead {
        status: serde_json::from_value(status.clone()).ok()?,
        scopes: serde_json::from_value(scopes.clone()).ok()?,
    })
}
fn apoderado_configuration(projection: &Value, profile: &str) -> Option<ApoderadoConfiguration> {
    let configuration = &projection["configuration"];
    if !apoderado_completed(projection, profile, admitted::APODERADO_CONFIGURE)
        || !names(configuration, "bucket_id", profile)
    {
        return None;
    }
    serde_json::from_value(configuration.clone()).ok()
}
fn apoderado_cleared(projection: &Value, profile: &str) -> Option<Cleared> {
    if !apoderado_completed(projection, profile, admitted::APODERADO_CLEAR) {
        return None;
    }
    Some(Cleared {
        cleared: projection["cleared"].as_bool()?,
    })
}

/// What the person saw the Cl@ve app do.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AuthDiagnosticPhoneState")
)]
pub enum PhoneState {
    AppPromptedAndAccepted,
    AppPromptedNotAccepted,
    AppDidNotPrompt,
    OperatorDidNotCheck,
}
/// Where a diagnostic's phone state came from.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AuthDiagnosticPhoneStateSource")
)]
enum PhoneStateSource {
    AeatAuthenticatedLanding,
    OperatorReport,
}
/// One kept record of a sign-in that did not finish, as the list reads it.
/// `reason_words` is the product's sentence for `reason` in the window's
/// language, where it has one.
#[derive(Debug, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AuthDiagnosticRow")
)]
pub struct DiagnosticRow {
    diagnostic_id: Option<String>,
    reason: String,
    reason_words: Option<String>,
    captured_at: String,
    auth_mode: String,
    html_captured: bool,
    screenshot_captured: bool,
    phone_state: Option<PhoneState>,
    phone_state_source: Option<PhoneStateSource>,
}
fn diagnostic_rows(
    projection: &Value,
    profile: &str,
    language: &str,
) -> Option<Vec<DiagnosticRow>> {
    if !names(projection, "profile_id", profile) || projection["kind"] != "diagnostics_list" {
        return None;
    }
    projection["diagnostics_rows"]
        .as_array()?
        .iter()
        .map(|row| {
            let worded = row["reason_words_language"] == language;
            Some(DiagnosticRow {
                diagnostic_id: field(row, "diagnostic_id")?,
                reason: row["reason"].as_str()?.to_owned(),
                reason_words: if worded {
                    field(row, "reason_words")?
                } else {
                    None
                },
                captured_at: row["captured_at"].as_str()?.to_owned(),
                auth_mode: row["auth_mode"].as_str()?.to_owned(),
                html_captured: row["html_captured"].as_bool()?,
                screenshot_captured: row["screenshot_captured"].as_bool()?,
                phone_state: field(row, "phone_state")?,
                phone_state_source: field(row, "phone_state_source")?,
            })
        })
        .collect()
}
/// A phone state reported for one diagnostic.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AuthDiagnosticReport")
)]
pub struct DiagnosticReport {
    diagnostic_id: String,
    phone_state: PhoneState,
    reported_at: String,
}
fn diagnostic_report(
    projection: &Value,
    profile: &str,
    diagnostic: &str,
) -> Option<DiagnosticReport> {
    if !names(projection, "profile_id", profile)
        || projection["outcome"] != "completed"
        || projection["report"]["diagnostic_id"] != diagnostic
    {
        return None;
    }
    field(projection, "report")
}

/// The certificate file to add, by the token the host issued for it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "CertificateRegistration")
)]
pub struct Registration {
    name: String,
    friendly_name: Option<String>,
    certificate: String,
}

/// A password for one named certificate, read from its raw body. The
/// password is held only as the exact text of the runtime's secret frame.
struct Password {
    profile_id: String,
    name: String,
    secret: Zeroizing<String>,
}
/// Says that a password is there, never what it is.
impl std::fmt::Debug for Password {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("Password")
            .field("profile_id", &self.profile_id)
            .field("name", &self.name)
            .finish_non_exhaustive()
    }
}
/// Exactly `profile_id`, `name` and a non-empty `password`, within the bound.
fn password(body: &InvokeBody) -> Result<Password> {
    let read = relay::wiped_body(body, SECRET_BODY_LIMIT)?;
    let fields = read.0.as_object().ok_or_else(invalid)?;
    let text = |key: &str| fields.get(key).and_then(Value::as_str).ok_or_else(invalid);
    let (profile_id, name, password) = (text("profile_id")?, text("name")?, text("password")?);
    if fields.len() != 3 || name.is_empty() || password.is_empty() {
        return Err(invalid());
    }
    Ok(Password {
        profile_id: profile_id.to_owned(),
        name: name.to_owned(),
        secret: Zeroizing::new(password.to_owned()),
    })
}

/// A representation to configure, read from its raw body. The represented
/// NIF is held only as the exact text of the runtime's secret frame.
struct Representation {
    profile_id: String,
    language: String,
    scope_tokens: Vec<String>,
    secret: Zeroizing<String>,
}
/// Says that a representation is there, never whom it names.
impl std::fmt::Debug for Representation {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("Representation")
            .field("profile_id", &self.profile_id)
            .field("scope_tokens", &self.scope_tokens)
            .finish_non_exhaustive()
    }
}
/// Exactly `profile_id`, `language`, one to the product's bound of
/// `scope_tokens` and a non-empty `represented_nif`, within the bound.
fn representation(body: &InvokeBody) -> Result<Representation> {
    let read = relay::wiped_body(body, SECRET_BODY_LIMIT)?;
    let fields = read.0.as_object().ok_or_else(invalid)?;
    let text = |key: &str| fields.get(key).and_then(Value::as_str).ok_or_else(invalid);
    let (profile_id, language, nif) = (
        text("profile_id")?,
        text("language")?,
        text("represented_nif")?,
    );
    let scope_tokens = fields
        .get("scope_tokens")
        .and_then(Value::as_array)
        .ok_or_else(invalid)?
        .iter()
        .map(|token| {
            token
                .as_str()
                .filter(|token| !token.is_empty())
                .map(str::to_owned)
        })
        .collect::<Option<Vec<_>>>()
        .ok_or_else(invalid)?;
    if fields.len() != 4
        || nif.is_empty()
        || scope_tokens.is_empty()
        || scope_tokens.len() > SCOPE_TOKENS_LIMIT
    {
        return Err(invalid());
    }
    supported(language)?;
    Ok(Representation {
        profile_id: profile_id.to_owned(),
        language: language.to_owned(),
        scope_tokens,
        secret: Zeroizing::new(nif.to_owned()),
    })
}

/// A removal the window did not confirm is refused before it is submitted.
fn confirmed(confirmed: bool) -> Result<()> {
    if confirmed { Ok(()) } else { Err(invalid()) }
}

/// The stored AEAT session as the local probe reads it; nothing asks the AEAT.
#[tauri::command]
async fn profile_aeat_access_session(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
) -> Result<SessionRead> {
    let settled = run(
        &host,
        &profile,
        admitted::LOCAL_READ,
        json!({"profile_id":profile, "kind":"test"}),
        None,
    )
    .await?;
    known(settled, |p| session_read(p, &profile))
}
/// Ends the stored AEAT sessions of the configured method, or of every method.
#[tauri::command]
async fn profile_aeat_access_sign_out(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    scope: Scope,
) -> Result<Outcome<LogoutResult>> {
    let settled = run(&host, &profile, admitted::LOGOUT, teardown(scope), None).await?;
    outcome(settled, true, |p| teardown_result(p, &profile))
}
/// Removes what the profile keeps to sign in to the AEAT with, for the
/// configured method or every method, once the person confirmed it.
#[tauri::command]
async fn profile_aeat_access_reset(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    scope: Scope,
    confirmed: bool,
) -> Result<Outcome<ResetResult>> {
    self::confirmed(confirmed)?;
    let settled = run(&host, &profile, admitted::RESET, teardown(scope), None).await?;
    outcome(settled, true, |p| teardown_result(p, &profile))
}
#[tauri::command]
async fn profile_aeat_access_certificates(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
) -> Result<CertificateList> {
    let settled = run(
        &host,
        &profile,
        admitted::SOURCE_LIST,
        json!({ "profile_id": profile }),
        None,
    )
    .await?;
    known(settled, |p| certificate_result(p, &profile, None))
}
/// Adds the certificate file behind a token this session picked, under a
/// name of the person's. The path never comes from the window.
#[tauri::command]
async fn profile_aeat_access_certificate_register(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    registration: Registration,
) -> Result<Outcome<SourceMutation>> {
    let (serial, person) = admit(&host, &profile).await?;
    let path = host
        .picked(&person, &registration.certificate, Purpose::Certificate)
        .await?;
    let payload = json!({"profile_id":profile, "name":registration.name,
        "certificate_path":picked_files::path_text(&path)?,
        "friendly_name":registration.friendly_name});
    let mut events = host.sign_in().person_events();
    let settled = settle(
        &mut events,
        &person,
        admitted::SOURCE_REGISTER,
        payload,
        None,
        Some(serial),
    )
    .await?;
    outcome(settled, true, |p| {
        certificate_result(p, &profile, Some(&registration.name))
    })
}
#[tauri::command]
async fn profile_aeat_access_certificate_select(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    name: String,
) -> Result<Outcome<SourceMutation>> {
    let payload = json!({"profile_id":profile, "name":name});
    let settled = run(&host, &profile, admitted::SOURCE_SELECT, payload, None).await?;
    outcome(settled, true, |p| {
        certificate_result(p, &profile, Some(&name))
    })
}
#[tauri::command]
async fn profile_aeat_access_certificate_remove(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    name: String,
    confirmed: bool,
) -> Result<Outcome<SourceMutation>> {
    self::confirmed(confirmed)?;
    let payload = json!({"profile_id":profile, "name":name});
    let settled = run(&host, &profile, admitted::SOURCE_REMOVE, payload, None).await?;
    outcome(settled, true, |p| {
        certificate_result(p, &profile, Some(&name))
    })
}
/// Reads every certificate file's local health, each verdict said in `language`.
#[tauri::command]
async fn profile_aeat_access_certificate_check(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    language: String,
) -> Result<Outcome<CheckReport>> {
    supported(&language)?;
    let payload = json!({"profile_id":profile, "output_language":language});
    let settled = run(&host, &profile, admitted::SOURCE_CHECK, payload, None).await?;
    outcome(settled, false, |p| certificate_result(p, &profile, None))
}
/// Stores the password of one named certificate, from the raw body: exactly
/// `profile_id`, `name` and `password`. The password reaches the runtime
/// only on its secret frame and is overwritten once sent.
#[tauri::command]
async fn profile_aeat_access_certificate_password_set(
    host: State<'_, Arc<ProfileHost>>,
    request: Request<'_>,
) -> Result<Outcome<SecretMutation>> {
    let mut password = password(request.body())?;
    let payload = json!({"profile_id":password.profile_id, "name":password.name});
    let settled = run(
        &host,
        &password.profile_id,
        admitted::SECRET_SET,
        payload,
        Some(&mut password.secret),
    )
    .await?;
    outcome(settled, true, |p| {
        certificate_result(p, &password.profile_id, Some(&password.name))
    })
}
#[tauri::command]
async fn profile_aeat_access_certificate_password_remove(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    name: String,
    confirmed: bool,
) -> Result<Outcome<SecretMutation>> {
    self::confirmed(confirmed)?;
    let payload = json!({"profile_id":profile, "name":name});
    let settled = run(&host, &profile, admitted::SECRET_REMOVE, payload, None).await?;
    outcome(settled, true, |p| {
        certificate_result(p, &profile, Some(&name))
    })
}
/// The representation as stored on this computer, with the scopes a person
/// can grant, in `language`. The represented NIF is answered only redacted.
#[tauri::command]
async fn profile_aeat_access_apoderado(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    language: String,
) -> Result<ApoderadoRead> {
    supported(&language)?;
    let payload = json!({"profile_id":profile, "output_language":language});
    let settled = run(&host, &profile, admitted::APODERADO_STATUS, payload, None).await?;
    known(settled, |p| apoderado_read(p, &profile, &language))
}
/// Sets up the representation from the raw body: exactly `profile_id`,
/// `language`, `scope_tokens` and `represented_nif`. The NIF reaches the
/// runtime only on its secret frame and is overwritten once sent.
#[tauri::command]
async fn profile_aeat_access_apoderado_configure(
    host: State<'_, Arc<ProfileHost>>,
    request: Request<'_>,
) -> Result<Outcome<ApoderadoConfiguration>> {
    let mut representation = representation(request.body())?;
    let payload = json!({"profile_id":representation.profile_id,
        "scope_tokens":representation.scope_tokens,
        "output_language":representation.language});
    let settled = run(
        &host,
        &representation.profile_id,
        admitted::APODERADO_CONFIGURE,
        payload,
        Some(&mut representation.secret),
    )
    .await?;
    outcome(settled, true, |p| {
        apoderado_configuration(p, &representation.profile_id)
    })
}
#[tauri::command]
async fn profile_aeat_access_apoderado_clear(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    language: String,
    confirmed: bool,
) -> Result<Outcome<Cleared>> {
    self::confirmed(confirmed)?;
    supported(&language)?;
    let payload = json!({"profile_id":profile, "output_language":language});
    let settled = run(&host, &profile, admitted::APODERADO_CLEAR, payload, None).await?;
    outcome(settled, true, |p| apoderado_cleared(p, &profile))
}
/// The live check of the representation, which the product refuses today: it
/// has no completed result to answer.
#[tauri::command]
async fn profile_aeat_access_apoderado_check(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    language: String,
) -> Result<Outcome<Cleared>> {
    supported(&language)?;
    let payload = json!({"profile_id":profile, "output_language":language});
    let settled = run(&host, &profile, admitted::APODERADO_CHECK, payload, None).await?;
    outcome(settled, false, |_| None)
}
/// The kept records of sign-ins that did not finish, each reason in `language`.
#[tauri::command]
async fn profile_aeat_access_diagnostics(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    language: String,
) -> Result<Vec<DiagnosticRow>> {
    supported(&language)?;
    let payload =
        json!({"profile_id":profile, "kind":"diagnostics_list", "output_language":language});
    let settled = run(&host, &profile, admitted::LOCAL_READ, payload, None).await?;
    known(settled, |p| diagnostic_rows(p, &profile, &language))
}
/// Records what the person's phone showed for one kept record.
#[tauri::command]
async fn profile_aeat_access_diagnostic_report(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    diagnostic: String,
    phone_state: PhoneState,
    language: String,
) -> Result<Outcome<DiagnosticReport>> {
    supported(&language)?;
    let payload = json!({"profile_id":profile, "diagnostic_id":diagnostic,
        "phone_state":phone_state, "output_language":language});
    let settled = run(&host, &profile, admitted::PHONE_STATE_REPORT, payload, None).await?;
    outcome(settled, true, |p| {
        diagnostic_report(p, &profile, &diagnostic)
    })
}

pub fn commands<R: tauri::Runtime>() -> crate::app::Commands<R> {
    crate::app::commands![
        profile_aeat_access_session,
        profile_aeat_access_sign_out,
        profile_aeat_access_reset,
        profile_aeat_access_certificates,
        profile_aeat_access_certificate_register,
        profile_aeat_access_certificate_select,
        profile_aeat_access_certificate_remove,
        profile_aeat_access_certificate_check,
        profile_aeat_access_certificate_password_set,
        profile_aeat_access_certificate_password_remove,
        profile_aeat_access_apoderado,
        profile_aeat_access_apoderado_configure,
        profile_aeat_access_apoderado_clear,
        profile_aeat_access_apoderado_check,
        profile_aeat_access_diagnostics,
        profile_aeat_access_diagnostic_report
    ]
}
