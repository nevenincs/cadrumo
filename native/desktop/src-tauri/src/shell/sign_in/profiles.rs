//! Profile deletion relays the canonical CLI and runtime custody transaction.
//!
//! The window names a profile by the label it lists. The host asks the runtime
//! for that label's exact identity over its own connection and gives the
//! command line the identity alone, so a label the command line would read
//! differently is never passed to it and every listed profile can be deleted.
use super::{Call, SignIn, TARGET_LIMIT, failure, supported, wire};
use cadrumo_application::error::application::{ErrorCode, Result};
use cadrumo_application::runtime_client::timeout::TimeoutWait;
use serde::{Deserialize, Serialize};
use std::sync::Arc;
use tauri::State;

const REVIEW: Call = Call {
    words: &["profile", "delete"],
    leaf: "profile.delete",
    command: "config.profile.delete",
    reads: true,
    runtime: false,
    slow: false,
    // The review hands the window the identity its confirmation names.
    identifiers: true,
};
const DELETE: Call = Call {
    words: &["profile", "delete", "--yes"],
    leaf: "profile.delete",
    command: "config.profile.delete",
    reads: false,
    runtime: false,
    slow: true,
    identifiers: true,
};

#[derive(Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct DeleteReview {
    name: String,
    profile_id: String,
    digest: String,
}

#[derive(Deserialize)]
struct Fingerprint {
    digest: String,
}
#[derive(Deserialize)]
struct DeleteResult {
    profile_id: String,
    display_name: String,
    deleted: bool,
    fingerprint: Fingerprint,
    completed_at: Option<String>,
}

/// Whether `name` is text the runtime can read as a profile's name. It
/// reaches only the runtime, never a command line.
fn checked_name(name: &str) -> Result<()> {
    if name.trim().is_empty() || name.chars().count() > TARGET_LIMIT {
        return Err(failure(ErrorCode::InvalidArguments));
    }
    Ok(())
}

/// The exact identity of the profile listed as `name`. A name the runtime
/// resolves to a profile with another label, such as one differing only in
/// case, is not the listed profile.
fn listed_identity(state: &SignIn, name: &str) -> Result<String> {
    let deadline = TimeoutWait::new().deadline();
    let connection = state.connect(deadline).map_err(|refusal| {
        failure(ErrorCode::SessionUnavailable)
            .with_reason("profile_identity_unavailable")
            .caused_by(refusal)
    })?;
    let named = connection.login_target(name, deadline);
    connection.close();
    let named = named.map_err(|refusal| {
        failure(ErrorCode::SessionUnavailable)
            .with_reason("profile_identity_unavailable")
            .caused_by(refusal)
    })?;
    identity_of(name, named)
}

fn identity_of(name: &str, named: Option<(String, String)>) -> Result<String> {
    match named {
        Some((profile_id, label)) if label == name => Ok(profile_id),
        _ => Err(failure(ErrorCode::ReadFailed).with_reason("profile_identity_absent")),
    }
}

fn decoded(
    outcome: wire::Outcome,
    name: &str,
    deleted: bool,
) -> std::result::Result<DeleteResult, wire::CommandFailure> {
    match outcome {
        wire::Outcome::Refused { refusal } => Err(wire::CommandFailure::Refused(refusal)),
        wire::Outcome::Success { result, .. } => {
            let result: DeleteResult =
                serde_json::from_value(result).map_err(|_| failure(ErrorCode::ReadFailed))?;
            if result.display_name != name
                || result.deleted != deleted
                || result.completed_at.is_some() != deleted
            {
                return Err(failure(ErrorCode::ReadFailed).into());
            }
            Ok(result)
        }
    }
}

#[tauri::command]
pub async fn profile_delete_review(
    state: State<'_, Arc<SignIn>>,
    name: String,
) -> std::result::Result<DeleteReview, wire::CommandFailure> {
    if !supported() {
        return Err(failure(ErrorCode::UnsupportedPlatform).into());
    }
    checked_name(&name)?;
    let state = state.inner().clone();
    let requested = name.clone();
    let (identity, output) = super::super::blocking(move || {
        let identity = listed_identity(&state, &requested)?;
        let output = state.run(&REVIEW, Some(&identity), None)?;
        Ok((identity, output))
    })
    .await?;
    let result = decoded(output, &name, false)?;
    if result.profile_id != identity {
        return Err(failure(ErrorCode::ReadFailed).into());
    }
    reviewed(name, result).map_err(Into::into)
}

/// The review a confirmation is bound to. An identity or digest the window
/// could not send back as given, such as a masked identity, is a failed read
/// here rather than a refused confirmation later.
fn reviewed(name: String, result: DeleteResult) -> Result<DeleteReview> {
    let review = DeleteReview {
        name,
        profile_id: result.profile_id,
        digest: result.fingerprint.digest,
    };
    if !bindable(&review) {
        return Err(failure(ErrorCode::ReadFailed).with_reason("profile_identity_absent"));
    }
    Ok(review)
}

fn bindable(review: &DeleteReview) -> bool {
    review.profile_id.len() == 36
        && review
            .profile_id
            .bytes()
            .all(|b| b.is_ascii_hexdigit() || b == b'-')
        && review.digest.len() == 64
        && review.digest.bytes().all(|b| b.is_ascii_hexdigit())
}

/// Whether the person confirmed exactly the reviewed profile.
fn confirmed(review: &DeleteReview, confirmation: &str, acknowledged: bool) -> Result<()> {
    checked_name(&review.name)?;
    if !acknowledged || confirmation != review.name || !bindable(review) {
        return Err(failure(ErrorCode::InvalidArguments));
    }
    Ok(())
}

/// The options that bind the confirming call to its review.
fn binding(review: &DeleteReview) -> Vec<String> {
    vec![
        "--expected-profile-id".into(),
        review.profile_id.clone(),
        "--expected-digest".into(),
        review.digest.clone(),
    ]
}

#[tauri::command]
pub async fn profile_delete(
    state: State<'_, Arc<SignIn>>,
    review: DeleteReview,
    confirmation: String,
    acknowledged: bool,
) -> std::result::Result<(), wire::CommandFailure> {
    if !supported() {
        return Err(failure(ErrorCode::UnsupportedPlatform).into());
    }
    confirmed(&review, &confirmation, acknowledged)?;
    let state = state.inner().clone();
    // The reviewed identity names the profile; the options bind it again with
    // the content the person confirmed.
    let identity = review.profile_id.clone();
    let options = binding(&review);
    let output = super::super::blocking(move || {
        wire::decode(
            DELETE.leaf,
            &state.output_with_options(&DELETE, Some(&identity), None, &options)?,
        )
    })
    .await?;
    let result = decoded(output, &review.name, true)?;
    if result.profile_id != review.profile_id || result.fingerprint.digest != review.digest {
        return Err(failure(ErrorCode::ReadFailed).into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::super::{REVEAL_IDENTIFIERS, helper_command};
    use super::*;
    use cadrumo_application::child::ChildConfiguration;
    use std::collections::BTreeMap;
    use std::ffi::OsStr;
    use zeroize::Zeroizing;

    /// What the command line's own JSON emitter answers, from
    /// cli_contract_fixtures.py.
    fn preflight(case: &str) -> wire::Outcome {
        let fixtures: serde_json::Value =
            serde_json::from_str(include_str!("cli_contract_fixtures.json")).unwrap();
        let document = serde_json::to_vec(&fixtures[case]).unwrap();
        wire::decode(
            REVIEW.leaf,
            &super::super::process::Output {
                success: true,
                stdout: Zeroizing::new(document),
                stderr: Zeroizing::new(Vec::new()),
            },
        )
        .unwrap()
    }

    fn review_of(case: &str) -> Result<DeleteReview> {
        let result = match decoded(preflight(case), "Test profile", false) {
            Ok(result) => result,
            Err(wire::CommandFailure::Host(error)) => return Err(error),
            Err(wire::CommandFailure::Refused(_)) => panic!("a preflight is no refusal"),
        };
        reviewed("Test profile".into(), result)
    }

    fn reveals(call: &Call) -> bool {
        let image = std::env::current_exe().unwrap();
        let directory = image.parent().unwrap().to_path_buf();
        let image = ChildConfiguration::new(image, directory, BTreeMap::new()).unwrap();
        helper_command(&image, call, Some("Test profile"), false, &[])
            .get_envs()
            .any(|(name, value)| {
                name == OsStr::new(REVEAL_IDENTIFIERS) && value == Some(OsStr::new("1"))
            })
    }

    #[test]
    fn the_review_and_its_confirmation_ask_for_the_profile_identity_as_it_is() {
        assert!(reveals(&REVIEW));
        assert!(reveals(&DELETE));
    }

    #[test]
    fn a_revealed_review_is_confirmed_with_the_identity_it_observed() {
        let review = review_of("profile-delete-preflight").unwrap();
        confirmed(&review, "Test profile", true).unwrap();
        assert_eq!(
            binding(&review),
            [
                "--expected-profile-id",
                "11111111-1111-4111-8111-111111111111",
                "--expected-digest",
                &"d".repeat(64),
            ]
        );
        for (confirmation, acknowledged) in [("Test profile", false), ("test profile", true)] {
            assert_eq!(
                confirmed(&review, confirmation, acknowledged)
                    .unwrap_err()
                    .code,
                ErrorCode::InvalidArguments
            );
        }
    }

    #[test]
    fn any_listed_label_is_named_since_only_its_identity_reaches_the_command_line() {
        for name in [
            "Taller [2025] 50%",
            "%USERNAME% y Cia",
            "-guion",
            "~casa",
            " margen ",
        ] {
            checked_name(name).unwrap();
        }
        for name in ["", "   ", &"x".repeat(TARGET_LIMIT + 1)] {
            assert_eq!(
                checked_name(name).unwrap_err().code,
                ErrorCode::InvalidArguments
            );
        }
        checked_name(&"x".repeat(TARGET_LIMIT)).unwrap();
    }

    #[test]
    fn the_identity_is_taken_only_for_the_label_the_window_listed() {
        let id = "11111111-1111-4111-8111-111111111111".to_owned();
        assert_eq!(
            identity_of("Rebajas 50%", Some((id.clone(), "Rebajas 50%".into()))).unwrap(),
            id
        );
        for named in [Some((id, "rebajas 50%".to_owned())), None] {
            assert_eq!(
                identity_of("Rebajas 50%", named).unwrap_err().code,
                ErrorCode::ReadFailed
            );
        }
    }

    #[test]
    fn the_command_line_is_given_the_identity_after_the_option_terminator() {
        let image = std::env::current_exe().unwrap();
        let directory = image.parent().unwrap().to_path_buf();
        let image = ChildConfiguration::new(image, directory, BTreeMap::new()).unwrap();
        let review = review_of("profile-delete-preflight").unwrap();
        let command = helper_command(
            &image,
            &DELETE,
            Some(&review.profile_id),
            false,
            &binding(&review),
        );
        let arguments: Vec<_> = command.get_args().collect();
        assert_eq!(
            arguments[arguments.len() - 2..],
            [OsStr::new("--"), OsStr::new(&review.profile_id)]
        );
        assert!(!arguments.contains(&OsStr::new("Test profile")));
    }

    #[test]
    fn a_masked_identity_fails_the_review_instead_of_the_confirmation() {
        let error = review_of("profile-delete-preflight-masked").unwrap_err();
        assert_eq!(error.code, ErrorCode::ReadFailed);
    }
}
