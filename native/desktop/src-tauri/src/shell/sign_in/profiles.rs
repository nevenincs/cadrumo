//! Profile deletion relays the canonical CLI and runtime custody transaction.
use super::{Call, SignIn, failure, label, supported, wire};
use cadrumo_application::error::application::{ErrorCode, Result};
use serde::{Deserialize, Serialize};
use std::sync::Arc;
use tauri::{State, http::HeaderMap};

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

fn checked_name(name: &str) -> Result<()> {
    // Reuse the exact label rules without accepting paths or shell expansion.
    let encoded: String = name
        .as_bytes()
        .iter()
        .map(|byte| format!("%{byte:02X}"))
        .collect();
    let mut headers = HeaderMap::new();
    headers.insert(
        super::PROFILE_HEADER,
        encoded
            .parse()
            .map_err(|_| failure(ErrorCode::InvalidArguments))?,
    );
    label(&headers)?;
    Ok(())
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
    let output = super::super::blocking(move || state.run(&REVIEW, Some(&requested), None)).await?;
    let result = decoded(output, &name, false)?;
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
    let requested = review.name.clone();
    let options = binding(&review);
    let output = super::super::blocking(move || {
        wire::decode(
            DELETE.leaf,
            &state.output_with_options(&DELETE, Some(&requested), None, &options)?,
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
    fn a_masked_identity_fails_the_review_instead_of_the_confirmation() {
        let error = review_of("profile-delete-preflight-masked").unwrap_err();
        assert_eq!(error.code, ErrorCode::ReadFailed);
    }
}
