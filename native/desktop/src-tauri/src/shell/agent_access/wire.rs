//! The external-applications answers, read into the closed shapes the window
//! reads. Each projection is read field by field from the registered result
//! the product served: no field is defaulted, a value outside a closed set is
//! unreadable, and a field the contract does not name is dropped, never
//! forwarded. The secret reply is read only into [`KeySecret`], whose texts
//! are overwritten when it is dropped and which never formats them.
use serde::{Deserialize, Deserializer, Serialize};
use serde_json::Value;
use zeroize::Zeroize;

/// More keys than a person adds by hand; a listing beyond it is not read.
pub(super) const KEY_LIMIT: usize = 512;

/// A present member whose value may be null: missing is unreadable, not none.
fn present<'de, D: Deserializer<'de>, T: Deserialize<'de>>(
    deserializer: D,
) -> Result<Option<T>, D::Error> {
    Option::deserialize(deserializer)
}

/// A grant's or key's identifier as the product prints it: a hyphenated
/// UUID, which the product's command line reads as itself.
pub fn is_uuid(text: &str) -> bool {
    text.len() == 36
        && text.bytes().enumerate().all(|(at, byte)| match at {
            8 | 13 | 18 | 23 => byte == b'-',
            _ => byte.is_ascii_hexdigit(),
        })
}

/// How one change ended, as its terminal receipt says.
#[derive(Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AgentAccessOutcome_for_{T}")
)]
pub enum Outcome<T> {
    Completed {
        result: T,
    },
    /// Settled without changing anything: the runtime's or the product's
    /// code, and the sentence the product served for it, where it served one.
    Refused {
        code: String,
        words: Option<String>,
    },
    /// The host could not tell whether it took effect. Nothing is retried.
    Unknown,
}

/// One key as the person sees it: never its string.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "AgentKey"))]
pub struct KeySummary {
    pub key_id: String,
    pub label: String,
    pub created_at: String,
    /// When the key stops working; null for a key that never expires.
    #[serde(deserialize_with = "present")]
    pub expires_at: Option<String>,
    /// The key covers every operation an outside agent may run, now and after
    /// an upgrade adds operations.
    pub all_eligible: bool,
    /// The operations the key is narrowed to; empty for a key of every one.
    pub operations: Vec<String>,
}

/// Every key of the profile.
#[derive(Debug, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "AgentKeyList"))]
pub struct KeyList {
    pub keys: Vec<KeySummary>,
}

/// The ready-made configuration file of each supported client for the key.
/// Each contains the key, except Codex's, which names an environment value.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AgentClientConfigurations")
)]
pub struct ClientConfigurations {
    pub claude_code: String,
    pub codex: String,
    pub cursor: String,
}
impl Drop for ClientConfigurations {
    fn drop(&mut self) {
        self.claude_code.zeroize();
        self.codex.zeroize();
        self.cursor.zeroize();
    }
}

/// The kind of the one secret reply this module reads.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AgentKeySecretKind")
)]
pub enum SecretKind {
    ApiKey,
}

/// A key and its client configurations, for the window to show or copy once.
/// The host holds it only for the reply and overwrites it when dropped; the
/// window's copy of the text cannot be wiped.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AgentKeySecret")
)]
pub struct KeySecret {
    pub configurations: ClientConfigurations,
    pub key: String,
    pub key_id: String,
    pub kind: SecretKind,
}
impl Drop for KeySecret {
    fn drop(&mut self) {
        self.key.zeroize();
    }
}
/// Says that a key is there, never what it is.
impl std::fmt::Debug for KeySecret {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("KeySecret")
            .field("key_id", &self.key_id)
            .finish_non_exhaustive()
    }
}

/// A key just added, with its string for the window to show once.
#[derive(Debug, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "AgentKeyAdded"))]
pub struct Added {
    pub key: KeySummary,
    pub secret: KeySecret,
}

/// A display recorded, with the key's string for the window to show once.
#[derive(Debug, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AgentKeyDisplayed")
)]
pub struct Displayed {
    pub displayed_at: String,
    pub secret: KeySecret,
}

/// A removal settled: whether a stored key was removed.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AgentKeyRemoved")
)]
pub struct Removed {
    pub key_id: String,
    pub removed: bool,
}

/// When a new key stops working: a whole number of days after it is added,
/// a chosen instant, or never.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AgentKeyExpiry")
)]
pub enum Expiry {
    Days { days: u32 },
    Date { expires_at: String },
    None,
}

/// A key to add. `operations` null covers every operation an outside agent
/// may run; a list narrows it to those. `address` is the door address the
/// client configurations name.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AgentKeyRequest")
)]
pub struct NewKey {
    pub label: String,
    pub expiry: Expiry,
    #[serde(deserialize_with = "present")]
    pub operations: Option<Vec<String>>,
    pub address: String,
}

/// Where the door listens beyond loopback, which it always listens on while
/// the switch is on.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "DoorBind"))]
pub enum Bind {
    AllInterfaces,
    OneAddress,
    ThisComputerOnly,
}

/// The door's switch: whether it listens, where, on which port, and the
/// revision a change must name.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "DoorSwitch"))]
pub struct Switch {
    pub on: bool,
    pub bind: Bind,
    #[serde(deserialize_with = "present")]
    pub address: Option<String>,
    pub port: u16,
    pub revision: u64,
}

/// A change of the switch, against the revision the window read.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "DoorSwitchChange")
)]
pub struct SwitchChange {
    pub on: bool,
    pub bind: Bind,
    #[serde(deserialize_with = "present")]
    pub address: Option<String>,
    pub port: u16,
    pub expected_revision: u64,
}

/// `projection` read as `T`, where it names exactly `profile`.
fn of_profile<T: for<'de> Deserialize<'de>>(projection: &Value, profile: &str) -> Option<T> {
    if projection.get("profile_id")?.as_str()? != profile {
        return None;
    }
    serde_json::from_value(projection.clone()).ok()
}

#[derive(Deserialize)]
struct ListProjection {
    keys: Vec<KeySummary>,
}
#[derive(Deserialize)]
struct AddProjection {
    key: KeySummary,
}
#[derive(Deserialize)]
struct DisplayProjection {
    key_id: String,
    displayed_at: String,
}

/// `user-profile.api-key.list` for exactly `profile`, within the bound.
pub(super) fn key_list(projection: &Value, profile: &str) -> Option<KeyList> {
    let read: ListProjection = of_profile(projection, profile)?;
    let readable = read.keys.len() <= KEY_LIMIT && read.keys.iter().all(|key| is_uuid(&key.key_id));
    readable.then_some(KeyList { keys: read.keys })
}

/// The secret reply for `key_id`, read from its frame's bytes. Anything but
/// that one document is unreadable; nothing of it is kept or formatted.
/// Why it was unreadable is logged by the error's category and position
/// alone: serde's message can quote the text it read.
pub(super) fn key_secret(frame: &[u8], key_id: &str) -> Option<KeySecret> {
    let secret: KeySecret = match serde_json::from_slice(frame) {
        Ok(secret) => secret,
        Err(error) => {
            log::warn!(
                "secret reply of {} bytes unreadable: {:?} error at line {} column {}",
                frame.len(),
                error.classify(),
                error.line(),
                error.column()
            );
            return None;
        }
    };
    if secret.key_id != key_id {
        log::warn!("secret reply names another key than the result");
        return None;
    }
    if secret.key.is_empty() {
        log::warn!("secret reply carries an empty key");
        return None;
    }
    Some(secret)
}

/// `user-profile.api-key.add` for exactly `profile`, with its secret reply.
pub(super) fn added(projection: &Value, profile: &str, frame: &[u8]) -> Option<Added> {
    let read: AddProjection = of_profile(projection, profile)?;
    if !is_uuid(&read.key.key_id) {
        return None;
    }
    let secret = key_secret(frame, &read.key.key_id)?;
    Some(Added {
        key: read.key,
        secret,
    })
}

/// `user-profile.api-key.display` of exactly `key_id`, with its secret reply.
pub(super) fn displayed(
    projection: &Value,
    profile: &str,
    key_id: &str,
    frame: &[u8],
) -> Option<Displayed> {
    let read: DisplayProjection = of_profile(projection, profile)?;
    if read.key_id != key_id {
        return None;
    }
    Some(Displayed {
        displayed_at: read.displayed_at,
        secret: key_secret(frame, key_id)?,
    })
}

/// `user-profile.api-key.remove` of exactly `key_id`.
pub(super) fn removed(projection: &Value, profile: &str, key_id: &str) -> Option<Removed> {
    let read: Removed = of_profile(projection, profile)?;
    (read.key_id == key_id).then_some(read)
}

/// `user-profile.door-switch.read` or `.set` for exactly `profile`.
pub(super) fn switch(projection: &Value, profile: &str) -> Option<Switch> {
    of_profile(projection, profile)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const PROFILE: &str = "0a1b2c3d-4e5f-4a6b-9c7d-8e9f0a1b2c3d";
    const KEY: &str = "6f1b0c1e-2a3d-4e5f-8a9b-0c1d2e3f4a5b";

    fn summary() -> Value {
        json!({
            "key_id": KEY, "label": "laptop", "created_at": "2026-12-10T09:30:00Z",
            "expires_at": null, "all_eligible": true, "operations": []
        })
    }

    fn frame(key_id: &str) -> Vec<u8> {
        serde_json::to_vec(&json!({
            "configurations": {"claude_code": "{c}", "codex": "[x]", "cursor": "{u}"},
            "key": "cdk1.secret", "key_id": key_id, "kind": "api_key"
        }))
        .unwrap()
    }

    #[test]
    fn a_listing_is_read_only_for_its_profile_and_with_every_member_present() {
        let served = json!({"profile_id": PROFILE, "keys": [summary()]});
        let list = key_list(&served, PROFILE).unwrap();
        assert_eq!(list.keys[0].expires_at, None);
        assert!(list.keys[0].all_eligible);
        assert!(key_list(&served, KEY).is_none());
        let mut missing = summary();
        missing.as_object_mut().unwrap().remove("expires_at");
        let mut unknown = summary();
        unknown["key_id"] = json!("not-a-key");
        for key in [missing, unknown] {
            let served = json!({"profile_id": PROFILE, "keys": [key]});
            assert!(key_list(&served, PROFILE).is_none());
        }
        let many: Vec<Value> = (0..=KEY_LIMIT).map(|_| summary()).collect();
        assert!(key_list(&json!({"profile_id": PROFILE, "keys": many}), PROFILE).is_none());
    }

    #[test]
    fn a_field_the_contract_does_not_name_is_not_forwarded() {
        let mut key = summary();
        key["verifier"] = json!("must-not-travel");
        let served = json!({"profile_id": PROFILE, "keys": [key]});
        let sent = serde_json::to_string(&key_list(&served, PROFILE).unwrap()).unwrap();
        assert!(!sent.contains("must-not-travel"));
    }

    #[test]
    fn a_secret_reply_is_read_only_as_the_named_keys_one_document() {
        let projection = json!({"profile_id": PROFILE, "key": summary()});
        let added = added(&projection, PROFILE, &frame(KEY)).unwrap();
        assert_eq!(added.secret.key, "cdk1.secret");
        assert_eq!(added.secret.configurations.codex, "[x]");
        // Its debug form never shows the key or a configuration.
        let shown = format!("{added:?}");
        assert!(!shown.contains("cdk1.secret") && !shown.contains("{c}"));
        let other = "00000000-0000-4000-8000-000000000000";
        let mut extra: Value = serde_json::from_slice(&frame(KEY)).unwrap();
        extra["label"] = json!("laptop");
        let mut kind: Value = serde_json::from_slice(&frame(KEY)).unwrap();
        kind["kind"] = json!("password");
        let mut bare: Value = serde_json::from_slice(&frame(KEY)).unwrap();
        bare.as_object_mut().unwrap().remove("configurations");
        for bad in [
            frame(other),
            serde_json::to_vec(&extra).unwrap(),
            serde_json::to_vec(&kind).unwrap(),
            serde_json::to_vec(&bare).unwrap(),
            b"not json".to_vec(),
        ] {
            assert!(key_secret(&bad, KEY).is_none());
        }
    }

    #[test]
    fn a_display_and_a_removal_must_name_the_key_asked_about() {
        let display =
            json!({"profile_id": PROFILE, "key_id": KEY, "displayed_at": "2026-12-10T10:00:00Z"});
        assert_eq!(
            displayed(&display, PROFILE, KEY, &frame(KEY))
                .unwrap()
                .displayed_at,
            "2026-12-10T10:00:00Z"
        );
        let other = "00000000-0000-4000-8000-000000000000";
        assert!(displayed(&display, PROFILE, other, &frame(other)).is_none());
        let removal = json!({"profile_id": PROFILE, "key_id": KEY, "removed": true});
        assert!(removed(&removal, PROFILE, KEY).unwrap().removed);
        assert!(removed(&removal, PROFILE, other).is_none());
    }

    #[test]
    fn the_switch_is_read_with_its_closed_bind_and_a_present_address() {
        let served = json!({"profile_id": PROFILE, "on": true, "bind": "one_address",
            "address": "192.0.2.10", "port": 47100, "revision": 3});
        assert_eq!(
            switch(&served, PROFILE).unwrap(),
            Switch {
                on: true,
                bind: Bind::OneAddress,
                address: Some("192.0.2.10".into()),
                port: 47100,
                revision: 3
            }
        );
        let mut bind = served.clone();
        bind["bind"] = json!("everywhere");
        let mut missing = served.clone();
        missing.as_object_mut().unwrap().remove("address");
        for bad in [bind, missing] {
            assert!(switch(&bad, PROFILE).is_none());
        }
    }

    #[test]
    fn identifiers_are_hyphenated_uuids_and_nothing_else() {
        assert!(is_uuid(KEY) && is_uuid(&KEY.to_uppercase()));
        for bad in [
            "",
            "--help",
            "6f1b0c1e2a3d4e5f8a9b0c1d2e3f4a5b",
            "{6f1b0c1e-2a3d-4e5f-8a9b-0c1d2e3f4a5b}",
        ] {
            assert!(!is_uuid(bad), "{bad:?}");
        }
    }
}
