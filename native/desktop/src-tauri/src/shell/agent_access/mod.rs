//! The external-applications section of Settings: the signed-in person's keys
//! for agents outside Cadrumo, and the network door's switch, bind and port.
//!
//! Each command submits one registered operation as the person, on the
//! profile relay the window's own runtime session holds, for exactly the
//! profile the window names, and answers how it settled. The runtime accepts
//! these acts only from a person's session on the verified desktop, so no
//! command line, TUI or agent reaches them. Nothing is retried.
//!
//! A key reaches the host only at add and at display, on the one-shot secret
//! frame the runtime writes after the result to this connection alone. The
//! host reads it into a buffer that is overwritten when dropped, hands it to
//! the window once in the command's answer, and never logs, keeps or formats
//! it. The window's copy of the text cannot be wiped.
#[cfg(test)]
mod window_schema;
pub(crate) mod wire;

use super::relay::{self, Failure, Result, protocol};
use super::user_profile::ProfileHost;
use crate::agent::person::{HeldPerson, PersonEvent};
use crate::external_agents::{ExternalAgents, Listening, SwitchedOff};
use cadrumo_application::runtime_client::connection::SecretReply;
use serde_json::{Value, json};
use std::{sync::Arc, time::Duration};
use tauri::State;
use wire::{Added, Displayed, KeyList, NewKey, Outcome, Removed, Switch, SwitchChange};

/// How long a command waits for the profile's relay before it is refused.
const ADMISSION_LIMIT: Duration = Duration::from_secs(15);

const KEY_ADD: &str = "user-profile.api-key.add";
const KEY_LIST: &str = "user-profile.api-key.list";
const KEY_DISPLAY: &str = "user-profile.api-key.display";
const KEY_REMOVE: &str = "user-profile.api-key.remove";
const SWITCH_READ: &str = "user-profile.door-switch.read";
const SWITCH_SET: &str = "user-profile.door-switch.set";

fn invalid() -> Failure {
    Failure::new("invalid")
}

/// How a submitted operation settled, before its result is read. A
/// succeeded act that left a secret reply carries it.
enum Settled {
    Succeeded(Value, Option<SecretReply>),
    Refused { code: String, words: Option<String> },
    Unknown,
}

/// A change whose outcome the host cannot tell, logged with why: never with
/// anything the result or its secret reply carried.
fn unknown(definition: &str, cause: &str) -> Settled {
    log::warn!("{definition}: outcome unknown: {cause}");
    Settled::Unknown
}

/// What a lost answer means: a change may have happened, a read did not.
fn lost(definition: &str, mutation: bool, cause: &str) -> Result<Settled> {
    if mutation {
        Ok(unknown(definition, cause))
    } else {
        log::warn!("{definition}: no answer: {cause}");
        Err(Failure::new("unavailable"))
    }
}

/// A submission the relay did not take, or whose answer it lost.
fn not_submitted(definition: &str, failure: Failure) -> Result<Settled> {
    match failure.code {
        "unknown" => Ok(unknown(
            definition,
            "the relay lost the submission's answer",
        )),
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

/// The settled result with the secret reply the runtime wrote after it, or
/// why it could not be read: the relay's closed code.
async fn secret_result(
    person: &HeldPerson,
    operation: String,
    definition: &'static str,
) -> std::result::Result<(Value, SecretReply), String> {
    let person = person.clone();
    super::blocking(move || Ok(relay::lock(&person).secret_result(&operation, definition)))
        .await
        .unwrap_or_else(|_| Err("the blocking read did not finish".to_owned()))
}

/// Submits `payload` for `definition` and follows it to its terminal
/// receipt. With `secret`, a succeeded act's result is read with the one
/// secret reply it left; without it, by the relay's ordinary read.
/// `serial`, the lock the submission is made under, is held to the end for a
/// mutation and given up once a read is taken; a read not settled in time is
/// abandoned.
async fn settle(
    events: &mut tokio::sync::broadcast::Receiver<PersonEvent>,
    person: &HeldPerson,
    definition: &'static str,
    payload: Value,
    mutation: bool,
    secret: bool,
    serial: Option<tokio::sync::MutexGuard<'_, ()>>,
) -> Result<Settled> {
    let subject = relay::subject(&relay::profile_of(person).await?);
    let submitted = relay::submit(person, definition, &subject, payload, mutation).await;
    let _serial = serial.filter(|_| mutation);
    let operation = match submitted {
        Ok(operation) => operation,
        Err(failure) => return not_submitted(definition, failure),
    };
    let relayed = relay::Relayed {
        person,
        operation,
        definition,
        subject,
    };
    let followed = tokio::time::timeout(
        relay::SETTLE_LIMIT,
        relay::follow(events, &relayed, |_| false),
    )
    .await;
    let p = match followed {
        Ok(Ok(p)) => p,
        Ok(Err(failure)) => {
            return lost(
                definition,
                mutation,
                &format!("following it failed: {}", failure.code),
            );
        }
        Err(_) => {
            if !mutation {
                relay::abandon(&relayed).await;
            }
            return lost(definition, mutation, "it did not settle in time");
        }
    };
    if p["terminal_condition"] == "succeeded" {
        if secret {
            return match secret_result(person, relayed.operation.clone(), definition).await {
                Ok((document, reply)) => Ok(Settled::Succeeded(
                    document["projection"].clone(),
                    Some(reply),
                )),
                Err(code) => lost(
                    definition,
                    mutation,
                    &format!("its result with the secret reply was not read: {code}"),
                ),
            };
        }
        return match relay::result(&relayed).await {
            Ok(document) => Ok(Settled::Succeeded(document["projection"].clone(), None)),
            Err(failure) => lost(
                definition,
                mutation,
                &format!(
                    "its result was not read: {}",
                    failure.reason.as_deref().unwrap_or(failure.code)
                ),
            ),
        };
    }
    if p["effect"] != "none" {
        let effect = p["effect"].as_str().unwrap_or("unnamed");
        let condition = p["terminal_condition"].as_str().unwrap_or("unnamed");
        return Ok(unknown(
            definition,
            &format!("it ended {condition} with effect {effect}"),
        ));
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

/// Submits one operation for `profile`, serialised with every other profile
/// operation, and answers how it settled.
async fn run(
    host: &ProfileHost,
    profile: &str,
    definition: &'static str,
    payload: Value,
    mutation: bool,
    secret: bool,
) -> Result<Settled> {
    if !wire::is_uuid(profile) {
        return Err(invalid());
    }
    let (serial, person) = tokio::time::timeout(ADMISSION_LIMIT, async {
        let serial = host.serial().await;
        let person = host.person(Some(profile)).await?;
        Ok::<_, Failure>((serial, person))
    })
    .await
    .map_err(|_| protocol())??;
    let mut events = host.sign_in().person_events();
    settle(
        &mut events,
        &person,
        definition,
        payload,
        mutation,
        secret,
        Some(serial),
    )
    .await
}

/// The answer to a read: its result, or the reason it has none.
fn known<T>(settled: Settled, read: impl FnOnce(&Value) -> Option<T>) -> Result<T> {
    match settled {
        Settled::Succeeded(projection, _) => read(&projection).ok_or_else(protocol),
        Settled::Refused { .. } => Err(Failure::new("refused")),
        Settled::Unknown => Err(Failure::new("unavailable")),
    }
}

/// The outcome of a change, its result read by `read` with the secret reply
/// it left, where it left one. A result that does not say what the change
/// asked is unknown: the change did take effect.
fn outcome<T>(
    definition: &str,
    settled: Settled,
    read: impl FnOnce(&Value, Option<&[u8]>) -> Option<T>,
) -> Outcome<T> {
    match settled {
        Settled::Succeeded(projection, reply) => {
            let secret = reply.as_ref().map(|reply| &reply[..]);
            let length = secret.map(<[u8]>::len);
            match read(&projection, secret) {
                Some(result) => Outcome::Completed { result },
                None => {
                    let reply = length.map_or("no secret reply".to_owned(), |length| {
                        format!("a secret reply of {length} bytes")
                    });
                    unknown(
                        definition,
                        &format!("its result, with {reply}, did not read as the contract"),
                    );
                    Outcome::Unknown
                }
            }
        }
        Settled::Refused { code, words } => Outcome::Refused { code, words },
        Settled::Unknown => Outcome::Unknown,
    }
}

fn key_payload(profile: &str, key_id: &str) -> Result<Value> {
    if !wire::is_uuid(key_id) {
        return Err(invalid());
    }
    Ok(json!({"profile_id": profile, "key_id": key_id.to_ascii_lowercase()}))
}

pub fn commands<R: tauri::Runtime>() -> crate::app::Commands<R> {
    crate::app::commands![
        agent_keys_list,
        agent_key_add,
        agent_key_display,
        agent_key_remove,
        door_switch_read,
        door_switch_set,
        door_switch_off_attached,
        door_listening
    ]
}

/// Every key of the profile, expired ones included. Reading changes nothing.
#[tauri::command]
pub async fn agent_keys_list(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
) -> Result<KeyList> {
    let settled = run(
        &host,
        &profile,
        KEY_LIST,
        json!({"profile_id": profile}),
        false,
        false,
    )
    .await?;
    known(settled, |projection| wire::key_list(projection, &profile))
}

/// Adds a key as one act of the person's, and answers it with its string and
/// client configurations for the window to show once.
#[tauri::command]
pub async fn agent_key_add(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    request: NewKey,
) -> Result<Outcome<Added>> {
    let payload = json!({
        "profile_id": profile,
        "label": request.label,
        "expiry": request.expiry,
        "operations": request.operations,
        "address": request.address,
    });
    let settled = run(&host, &profile, KEY_ADD, payload, true, true).await?;
    Ok(outcome(KEY_ADD, settled, |projection, reply| {
        wire::added(projection, &profile, reply?)
    }))
}

/// Shows one key again. The runtime records the display; the answer carries
/// the key's string and client configurations for the window to show once.
#[tauri::command]
pub async fn agent_key_display(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    key_id: String,
    address: String,
) -> Result<Outcome<Displayed>> {
    let mut payload = key_payload(&profile, &key_id)?;
    payload["address"] = json!(address);
    let key_id = key_id.to_ascii_lowercase();
    let settled = run(&host, &profile, KEY_DISPLAY, payload, true, true).await?;
    Ok(outcome(KEY_DISPLAY, settled, |projection, reply| {
        wire::displayed(projection, &profile, &key_id, reply?)
    }))
}

/// Removes one key; its sessions end with it. Sent only once the person
/// confirmed it.
#[tauri::command]
pub async fn agent_key_remove(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    key_id: String,
    confirmed: bool,
) -> Result<Outcome<Removed>> {
    let payload = key_payload(&profile, &key_id)?;
    if !confirmed {
        return Err(invalid());
    }
    let key_id = key_id.to_ascii_lowercase();
    let settled = run(&host, &profile, KEY_REMOVE, payload, true, false).await?;
    Ok(outcome(KEY_REMOVE, settled, |projection, _| {
        wire::removed(projection, &profile, &key_id)
    }))
}

/// The door's switch, bind and port. Reading changes nothing.
#[tauri::command]
pub async fn door_switch_read(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
) -> Result<Switch> {
    let settled = run(
        &host,
        &profile,
        SWITCH_READ,
        json!({"profile_id": profile}),
        false,
        false,
    )
    .await?;
    known(settled, |projection| wire::switch(projection, &profile))
}

/// Turns the door on or off, or changes its bind or port, against the
/// revision the window read.
#[tauri::command]
pub async fn door_switch_set(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    change: SwitchChange,
) -> Result<Outcome<Switch>> {
    let payload = json!({
        "profile_id": profile,
        "on": change.on,
        "bind": change.bind,
        "address": change.address,
        "port": change.port,
        "expected_revision": change.expected_revision,
    });
    let settled = run(&host, &profile, SWITCH_SET, payload, true, false).await?;
    Ok(outcome(SWITCH_SET, settled, |projection, _| {
        wire::switch(projection, &profile)
    }))
}

/// Turns the door off on this application's attach, whoever is signed in,
/// including nobody. Off is the one change the attach may make.
#[tauri::command]
pub async fn door_switch_off_attached(
    agents: State<'_, Arc<ExternalAgents>>,
) -> Result<Outcome<Switch>> {
    let agents = agents.inner().clone();
    let switched = super::blocking(move || Ok(agents.switch_off())).await?;
    switched_off(switched)
}

/// Whether this application's door holds its port, as the door last said.
#[tauri::command]
pub fn door_listening(agents: State<'_, Arc<ExternalAgents>>) -> Listening {
    agents.listening()
}

/// The outcome of a switch-off on the attach. A record that does not read as
/// the switch is unknown: the change was answered.
fn switched_off(switched: SwitchedOff) -> Result<Outcome<Switch>> {
    match switched {
        SwitchedOff::Switched(record) => Ok(serde_json::from_value(Value::Object(record))
            .map_or_else(
                |_| {
                    unknown("door switch-off", "the answer did not read as the switch");
                    Outcome::Unknown
                },
                |result| Outcome::Completed { result },
            )),
        SwitchedOff::Refused(code) => Ok(Outcome::Refused { code, words: None }),
        SwitchedOff::Unheard => {
            unknown("door switch-off", "the attach lost the answer");
            Ok(Outcome::Unknown)
        }
        SwitchedOff::NotAttached => Err(Failure::new("unavailable")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn succeeded(projection: Value, reply: Option<&[u8]>) -> Settled {
        Settled::Succeeded(
            projection,
            reply.map(|bytes| SecretReply::new(bytes.to_vec())),
        )
    }

    #[test]
    fn a_change_whose_result_or_secret_cannot_be_read_is_an_outcome_unheard() {
        let profile = "0a1b2c3d-4e5f-4a6b-9c7d-8e9f0a1b2c3d";
        let projection = json!({"profile_id": profile, "key": {
            "key_id": "6f1b0c1e-2a3d-4e5f-8a9b-0c1d2e3f4a5b", "label": "laptop",
            "created_at": "2026-12-10T09:30:00Z", "expires_at": null,
            "all_eligible": true, "operations": []
        }});
        // A succeeded add whose secret frame never arrived took effect all the same.
        let read =
            |projection: &Value, reply: Option<&[u8]>| wire::added(projection, profile, reply?);
        assert_eq!(
            serde_json::to_value(outcome(KEY_ADD, succeeded(projection.clone(), None), read))
                .unwrap(),
            json!({"kind": "unknown"})
        );
        assert_eq!(
            serde_json::to_value(outcome(KEY_ADD, succeeded(projection, Some(b"{}")), read))
                .unwrap(),
            json!({"kind": "unknown"})
        );
        let refused = Settled::Refused {
            code: "person_act_required".into(),
            words: None,
        };
        assert_eq!(
            serde_json::to_value(outcome(KEY_ADD, refused, read)).unwrap(),
            json!({"kind": "refused", "code": "person_act_required", "words": null})
        );
    }

    /// The key acts' settled results and secret frames exactly as the
    /// runtime writes them to the window's connection, produced by its own
    /// models; the key in them is synthetic.
    const KEY_SECRET_VECTORS: &str =
        include_str!("../../../../../application/tests/data/api-key-secret-reply-vectors.json");

    #[test]
    fn an_add_and_a_display_read_the_runtimes_own_result_and_secret_frame_as_completed() {
        let vectors: Value = serde_json::from_str(KEY_SECRET_VECTORS).unwrap();
        let profile = vectors["profile_id"].as_str().unwrap();
        let settled = |act: &str| {
            let vector = &vectors[act];
            let secret = vector["secret"].as_str().unwrap().as_bytes();
            assert_eq!(
                vector["projected"]["secret_byte_count"].as_u64(),
                Some(secret.len() as u64)
            );
            // As `settle` hands it on: the result document's projection.
            succeeded(
                vector["projected"]["document"]["projection"].clone(),
                Some(secret),
            )
        };
        let key_id = vectors["add"]["key_id"].as_str().unwrap();
        let added = outcome(KEY_ADD, settled("add"), |projection, reply| {
            wire::added(projection, profile, reply?)
        });
        let Outcome::Completed { result: added } = added else {
            panic!("the add did not read as completed");
        };
        assert_eq!(added.key.key_id, key_id);
        assert_eq!(added.secret.key_id, key_id);
        assert!(added.secret.key.starts_with("cdk1_"));
        assert!(
            added
                .secret
                .configurations
                .claude_code
                .contains(&added.secret.key)
        );
        assert!(!added.secret.configurations.codex.is_empty());
        assert!(
            added
                .secret
                .configurations
                .cursor
                .contains(&added.secret.key)
        );
        let displayed = outcome(KEY_DISPLAY, settled("display"), |projection, reply| {
            wire::displayed(projection, profile, key_id, reply?)
        });
        let Outcome::Completed { result: displayed } = displayed else {
            panic!("the display did not read as completed");
        };
        assert_eq!(displayed.secret.key_id, key_id);
        // The window's answer carries the key only inside its secret member.
        let answered = serde_json::to_value(&displayed).unwrap();
        assert_eq!(answered["secret"]["kind"], "api_key");
        assert!(!format!("{displayed:?}").contains(&displayed.secret.key));
    }

    #[test]
    fn a_lost_or_refused_read_is_no_answer_and_a_lost_change_is_unknown() {
        assert_eq!(
            lost(KEY_LIST, false, "lost").err().unwrap().code,
            "unavailable"
        );
        assert!(matches!(lost(KEY_ADD, true, "lost"), Ok(Settled::Unknown)));
        let mut refusal = Failure::new("refused");
        refusal.reason = Some("person_act_required".into());
        assert!(matches!(
            not_submitted(KEY_ADD, refusal),
            Ok(Settled::Refused { code, .. }) if code == "person_act_required"
        ));
        assert!(matches!(
            not_submitted(KEY_ADD, Failure::new("unknown")),
            Ok(Settled::Unknown)
        ));
    }

    #[test]
    fn a_key_is_named_by_a_uuid_the_runtime_reads_as_itself() {
        let profile = "0a1b2c3d-4e5f-4a6b-9c7d-8e9f0a1b2c3d";
        let key = "6F1B0C1E-2A3D-4E5F-8A9B-0C1D2E3F4A5B";
        assert_eq!(
            key_payload(profile, key).unwrap()["key_id"],
            key.to_ascii_lowercase()
        );
        for bad in ["", "all", "--help", "6f1b0c1e-2a3d-4e5f-8a9b-0c1d2e3f4a5*"] {
            assert_eq!(key_payload(profile, bad).err().unwrap().code, "invalid");
        }
    }

    #[test]
    fn a_switch_off_on_the_attach_answers_the_switch_or_why_not() {
        let record = json!({
            "on": false, "bind": "all_interfaces", "address": null, "port": 23745, "revision": 4
        });
        assert_eq!(
            switched_off(SwitchedOff::Switched(record.as_object().unwrap().clone())).unwrap(),
            Outcome::Completed {
                result: Switch {
                    on: false,
                    bind: wire::Bind::AllInterfaces,
                    address: None,
                    port: 23745,
                    revision: 4
                }
            }
        );
        // An answer that does not read as the switch still changed it.
        assert_eq!(
            switched_off(SwitchedOff::Switched(serde_json::Map::new())).unwrap(),
            Outcome::Unknown
        );
        assert_eq!(
            switched_off(SwitchedOff::Refused("peer_untrusted".into())).unwrap(),
            Outcome::Refused {
                code: "peer_untrusted".into(),
                words: None
            }
        );
        assert_eq!(
            switched_off(SwitchedOff::Unheard).unwrap(),
            Outcome::Unknown
        );
        assert_eq!(
            switched_off(SwitchedOff::NotAttached).unwrap_err().code,
            "unavailable"
        );
    }
}
