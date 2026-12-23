//! The schema the window's external-applications types are generated from.

use super::wire::{Added, Displayed, KeyList, NewKey, Outcome, Removed, Switch, SwitchChange};
use super::*;
use crate::external_agents::Listening;
use crate::shell::host_schema::{
    HostSchema, assert_current, catalogued, command, confirmed, method,
};
use std::collections::BTreeSet;

/// The schema the window's generated types are written from.
const SCHEMA_FILE: &str = include_str!("agent_access.schema.json");
/// Where a refreshed schema is written, when set to an absolute path.
const WRITE_TO: &str = "CADRUMO_DESKTOP_AGENT_ACCESS_SCHEMA_OUT";
const OUTCOME: &str = "AgentAccessOutcome";

fn schema() -> String {
    let mut schema = HostSchema::new();
    schema
        .instance::<Outcome<Added>, Added>(OUTCOME, "Result")
        .instance::<Outcome<Displayed>, Displayed>(OUTCOME, "Result")
        .instance::<Outcome<Removed>, Removed>(OUTCOME, "Result")
        .instance::<Outcome<Switch>, Switch>(OUTCOME, "Result");
    let text = schema.of::<String>();
    let flag = schema.of::<bool>();
    let list = schema.of::<KeyList>();
    let request = schema.of::<NewKey>();
    let change = schema.of::<SwitchChange>();
    let state = schema.of::<Switch>();
    let listening = schema.of::<Listening>();
    let added = schema.of::<Outcome<Added>>();
    let displayed = schema.of::<Outcome<Displayed>>();
    let removed = schema.of::<Outcome<Removed>>();
    let switched = schema.of::<Outcome<Switch>>();
    let profile = || ("profile", text.clone());
    schema.port(
        "AgentAccessPort",
        "The host's commands for the external-applications section. Each names the exact \
         signed-in profile, submits one registered act of the person's and answers how it \
         settled; nothing is retried. A read rejects with `{ code }`. A key's string and \
         client configurations arrive only in the answer to an add or a display, once.",
        vec![
            method(
                "keys",
                "Every key of the profile.",
                vec![profile()],
                list.clone(),
            ),
            method(
                "addKey",
                "Adds a key and answers it with its string, once.",
                vec![profile(), ("request", request.clone())],
                added.clone(),
            ),
            method(
                "displayKey",
                "Shows one key again, recorded, with its string, once.",
                vec![
                    profile(),
                    ("keyId", text.clone()),
                    ("address", text.clone()),
                ],
                displayed.clone(),
            ),
            method(
                "removeKey",
                "Removes one key; its sessions end with it.",
                vec![
                    profile(),
                    ("keyId", text.clone()),
                    ("confirmed", confirmed()),
                ],
                removed.clone(),
            ),
            method(
                "doorSwitch",
                "The door's switch, bind and port.",
                vec![profile()],
                state.clone(),
            ),
            method(
                "setDoorSwitch",
                "Changes the switch, bind or port against the revision read.",
                vec![profile(), ("change", change.clone())],
                switched.clone(),
            ),
            method(
                "switchDoorOffAttached",
                "Turns the door off on the application's attach, whoever is signed in.",
                vec![],
                switched.clone(),
            ),
            method(
                "doorListening",
                "Whether this application's door holds its port, as the door last said.",
                vec![],
                listening.clone(),
            ),
        ],
    );
    let args = |items: crate::shell::host_schema::Arguments| Some(items);
    schema.commands(
        "AgentAccessCommands",
        "The host's commands for the external-applications section, part of `HostCommands`. \
         A read rejects with `{ code }` (`not_signed_in`, `refused`, `invalid` or \
         `unavailable`). A change resolves with how it ended, which is never retried. A \
         removal is refused as `invalid` unless `confirmed`.",
        vec![
            command("agent_keys_list", "", args(vec![profile()]), list),
            command(
                "agent_key_add",
                "The answer carries the key and its client configurations; the host keeps neither.",
                args(vec![profile(), ("request", request)]),
                added,
            ),
            command(
                "agent_key_display",
                "The answer carries the key and its client configurations; the host keeps neither.",
                args(vec![
                    profile(),
                    ("keyId", text.clone()),
                    ("address", text.clone()),
                ]),
                displayed,
            ),
            command(
                "agent_key_remove",
                "",
                args(vec![
                    profile(),
                    ("keyId", text.clone()),
                    ("confirmed", flag),
                ]),
                removed,
            ),
            command("door_switch_read", "", args(vec![profile()]), state),
            command(
                "door_switch_set",
                "",
                args(vec![profile(), ("change", change)]),
                switched.clone(),
            ),
            command(
                "door_switch_off_attached",
                "Off is the one change the attach may make; it needs no sign-in.",
                None,
                switched,
            ),
            command(
                "door_listening",
                "It needs no sign-in, and `door-listening-changed` says when to ask again.",
                None,
                listening,
            ),
        ],
    );
    schema.document()
}

#[test]
fn the_catalogue_lists_exactly_the_registered_commands() {
    let registered: BTreeSet<String> = commands::<tauri::test::MockRuntime>()
        .names()
        .iter()
        .map(|name| name.to_string())
        .collect();
    let listed: BTreeSet<String> = catalogued(&schema()).into_iter().collect();
    assert_eq!(listed, registered);
}

#[test]
fn the_agent_access_schema_file_is_current() {
    assert_current(
        SCHEMA_FILE,
        &schema(),
        WRITE_TO,
        "src/shell/agent_access/agent_access.schema.json",
    );
}
