//! The schema the window's setup types are generated from.

use super::DesktopSetup;
use super::wire::{ModelDownload, Refused, Removal};
use crate::shell::host_schema::{HostSchema, assert_current, command};

/// The schema the window's generated setup types are written from.
const SCHEMA_FILE: &str = include_str!("setup.schema.json");

#[test]
fn the_setup_schema_file_is_current() {
    let mut schema = HostSchema::new();
    schema
        .root::<DesktopSetup>()
        .root::<Refused>()
        .root::<Removal>()
        .root::<ModelDownload>();
    let item = schema.of::<String>();
    let resume = schema.of::<bool>();
    let reinstall = schema.of::<Option<bool>>();
    let download = schema.of::<Option<ModelDownload>>();
    let answer = schema.of::<DesktopSetup>();
    schema.commands(
        "SetupStartCommand",
        "The arguments `desktop_setup_start` takes, as the host's command declares them; \
         the window's start options choose among them.",
        vec![command(
            "desktop_setup_start",
            "Plans setup of one item. `resume` approves again the unchanged plan approved \
             before; `reinstall` installs the local AI's downloaded program afresh; \
             `download` names one model to download.",
            Some(vec![
                ("item", item),
                ("resume", resume),
                ("reinstall", reinstall),
                ("download", download),
            ]),
            answer,
        )],
    );
    assert_current(
        SCHEMA_FILE,
        &schema.document(),
        "CADRUMO_SETUP_SCHEMA_OUT",
        "src/shell/setup/setup.schema.json",
    );
}
