use super::admitted::{self, ADMITTED, Kind};
use super::*;
use std::collections::{BTreeMap, BTreeSet};
use tauri::ipc::InvokeBody;

/// A file of the checkout, found above the crate.
fn checkout(relative: &str) -> String {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .map(|directory| directory.join(relative))
        .find(|candidate| candidate.is_file())
        .unwrap_or_else(|| panic!("{relative} is above the crate"));
    std::fs::read_to_string(path).unwrap()
}

/// Each shipped definition's contract, by id.
fn contracts() -> BTreeMap<String, Value> {
    let manifest: Value = serde_json::from_str(&checkout(
        "src/cadrumo/_data/operations/contract_manifest.json",
    ))
    .unwrap();
    manifest["operations"]
        .as_array()
        .unwrap()
        .iter()
        .map(|entry| {
            let contract = entry["contract"].clone();
            (
                contract["definition_id"].as_str().unwrap().to_owned(),
                contract,
            )
        })
        .collect()
}

#[test]
fn the_admitted_list_is_sorted_and_names_each_definition_once() {
    let ids: Vec<&str> = ADMITTED.iter().map(|(id, _)| *id).collect();
    let mut sorted = ids.clone();
    sorted.sort_unstable();
    sorted.dedup();
    assert_eq!(ids, sorted);
    assert_eq!(ids.len(), 15);
}

#[test]
fn every_admitted_definition_is_a_shipped_contract_of_the_kind_it_is_admitted_as() {
    let contracts = contracts();
    for (id, kind) in ADMITTED.iter().copied() {
        let contract = contracts
            .get(id)
            .unwrap_or_else(|| panic!("{id} is not in the manifest"));
        let effects: BTreeSet<&str> = contract["permitted_effects"]
            .as_array()
            .unwrap()
            .iter()
            .map(|effect| effect.as_str().unwrap())
            .collect();
        let changes = effects.iter().any(|e| matches!(*e, "updated" | "partial"));
        assert_eq!(changes, kind != Kind::Read, "{id}: {effects:?}");
        assert_eq!(
            contract["ephemeral_secret_required"],
            kind == Kind::SecretChange,
            "{id}"
        );
        assert_eq!(contract["cancellation"], "unsupported", "{id}");
        assert_eq!(contract["interaction_kinds"], json!([]), "{id}");
    }
}

#[test]
fn the_list_holds_only_local_auth_operations() {
    for (id, _) in ADMITTED {
        assert!(id.starts_with("auth."), "{id}");
        assert!(
            !["acquire", "submit", "filing", "present", "live"]
                .iter()
                .any(|word| id.contains(word)),
            "{id} reaches beyond the profile's local access state"
        );
    }
}

#[test]
fn a_settled_change_whose_result_does_not_say_what_was_asked_is_unknown_and_a_read_is_refused() {
    let settled = || Settled::Succeeded(json!({"profile_id":"other"}));
    assert_eq!(
        outcome::<()>(settled(), true, |_| None).unwrap(),
        Outcome::Unknown
    );
    assert_eq!(
        outcome::<()>(settled(), false, |_| None).unwrap_err().code,
        "unavailable"
    );
    assert_eq!(
        outcome(settled(), true, |_| Some(7)).unwrap(),
        Outcome::Completed { result: 7 }
    );
    let refused = Settled::Refused {
        code: "REFUSED_APODERADO_UNKNOWN_SCOPE".into(),
        words: Some("That scope is not in the catalogue.".into()),
    };
    assert_eq!(
        outcome::<()>(refused, true, |_| None).unwrap(),
        Outcome::Refused {
            code: "REFUSED_APODERADO_UNKNOWN_SCOPE".into(),
            words: Some("That scope is not in the catalogue.".into()),
        }
    );
    assert_eq!(
        outcome::<()>(Settled::Unknown, false, |_| None).unwrap(),
        Outcome::Unknown
    );
    assert_eq!(
        known::<()>(Settled::Unknown, |_| None).unwrap_err().code,
        "unavailable"
    );
    let refused_read = Settled::Refused {
        code: "x".into(),
        words: None,
    };
    assert_eq!(
        known::<()>(refused_read, |_| None).unwrap_err().code,
        "refused"
    );
}

#[test]
fn an_outcome_reaches_the_window_tagged_by_its_kind() {
    let refused: Outcome<()> = Outcome::Refused {
        code: "C".into(),
        words: None,
    };
    assert_eq!(
        serde_json::to_value(refused).unwrap(),
        json!({"kind":"refused","code":"C","words":null})
    );
    assert_eq!(
        serde_json::to_value(Outcome::<()>::Unknown).unwrap(),
        json!({"kind":"unknown"})
    );
    assert_eq!(
        serde_json::to_value(Outcome::Completed {
            result: Cleared { cleared: true }
        })
        .unwrap(),
        json!({"kind":"completed","result":{"cleared":true}})
    );
}

#[test]
fn a_lost_or_refused_submission_is_unknown_for_a_change_and_unavailable_for_a_read() {
    assert_eq!(lost(true).unwrap(), Settled::Unknown);
    assert_eq!(lost(false).unwrap_err().code, "unavailable");
    let mut refused = Failure::new("refused");
    refused.reason = Some("profile_mismatch".into());
    assert_eq!(
        not_submitted(refused).unwrap(),
        Settled::Refused {
            code: "profile_mismatch".into(),
            words: None
        }
    );
    let mut lost_read = Failure::new("refused");
    lost_read.reason = Some("unavailable".into());
    assert_eq!(not_submitted(lost_read).unwrap_err().code, "unavailable");
    assert_eq!(
        not_submitted(Failure::new("unknown")).unwrap(),
        Settled::Unknown
    );
    assert_eq!(
        not_submitted(Failure::new("invalid")).unwrap_err().code,
        "invalid"
    );
}

#[test]
fn a_removal_runs_only_when_the_window_says_the_person_confirmed_it() {
    assert!(confirmed(true).is_ok());
    assert_eq!(confirmed(false).unwrap_err().code, "invalid");
}

const PROFILE_ID: &str = "11111111-1111-4111-8111-111111111111";

fn raw(text: &str) -> InvokeBody {
    InvokeBody::Raw(text.as_bytes().to_vec())
}

#[test]
fn a_password_is_read_from_exactly_its_three_fields_and_never_shown() {
    let body = json!({"profile_id":PROFILE_ID,"name":"main","password":"hunter2 \"q\""});
    let read = password(&raw(&body.to_string())).unwrap();
    assert_eq!(
        (read.profile_id.as_str(), read.name.as_str()),
        (PROFILE_ID, "main")
    );
    assert_eq!(read.secret.as_str(), "hunter2 \"q\"");
    let shown = format!("{read:?}");
    assert!(shown.contains("main") && !shown.contains("hunter2"));
    for refused in [
        json!({"profile_id":PROFILE_ID,"name":"main","password":""}),
        json!({"profile_id":PROFILE_ID,"name":"","password":"x"}),
        json!({"profile_id":PROFILE_ID,"name":"main"}),
        json!({"profile_id":PROFILE_ID,"name":"main","password":"x","extra":1}),
        json!({"profile_id":PROFILE_ID,"name":"main","password":7}),
        json!(["x"]),
    ] {
        assert_eq!(
            password(&raw(&refused.to_string())).unwrap_err().code,
            "invalid",
            "{refused}"
        );
    }
    assert_eq!(
        password(&InvokeBody::Json(body)).unwrap_err().code,
        "invalid"
    );
    let long = "x".repeat(SECRET_BODY_LIMIT);
    let over = json!({"profile_id":PROFILE_ID,"name":"main","password":long});
    assert_eq!(
        password(&raw(&over.to_string())).unwrap_err().code,
        "invalid"
    );
}

#[test]
fn a_representation_is_read_from_exactly_its_fields_and_never_shows_whom_it_names() {
    let body = json!({"profile_id":PROFILE_ID,"language":"es",
        "scope_tokens":["GC0001"],"represented_nif":"12345678Z"});
    let read = representation(&raw(&body.to_string())).unwrap();
    assert_eq!(read.scope_tokens, vec!["GC0001".to_owned()]);
    assert_eq!(read.language, "es");
    assert_eq!(read.secret.as_str(), "12345678Z");
    assert!(!format!("{read:?}").contains("12345678Z"));
    let too_many: Vec<String> = (0..=SCOPE_TOKENS_LIMIT).map(|i| format!("S{i}")).collect();
    for refused in [
        json!({"profile_id":PROFILE_ID,"language":"es","scope_tokens":["GC0001"],"represented_nif":""}),
        json!({"profile_id":PROFILE_ID,"language":"es","scope_tokens":[],"represented_nif":"1"}),
        json!({"profile_id":PROFILE_ID,"language":"es","scope_tokens":[""],"represented_nif":"1"}),
        json!({"profile_id":PROFILE_ID,"language":"es","scope_tokens":[1],"represented_nif":"1"}),
        json!({"profile_id":PROFILE_ID,"language":"es","scope_tokens":too_many,"represented_nif":"1"}),
        json!({"profile_id":PROFILE_ID,"language":"de","scope_tokens":["GC0001"],"represented_nif":"1"}),
        json!({"profile_id":PROFILE_ID,"scope_tokens":["GC0001"],"represented_nif":"1"}),
        json!({"profile_id":PROFILE_ID,"language":"es","scope_tokens":["GC0001"],
            "represented_nif":"1","more":true}),
    ] {
        assert_eq!(
            representation(&raw(&refused.to_string())).unwrap_err().code,
            "invalid",
            "{refused}"
        );
    }
}

#[test]
fn the_session_read_is_answered_only_for_the_profile_asked_and_its_known_states() {
    let read = |profile: &str, state: &str| {
        json!({"profile_id":profile,"kind":"test",
            "test":{"provider":"clave_movil","persisted_session_state":state}})
    };
    assert_eq!(
        session_read(&read(PROFILE_ID, "expired"), PROFILE_ID),
        Some(SessionRead {
            provider: "clave_movil".into(),
            persisted_session_state: SessionState::Expired
        })
    );
    assert_eq!(session_read(&read("other", "live"), PROFILE_ID), None);
    assert_eq!(
        session_read(&read(PROFILE_ID, "sideways"), PROFILE_ID),
        None
    );
    let mut status = read(PROFILE_ID, "live");
    status["kind"] = "status".into();
    assert_eq!(session_read(&status, PROFILE_ID), None);
}

#[test]
fn a_teardown_result_is_read_only_for_the_profile_it_names() {
    let result = json!({"bucket_id":PROFILE_ID,"providers":["certificate"],
        "removed_sessions":1,"cleared_provider_configuration":true,"cleared_locks":0,
        "removed_certificate_sources":2,"removed_certificate_secrets":3});
    let read: ResetResult = teardown_result(&result, PROFILE_ID).unwrap();
    assert_eq!(read.removed_certificate_secrets, 3);
    assert!(teardown_result::<ResetResult>(&result, "other").is_none());
}

#[test]
fn a_certificate_result_is_read_only_for_the_profile_and_source_it_names() {
    let mutation = json!({"profile_id":PROFILE_ID,"result":{"name":"main",
        "certificate_path":"C:/certs/main.pfx","active":true,"removed":false}});
    assert!(certificate_result::<SourceMutation>(&mutation, PROFILE_ID, Some("main")).is_some());
    assert!(certificate_result::<SourceMutation>(&mutation, PROFILE_ID, Some("other")).is_none());
    assert!(certificate_result::<SourceMutation>(&mutation, "other", Some("main")).is_none());
    let list = json!({"profile_id":PROFILE_ID,"result":{"active_source":"main","sources":[
        {"name":"main","certificate_path":"C:/certs/main.pfx","friendly_name":"",
         "active":true,"registered_at":"2026-11-29T10:00:00Z","has_secret":true}]}});
    let read: CertificateList = certificate_result(&list, PROFILE_ID, None).unwrap();
    assert!(read.sources[0].has_secret);
}

#[test]
fn the_apoderado_read_answers_the_redacted_nif_only_and_the_scopes_in_the_language_asked() {
    let projection = json!({"profile_id":PROFILE_ID,"operation_id":"auth.apoderado.status",
        "outcome":"completed","effect":"none","status":{
            "bucket_id":PROFILE_ID,"configured":true,"represented_nif":"12345678Z",
            "represented_nif_display":"····678Z","granted_scopes":["GC0001"],
            "catalogue_version":"2026.1","configured_at":"2026-11-29T10:00:00Z",
            "scope_catalogue":{"catalogue_version":"2026.1","language":"ca",
                "scopes":[{"code":"GC0001","label":"Consulta"}]}}});
    let read = apoderado_read(&projection, PROFILE_ID, "ca").unwrap();
    let sent = serde_json::to_string(&read).unwrap();
    assert!(!sent.contains("12345678Z"), "{sent}");
    assert!(sent.contains("····678Z") && sent.contains("Consulta"));
    assert!(apoderado_read(&projection, PROFILE_ID, "es").is_none());
    assert!(apoderado_read(&projection, "other", "ca").is_none());
    let mut other = projection.clone();
    other["operation_id"] = "auth.apoderado.clear".into();
    assert!(apoderado_read(&other, PROFILE_ID, "ca").is_none());

    let configured = json!({"profile_id":PROFILE_ID,"operation_id":"auth.apoderado.configure",
        "outcome":"completed","effect":"updated","configuration":{"bucket_id":PROFILE_ID,
            "represented_nif":"12345678Z","represented_nif_display":"····678Z",
            "granted_scopes":["GC0001"],"configured_at":"2026-11-29T10:00:00Z"}});
    let read = apoderado_configuration(&configured, PROFILE_ID).unwrap();
    assert!(!serde_json::to_string(&read).unwrap().contains("12345678Z"));
}

#[test]
fn a_diagnostic_reason_is_worded_only_in_the_language_the_window_asked() {
    let row = |language: Value, words: Value| {
        json!({"diagnostic_id":"diag-1","reason":"post_auth_landing_timeout",
            "reason_words":words,"reason_words_language":language,
            "captured_at":"2026-05-28T10:00:00Z","auth_mode":"non_qr","html_captured":true,
            "screenshot_captured":false,"phone_state":"app_did_not_prompt",
            "phone_state_source":"operator_report","url":"https://example.invalid/x"})
    };
    let listing = |rows: Vec<Value>| json!({"profile_id":PROFILE_ID,"kind":"diagnostics_list","diagnostics_rows":rows});
    let read = diagnostic_rows(
        &listing(vec![
            row(json!("hu"), json!("Az AEAT ...")),
            row(json!(null), json!(null)),
            row(json!("en"), json!("AEAT did not ...")),
        ]),
        PROFILE_ID,
        "hu",
    )
    .unwrap();
    assert_eq!(read[0].reason_words.as_deref(), Some("Az AEAT ..."));
    assert_eq!(read[1].reason_words, None);
    assert_eq!(read[2].reason_words, None);
    assert_eq!(read[0].phone_state, Some(PhoneState::AppDidNotPrompt));
    assert!(
        !serde_json::to_string(&read)
            .unwrap()
            .contains("example.invalid")
    );
    assert!(diagnostic_rows(&listing(vec![]), "other", "hu").is_none());
}

mod relayed {
    use super::super::super::scripted::{OPERATION, PROFILE, holder, observed, resulted, step};
    use super::*;

    fn subject() -> String {
        format!("profile:{PROFILE}")
    }
    fn submitted() -> Value {
        json!({"kind":"operation_submitted","operation_id":OPERATION})
    }
    fn terminal(definition: &str, extra: Value) -> Value {
        observed(definition, &subject(), "terminal", extra)
    }
    async fn settled(
        steps: Vec<Value>,
        definition: &str,
        secret: Option<&mut Zeroizing<String>>,
    ) -> Result<Settled> {
        let held = holder(move |_| steps.clone());
        let mut events = held.events.subscribe();
        settle(
            &mut events,
            &held.person,
            definition,
            json!({"profile_id":PROFILE}),
            secret,
            None,
        )
        .await
    }

    #[tokio::test]
    async fn a_password_goes_to_the_runtime_on_its_secret_frame_and_is_taken_from_the_host() {
        let definition = admitted::SECRET_SET;
        let result = json!({"profile_id":PROFILE,"result":{"name":"main","has_secret":true,
            "rotated":false,"removed":false}});
        let steps = vec![
            step(
                "operation_secret_submit",
                json!([
                    ["definition_id", definition],
                    ["subject_ref", subject()],
                    ["payload.profile_id", PROFILE],
                    ["secret", "pa\"ss"]
                ]),
                submitted(),
                false,
            ),
            step(
                "operation_observe",
                json!([["operation_id", OPERATION]]),
                terminal(
                    definition,
                    json!({"terminal_condition":"succeeded","effect":"updated"}),
                ),
                false,
            ),
            step(
                "operation_result",
                json!([["operation_id", OPERATION]]),
                resulted(definition, result.clone()),
                false,
            ),
        ];
        let mut secret = Zeroizing::new(String::from("pa\"ss"));
        let answer = settled(steps, definition, Some(&mut secret)).await.unwrap();
        assert!(secret.is_empty(), "the host keeps no copy of the password");
        assert_eq!(answer, Settled::Succeeded(result));
    }

    #[tokio::test]
    async fn a_refusal_carries_its_served_code_and_words() {
        let definition = admitted::APODERADO_CHECK;
        let code = "REFUSED_APODERADO_LIVE_CHECK_UNAVAILABLE";
        let steps = vec![
            step(
                "operation_submit",
                json!([["definition_id", definition]]),
                submitted(),
                false,
            ),
            step(
                "operation_observe",
                json!([]),
                terminal(
                    definition,
                    json!({"terminal_condition":"refused","effect":"none","refusal_ref":code}),
                ),
                false,
            ),
            step(
                "operation_result",
                json!([]),
                resulted(
                    definition,
                    json!({"refusal_words":"The live check is not available."}),
                ),
                false,
            ),
        ];
        assert_eq!(
            settled(steps, definition, None).await.unwrap(),
            Settled::Refused {
                code: code.into(),
                words: Some("The live check is not available.".into())
            }
        );
    }

    #[tokio::test]
    async fn a_change_that_may_have_taken_effect_is_unknown_and_a_lost_read_is_unavailable() {
        let interrupted = vec![
            step("operation_submit", json!([]), submitted(), false),
            step(
                "operation_observe",
                json!([]),
                terminal(
                    admitted::RESET,
                    json!({"terminal_condition":"failed","effect":"unknown"}),
                ),
                false,
            ),
        ];
        assert_eq!(
            settled(interrupted, admitted::RESET, None).await.unwrap(),
            Settled::Unknown
        );
        let lost_change = vec![step(
            "operation_submit",
            json!([]),
            json!({"kind":"operation_refused","code":"unavailable"}),
            false,
        )];
        assert_eq!(
            settled(lost_change.clone(), admitted::LOGOUT, None)
                .await
                .unwrap(),
            Settled::Unknown
        );
        assert_eq!(
            settled(lost_change, admitted::SOURCE_LIST, None)
                .await
                .unwrap_err()
                .code,
            "unavailable"
        );
        let refused = vec![step(
            "operation_submit",
            json!([]),
            json!({"kind":"operation_refused","code":"profile_mismatch"}),
            false,
        )];
        assert_eq!(
            settled(refused, admitted::SOURCE_REMOVE, None)
                .await
                .unwrap(),
            Settled::Refused {
                code: "profile_mismatch".into(),
                words: None
            }
        );
    }

    #[tokio::test]
    async fn a_definition_outside_the_list_or_a_secret_it_does_not_take_is_never_submitted() {
        assert_eq!(
            settled(vec![], "auth.session.acquire", None)
                .await
                .unwrap_err()
                .code,
            "unavailable"
        );
        let mut secret = Zeroizing::new(String::from("x"));
        assert_eq!(
            settled(vec![], admitted::SOURCE_SELECT, Some(&mut secret))
                .await
                .unwrap_err()
                .code,
            "unavailable"
        );
        assert_eq!(secret.as_str(), "x");
        assert_eq!(
            settled(vec![], admitted::SECRET_SET, None)
                .await
                .unwrap_err()
                .code,
            "unavailable"
        );
    }
}
