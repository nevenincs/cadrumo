//! The schema the window's Instalación host types are generated from.

use super::ActAnswer;
use crate::shell::host_schema::{HostSchema, assert_current, command};

/// The schema the window's generated types are written from.
const SCHEMA_FILE: &str = include_str!("installation.schema.json");

#[test]
fn the_installation_schema_file_is_current() {
    let mut schema = HostSchema::new();
    let language = schema.of::<Option<String>>();
    let served = schema.of::<serde_json::Value>();
    let answer = schema.of::<ActAnswer>();
    schema.commands(
        "InstallationCommands",
        "The installation commands as the host declares them. An act and its read-back \
         take the exact document the command line reads as a raw body; the act, its \
         confirmation, its language and whether it hands out a code travel as headers.",
        vec![
            command(
                "installation_catalogue",
                "Every act the runtime serves, with its form and wording, in `language`.",
                Some(vec![("language", language)]),
                served,
            ),
            command(
                "installation_act",
                "Runs one act from its form and answers how it settled, or the code it \
                 hands out.",
                None,
                answer.clone(),
            ),
            command(
                "installation_recovery_read_back",
                "Writes the person's copy of the handed-out code back, or declines it with \
                 an empty body, and answers how the act settled.",
                None,
                answer,
            ),
        ],
    );
    assert_current(
        SCHEMA_FILE,
        &schema.document(),
        "CADRUMO_INSTALLATION_SCHEMA_OUT",
        "src/shell/installation/installation.schema.json",
    );
}
