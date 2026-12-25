use super::{failure, process::Output};
use crate::agent::recovery::Reconnecting;
use cadrumo_application::error::application::{ApplicationError, ErrorCode, Result};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Clone, Debug, Serialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Refusal {
    pub code: String,
    pub retry_after_seconds: Option<u64>,
}

#[derive(Serialize)]
#[serde(untagged)]
pub enum CommandFailure {
    Host(ApplicationError),
    Refused(Refusal),
}
impl From<ApplicationError> for CommandFailure {
    fn from(error: ApplicationError) -> Self {
        Self::Host(error)
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Presence {
    Present,
    Absent,
    Unknown,
}

#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct SignInStatus {
    pub supported: bool,
    pub state: Presence,
    pub active_profile: Option<String>,
    #[serde(rename = "runtimeAvailable")]
    pub runtime_available: bool,
    pub refusal: Option<Refusal>,
    /// The window's own session waits for a fresh proof after the profile's
    /// worker was lost. Absent while it does not.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reconnecting: Option<Reconnecting>,
    /// How the session this window last observed ended, when the runtime says
    /// why: carried by the first observation after that end. Absent otherwise.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ended: Option<SignInEnd>,
    /// The sign-out the runtime has announced for this session. Absent while
    /// none is near, and again once the person or a reply holds it off.
    #[serde(rename = "signOut", skip_serializing_if = "Option::is_none")]
    pub sign_out: Option<SignOutNotice>,
    /// The limit that ended the last session, while nobody is signed in.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub expired: Option<SignInExpiry>,
}

/// Which of the runtime's limits ends a session.
#[derive(Clone, Copy, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(test, derive(schemars::JsonSchema))]
pub enum SignOutReason {
    /// Nobody used the application, and no reply was being written.
    Idle,
    /// The longest a sign-in may last was reached.
    AbsoluteLimit,
}

impl SignOutReason {
    fn named(reason: &str) -> Option<Self> {
        match reason {
            "idle" => Some(Self::Idle),
            "absolute_limit" => Some(Self::AbsoluteLimit),
            _ => None,
        }
    }
}

/// A sign-out the runtime has announced and may still withdraw.
#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
#[cfg_attr(test, derive(schemars::JsonSchema))]
pub struct SignOutNotice {
    /// Names this announcement, so another one is told from it.
    pub signal_id: String,
    pub reason: SignOutReason,
    /// The UTC instant the session ends at unless it is withdrawn.
    pub deadline: String,
}

impl SignOutNotice {
    pub(super) fn announced(
        signal: cadrumo_application::runtime_client::session::AnnouncedSignOut,
    ) -> Option<Self> {
        Some(Self {
            reason: SignOutReason::named(&signal.reason)?,
            signal_id: signal.signal_id,
            deadline: signal.deadline,
        })
    }
}

/// The limit that ended a session, and its length as the runtime served it.
#[derive(Clone, Copy, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
#[cfg_attr(test, derive(schemars::JsonSchema))]
pub struct SignInExpiry {
    pub reason: SignOutReason,
    pub limit_minutes: u32,
}

impl SignInExpiry {
    pub(super) fn ended_by(
        expired: &cadrumo_application::runtime_client::session::ExpiredSignIn,
    ) -> Option<Self> {
        Some(Self {
            reason: SignOutReason::named(&expired.reason)?,
            limit_minutes: expired.limit_minutes,
        })
    }
}

/// Why the profile the window last observed is no longer the selected one.
#[derive(Clone, Copy, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(test, derive(schemars::JsonSchema))]
pub enum SignInEnd {
    /// The runtime names no live profile by its identity any more: it was
    /// removed, such as from the command line, while the window showed it.
    ProfileRemoved,
}
impl SignInStatus {
    /// Keep runtime presence truthful while refusing to expose it as usable
    /// person access before this desktop has restored its own session.
    pub(super) fn require_person(&mut self, usable: bool, refused: Option<Refusal>) {
        if self.state == Presence::Present && self.refusal.is_none() && !usable {
            self.refusal = Some(refused.unwrap_or_else(|| Refusal {
                code: "person_session_unavailable".into(),
                retry_after_seconds: None,
            }));
        }
    }

    pub fn runtime_ready(&self) -> bool {
        self.supported
            && self.runtime_available
            && self.refusal.is_none()
            && self.state != Presence::Unknown
    }

    pub fn unsupported() -> Self {
        Self {
            supported: false,
            state: Presence::Unknown,
            active_profile: None,
            runtime_available: false,
            refusal: None,
            reconnecting: None,
            ended: None,
            sign_out: None,
            expired: None,
        }
    }

    /// No runtime can admit this window, because its own login cannot be bound to a
    /// session; `code` says why.
    #[cfg(any(target_os = "linux", test))]
    pub fn login_refused(code: &str) -> Self {
        Self {
            supported: true,
            state: Presence::Unknown,
            active_profile: None,
            runtime_available: false,
            refusal: Some(Refusal {
                code: code.into(),
                retry_after_seconds: None,
            }),
            reconnecting: None,
            ended: None,
            sign_out: None,
            expired: None,
        }
    }
}

#[derive(Debug, Serialize)]
#[serde(tag = "kind", rename_all = "kebab-case")]
pub enum SignInResult {
    /// Public observation from the canonical persisted-login acknowledgement.
    /// It grants no runtime capability and carries no receipt or identity.
    SignedIn { status: SignInStatus },
    Refused {
        #[serde(flatten)]
        refusal: Refusal,
    },
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Profile {
    pub name: String,
    pub active: bool,
}

/// The profiles on this computer as the product lists them. Only labels and
/// the selection cross: the product keeps identities out of what it prints.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ProfileList {
    pub profiles: Vec<Profile>,
    /// False when the product could not read its profiles coherently: its
    /// rows are then no evidence of which profiles exist.
    pub complete: bool,
}

#[derive(Debug, Serialize)]
#[serde(tag = "kind", rename_all = "kebab-case")]
pub enum ProfileCreateResult {
    Created {
        name: String,
    },
    Refused {
        #[serde(flatten)]
        refusal: Refusal,
    },
}

/// The notice a listing carries when its observation could not be trusted.
const INCOHERENT_LISTING: &str = "config.profile.list.incoherent_observation";

/// What the product reports as still standing after a sign-out.
/// `automation_enabled` is the person's persisted setting, which a sign-out
/// keeps: it is not access. `automation_access_remains` is whether an issued key
/// can still admit; null when the product could not say, because its
/// automation store was unreadable or it had no sign-in to end.
#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RemainingAccess {
    automation_enabled: Option<bool>,
    automation_access_remains: Option<bool>,
    automation_revoked: bool,
}
#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SignOutResult {
    pub remaining_access: RemainingAccess,
}

impl SignOutResult {
    /// What the runtime's own sign-out answer says remains.
    pub(crate) fn remaining(
        automation_enabled: Option<bool>,
        automation_access_remains: Option<bool>,
    ) -> Self {
        Self {
            remaining_access: RemainingAccess {
                automation_enabled,
                automation_access_remains,
                automation_revoked: false,
            },
        }
    }
}

#[derive(Deserialize)]
struct Envelope {
    schema_version: String,
    /// Absent where the product refused before it knew its command.
    command: Option<String>,
    status: String,
    #[serde(rename = "active_profile")]
    _active_profile: Option<String>,
    result: Option<serde_json::Value>,
    error: Option<ErrorBody>,
}
#[derive(Deserialize)]
struct ErrorBody {
    code: String,
    context: Option<BTreeMap<String, String>>,
}

pub enum Outcome {
    Success {
        result: serde_json::Value,
        #[cfg(test)]
        active_profile: Option<String>,
    },
    Refused {
        refusal: Refusal,
    },
}

pub fn decode(leaf: &str, output: &Output) -> Result<Outcome> {
    let envelope: Envelope = if output.success {
        serde_json::from_slice(&output.stdout).map_err(|error| {
            failure(ErrorCode::ReadFailed)
                .with_reason("helper_success_parse")
                .caused_by(error)
        })?
    } else {
        error_envelope(&output.stderr)?
    };
    if envelope.schema_version != "2" {
        return Err(failure(ErrorCode::ReadFailed).with_reason("helper_schema_version"));
    }
    // An answer carries the command's own name. A refusal may carry none:
    // the product can refuse at startup, before it has read its command,
    // and its typed code is still the reason to show.
    let named = envelope.command.as_deref() == Some(format!("config.{leaf}").as_str());
    let unnamed = envelope.command.is_none();
    match envelope.status.as_str() {
        "success" | "warning" if named && output.success && envelope.error.is_none() => {
            Ok(Outcome::Success {
                result: envelope.result.ok_or_else(|| {
                    failure(ErrorCode::ReadFailed).with_reason("helper_success_without_result")
                })?,
                #[cfg(test)]
                active_profile: envelope._active_profile,
            })
        }
        "error" if (named || unnamed) && !output.success && envelope.result.is_none() => {
            let error = envelope.error.ok_or_else(|| {
                failure(ErrorCode::ReadFailed).with_reason("helper_error_without_body")
            })?;
            let context = error.context.unwrap_or_default();
            let code = context.get("reason").cloned().unwrap_or(error.code);
            // A registration refused for its password names a reason. One
            // refused because the label is taken names none: its context
            // is that label and nothing else.
            let code = if code == "REFUSED_PROFILE_REGISTRATION"
                && context.len() == 1
                && context.contains_key("profile")
            {
                "profile_already_exists".to_owned()
            } else {
                code
            };
            let seconds = context
                .get("seconds")
                .map(|seconds| {
                    seconds.parse().map_err(|error| {
                        failure(ErrorCode::ReadFailed)
                            .with_reason("helper_throttle_seconds_parse")
                            .caused_by(error)
                    })
                })
                .transpose()?;
            Ok(Outcome::Refused {
                refusal: sign_in_refusal(
                    &code,
                    context.get("sign_in_reason").map(String::as_str),
                    seconds,
                )?,
            })
        }
        _ => Err(failure(ErrorCode::ReadFailed).with_reason("helper_status_unexpected")),
    }
}

/// The refusal the window shows for a sign-in the runtime refused, from the
/// runtime's reason, its typed sign-in reason and any retry wait. The command
/// line's answer and a person hold's refusal line both come through here.
pub(crate) fn sign_in_refusal(
    code: &str,
    sign_in_reason: Option<&str>,
    seconds: Option<u64>,
) -> Result<Refusal> {
    // Only a code crosses IPC; translated error messages and arbitrary
    // CLI context never reach shell logs or the documentation bridge.
    if code.is_empty()
        || code.len() > 160
        || !code.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
    {
        return Err(failure(ErrorCode::ReadFailed).with_reason("helper_refusal_code_shape"));
    }
    // The runtime uses lower-case public reasons. Throttling carries
    // authentication_required plus the typed sign-in provenance; do
    // not infer it from an arbitrary message or a seconds field alone.
    let code = match code {
        "credential_rejected" => "CREDENTIAL_REJECTED",
        "runtime_timeout" => "RUNTIME_TIMEOUT",
        "REFUSED_PROFILE_LOGIN_THROTTLED" => "THROTTLED",
        "authentication_required" if sign_in_reason == Some("throttled") => "THROTTLED",
        _ => code,
    };
    let retry_after_seconds = if code == "THROTTLED" {
        Some(seconds.ok_or_else(|| {
            failure(ErrorCode::ReadFailed).with_reason("helper_throttle_seconds_missing")
        })?)
    } else {
        None
    };
    Ok(Refusal {
        code: code.to_owned(),
        retry_after_seconds,
    })
}

fn error_envelope(bytes: &[u8]) -> Result<Envelope> {
    if let Ok(envelope) = serde_json::from_slice(bytes) {
        return Ok(envelope);
    }
    // CLI stderr also carries startup diagnostics and operator progress. Its
    // final nonempty line is the compact error envelope; prose never crosses IPC.
    let mut lines = bytes
        .split(|byte| *byte == b'\n')
        .filter(|line| line.iter().any(|byte| !byte.is_ascii_whitespace()));
    let last = lines
        .next_back()
        .ok_or_else(|| failure(ErrorCode::ReadFailed).with_reason("helper_stderr_empty"))?;
    let envelope = serde_json::from_slice(last).map_err(|error| {
        failure(ErrorCode::ReadFailed)
            .with_reason("helper_stderr_envelope_parse")
            .caused_by(error)
    })?;
    if lines.any(|line| serde_json::from_slice::<Envelope>(line).is_ok()) {
        return Err(failure(ErrorCode::ReadFailed).with_reason("helper_stderr_envelope_ambiguous"));
    }
    Ok(envelope)
}

#[cfg(test)]
pub fn login(outcome: Outcome) -> Result<SignInResult> {
    match outcome {
        Outcome::Refused { refusal, .. } => Ok(SignInResult::Refused { refusal }),
        Outcome::Success {
            result,
            active_profile,
        } => {
            #[derive(Deserialize)]
            struct Login {
                session_persisted: bool,
                active_profile: String,
            }
            let result: Login =
                serde_json::from_value(result).map_err(|_| failure(ErrorCode::ReadFailed))?;
            if result.session_persisted {
                if result.active_profile.is_empty()
                    || result.active_profile.chars().count() > super::LABEL_LIMIT
                    || active_profile
                        .as_ref()
                        .is_some_and(|label| label != &result.active_profile)
                {
                    return Err(failure(ErrorCode::ReadFailed));
                }
                Ok(SignInResult::SignedIn {
                    status: SignInStatus {
                        supported: true,
                        state: Presence::Present,
                        active_profile: Some(result.active_profile),
                        runtime_available: true,
                        reconnecting: None,
                        ended: None,
                        sign_out: None,
                        expired: None,
                        refusal: None,
                    },
                })
            } else {
                Ok(SignInResult::Refused {
                    refusal: Refusal {
                        code: "session_not_persisted".into(),
                        retry_after_seconds: None,
                    },
                })
            }
        }
    }
}

/// A boolean that must be present in the document, though it may be null.
fn reported<'de, D>(deserializer: D) -> std::result::Result<Option<bool>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    Option::<bool>::deserialize(deserializer)
}

pub fn logout(outcome: Outcome) -> std::result::Result<SignOutResult, CommandFailure> {
    match outcome {
        Outcome::Refused { refusal, .. } => Err(CommandFailure::Refused(refusal)),
        Outcome::Success { result, .. } => {
            #[derive(Deserialize)]
            struct Logout {
                automation_enabled: Option<bool>,
                // The product writes every field of a result, null included. Serde
                // would read an absent key as null, which here would make a product
                // that predates the field look like one that reported nothing.
                #[serde(deserialize_with = "reported")]
                automation_access_remains: Option<bool>,
                automation_revoked: bool,
            }
            let result: Logout =
                serde_json::from_value(result).map_err(|_| failure(ErrorCode::ReadFailed))?;
            if result.automation_revoked {
                return Err(failure(ErrorCode::ReadFailed).into());
            }
            Ok(SignOutResult {
                remaining_access: RemainingAccess {
                    automation_enabled: result.automation_enabled,
                    automation_access_remains: result.automation_access_remains,
                    automation_revoked: false,
                },
            })
        }
    }
}

pub fn logout_recovery(outcome: Outcome) -> std::result::Result<SignOutResult, CommandFailure> {
    if let Outcome::Success { result, .. } = &outcome
        && (result
            .get("human_receipt_revoked")
            .and_then(serde_json::Value::as_bool)
            != Some(true)
            || result
                .get("receipt_removed")
                .and_then(serde_json::Value::as_bool)
                != Some(true))
    {
        return Err(failure(ErrorCode::ReadFailed).into());
    }
    logout(outcome)
}

pub fn profiles(output: &Output) -> std::result::Result<ProfileList, CommandFailure> {
    match decode("profile.list", output)? {
        Outcome::Refused { refusal, .. } => Err(CommandFailure::Refused(refusal)),
        Outcome::Success { result, .. } => {
            #[derive(Deserialize)]
            struct Row {
                name: String,
                active: bool,
            }
            #[derive(Deserialize)]
            struct Listing {
                profiles: Vec<Row>,
            }
            #[derive(Deserialize)]
            struct Notice {
                code: String,
            }
            #[derive(Deserialize)]
            struct Notices {
                #[serde(default)]
                notices: Vec<Notice>,
            }
            let listing: Listing =
                serde_json::from_value(result).map_err(|_| failure(ErrorCode::ReadFailed))?;
            let said: Notices = serde_json::from_slice(&output.stdout)
                .map_err(|_| failure(ErrorCode::ReadFailed))?;
            Ok(profile_list(
                listing
                    .profiles
                    .into_iter()
                    .map(|row| Profile {
                        name: row.name,
                        active: row.active,
                    })
                    .collect(),
                !said
                    .notices
                    .iter()
                    .any(|notice| notice.code == INCOHERENT_LISTING),
            )?)
        }
    }
}

/// A listing the window may show, from the command line or the sign-in watch:
/// a label is never empty, and at most one profile is selected.
pub(crate) fn profile_list(profiles: Vec<Profile>, complete: bool) -> Result<ProfileList> {
    if profiles.iter().any(|row| row.name.is_empty())
        || profiles.iter().filter(|row| row.active).count() > 1
    {
        return Err(failure(ErrorCode::ReadFailed));
    }
    Ok(ProfileList { profiles, complete })
}

pub fn created(outcome: Outcome) -> Result<ProfileCreateResult> {
    match outcome {
        Outcome::Refused { refusal, .. } => Ok(ProfileCreateResult::Refused { refusal }),
        Outcome::Success { result, .. } => {
            #[derive(Deserialize)]
            struct Created {
                profile_name: String,
                status: String,
            }
            let result: Created =
                serde_json::from_value(result).map_err(|_| failure(ErrorCode::ReadFailed))?;
            // Anything but a profile that was created is not a creation.
            if result.status != "created" || result.profile_name.is_empty() {
                return Err(failure(ErrorCode::ReadFailed));
            }
            Ok(ProfileCreateResult::Created {
                name: result.profile_name,
            })
        }
    }
}

/// What a password change came to, as far as the window may know it.
#[derive(Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "kebab-case")]
pub enum PasswordChangeResult {
    Changed,
    Refused {
        #[serde(flatten)]
        refusal: Refusal,
    },
    /// The change was submitted and its outcome was not observed: the old
    /// password may or may not still sign in.
    Unknown,
}

pub fn password_changed(output: &Output) -> Result<PasswordChangeResult> {
    if !output.success {
        // A failure that names the submitted operation did not prove that
        // nothing changed, unless it observed no effect.
        let envelope = error_envelope(&output.stderr)?;
        let submitted = envelope
            .error
            .as_ref()
            .and_then(|error| error.context.as_ref())
            .is_some_and(|context| {
                context.contains_key("operation_id")
                    && context.get("effect").map(String::as_str) != Some("none")
            });
        if submitted {
            return Ok(PasswordChangeResult::Unknown);
        }
    }
    match decode("passphrase.change", output)? {
        Outcome::Refused { refusal } => Ok(PasswordChangeResult::Refused { refusal }),
        Outcome::Success { result, .. } => {
            #[derive(Deserialize)]
            struct Changed {
                changed: bool,
            }
            let result: Changed =
                serde_json::from_value(result).map_err(|_| failure(ErrorCode::ReadFailed))?;
            if !result.changed {
                return Err(failure(ErrorCode::ReadFailed));
            }
            Ok(PasswordChangeResult::Changed)
        }
    }
}

#[cfg(test)]
#[path = "wire_contract_tests.rs"]
mod contract_tests;

#[cfg(test)]
mod window_schema {
    use super::{SignInEnd, SignInExpiry, SignOutNotice};
    use crate::shell::host_schema::{HostSchema, assert_current};

    /// The schema the window's generated sign-in types are written from.
    const SCHEMA_FILE: &str = include_str!("sign_in.schema.json");

    #[test]
    fn the_sign_in_schema_file_is_current() {
        let mut schema = HostSchema::new();
        schema.root::<SignInEnd>();
        schema.root::<SignInExpiry>();
        schema.root::<SignOutNotice>();
        assert_current(
            SCHEMA_FILE,
            &schema.document(),
            "CADRUMO_SIGN_IN_SCHEMA_OUT",
            "src/shell/sign_in/sign_in.schema.json",
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use zeroize::Zeroizing;

    #[test]
    fn stored_presence_requires_this_windows_own_usable_person() {
        let status = || SignInStatus {
            supported: true,
            state: Presence::Present,
            active_profile: Some("Selected profile".into()),
            runtime_available: true,
            refusal: None,
            reconnecting: None,
            ended: None,
            sign_out: None,
            expired: None,
        };
        let mut blocked = status();
        blocked.require_person(
            false,
            Some(Refusal {
                code: "RECEIPT_EXPIRED".into(),
                retry_after_seconds: None,
            }),
        );
        assert_eq!(blocked.state, Presence::Present);
        assert_eq!(blocked.active_profile.as_deref(), Some("Selected profile"));
        assert!(!blocked.runtime_ready());
        assert_eq!(blocked.refusal.unwrap().code, "RECEIPT_EXPIRED");
        let mut restored = status();
        restored.require_person(true, None);
        assert!(restored.runtime_ready());
        assert!(restored.refusal.is_none());
    }

    fn output(success: bool, document: serde_json::Value) -> Output {
        let bytes = Zeroizing::new(serde_json::to_vec(&document).unwrap());
        let empty = Zeroizing::new(Vec::new());
        let (stdout, stderr) = if success {
            (bytes, empty)
        } else {
            (empty, bytes)
        };
        Output {
            success,
            stdout,
            stderr,
        }
    }

    #[test]
    fn canonical_stderr_refusals_preserve_codes_and_throttle_seconds() {
        for code in [
            "CREDENTIAL_REJECTED",
            "THROTTLED",
            "PROFILE_LOCKED",
            "runtime_unavailable",
        ] {
            let output = output(
                false,
                serde_json::json!({"schema_version":"2","command":"config.login","status":"error","active_profile":"Profile", "error":{"code":"REFUSED_CLI","context":{"reason":code,"seconds":"9"}}}),
            );
            let SignInResult::Refused { refusal } =
                login(decode("login", &output).unwrap()).unwrap()
            else {
                panic!("refusal expected")
            };
            assert_eq!(refusal.code, code);
            assert_eq!(
                refusal.retry_after_seconds,
                if code == "THROTTLED" { Some(9) } else { None }
            );
        }
    }

    #[test]
    fn a_refusal_that_names_no_command_keeps_its_code_and_an_answer_must_name_its_own() {
        let startup = serde_json::json!({"schema_version":"2","command":null,"status":"error","active_profile":null,"error":{"code":"ERROR_CALCULATIONS_REGISTRY_AUTHORITY_DESCRIPTOR_UNAVAILABLE","context":null}});
        let Outcome::Refused { refusal, .. } =
            decode("sign-in-status", &output(false, startup)).unwrap()
        else {
            panic!("refusal expected")
        };
        assert_eq!(
            refusal.code,
            "ERROR_CALCULATIONS_REGISTRY_AUTHORITY_DESCRIPTOR_UNAVAILABLE"
        );
        for (success, document) in [
            // An answer with no name, and a refusal with another command's.
            (
                true,
                serde_json::json!({"schema_version":"2","command":null,"status":"success","result":{"session_persisted":true}}),
            ),
            (
                false,
                serde_json::json!({"schema_version":"2","command":"config.logout","status":"error","error":{"code":"REFUSED_CLI","context":null}}),
            ),
        ] {
            assert!(decode("login", &output(success, document)).is_err());
        }
    }

    #[test]
    fn envelopes_require_version_command_exit_status_and_payload() {
        for document in [
            serde_json::json!({"schema_version":"1","command":"config.login","status":"success","result":{"session_persisted":true}}),
            serde_json::json!({"schema_version":"2","command":"config.logout","status":"success","result":{"session_persisted":true}}),
            serde_json::json!({"schema_version":"2","command":"config.login","status":"error","result":{"session_persisted":true}}),
            serde_json::json!({"schema_version":"2","command":"config.login","status":"success"}),
        ] {
            assert!(decode("login", &output(true, document)).is_err());
        }
    }

    #[test]
    fn login_requires_a_persisted_sign_in_and_logout_keeps_automation_unknown() {
        let signed_in = login(Outcome::Success {
            result: serde_json::json!({"session_persisted":true,"active_profile":"Profile"}),
            active_profile: None,
        })
        .unwrap();
        assert!(matches!(signed_in, SignInResult::SignedIn { .. }));
        let refused = login(Outcome::Success {
            result: serde_json::json!({"session_persisted":false,"active_profile":"Profile"}),
            active_profile: None,
        })
        .unwrap();
        assert!(matches!(refused, SignInResult::Refused { .. }));
        let signed_out = logout(Outcome::Success {
            result: serde_json::json!({"automation_enabled":null,"automation_access_remains":null,"automation_revoked":false}),
            active_profile: None,
        })
        .ok()
        .unwrap();
        assert_eq!(
            serde_json::to_value(signed_out).unwrap(),
            serde_json::json!({"remainingAccess":{"automationEnabled":null,"automationAccessRemains":null,"automationRevoked":false}})
        );
    }

    fn logout_with(fields: serde_json::Value) -> Option<serde_json::Value> {
        logout(Outcome::Success {
            result: fields,
            active_profile: None,
        })
        .ok()
        .map(|result| serde_json::to_value(result).unwrap())
    }

    #[test]
    fn logout_reports_whether_an_issued_key_can_still_admit_and_never_guesses_it() {
        // The setting a sign-out keeps and the access it leaves are separate
        // facts: a key may stay configured while admitting nothing, and the
        // other way round.
        for (enabled, remains) in [(true, true), (true, false), (false, true), (false, false)] {
            assert_eq!(
                logout_with(serde_json::json!({
                    "automation_enabled": enabled,
                    "automation_access_remains": remains,
                    "automation_revoked": false
                })),
                Some(serde_json::json!({"remainingAccess":{
                    "automationEnabled": enabled,
                    "automationAccessRemains": remains,
                    "automationRevoked": false
                }}))
            );
        }
        // Null is the product saying it could not tell. It stays null.
        assert_eq!(
            logout_with(serde_json::json!({
                "automation_enabled": null,
                "automation_access_remains": null,
                "automation_revoked": false
            })),
            Some(serde_json::json!({"remainingAccess":{
                "automationEnabled": null,
                "automationAccessRemains": null,
                "automationRevoked": false
            }}))
        );
        // A result without the field is a product that does not know the question,
        // not one that answered no. It is refused, as is any value that is not a
        // boolean or null.
        assert_eq!(
            logout_with(serde_json::json!({
                "automation_enabled": true,
                "automation_revoked": false
            })),
            None
        );
        for value in [
            serde_json::json!("false"),
            serde_json::json!(0),
            serde_json::json!(1),
            serde_json::json!([]),
        ] {
            assert_eq!(
                logout_with(serde_json::json!({
                    "automation_enabled": true,
                    "automation_access_remains": value,
                    "automation_revoked": false
                })),
                None
            );
        }
    }
}
