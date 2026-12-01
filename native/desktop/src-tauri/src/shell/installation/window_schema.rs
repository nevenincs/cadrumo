//! The schema the window's Instalación host types are generated from.
//!
//! The catalogue, the act's outcome and the documents an act and its read-back
//! send are the command line's served models, relayed unchanged: the schema
//! names their generated window types rather than retyping them.

use super::ActAnswer;
use crate::shell::host_schema::{HostSchema, assert_current, command, method, served};
use schemars::{Schema, SchemaGenerator};
use serde_json::{Value, json};

/// The schema the window's generated types are written from.
const SCHEMA_FILE: &str = include_str!("installation.schema.json");

pub fn outcome(_: &mut SchemaGenerator) -> Schema {
    served("InstallationOutcome")
}

#[test]
fn the_installation_schema_file_is_current() {
    let mut schema = HostSchema::new();
    let language = schema.of::<Option<String>>();
    let text = schema.of::<String>();
    let copy = schema.of::<Option<String>>();
    let catalogue = Value::from(served("InstallationCatalogue"));
    let run = schema.record(
        "InstallationRun",
        "One act as the window sends it. The host reads the act, its confirmation, \
         its language and whether it hands out a code as headers, and the document \
         as the call's raw body.",
        vec![
            ("act", None, served("InstallationAct").into()),
            (
                "confirmed",
                Some("Sent confirmed, after the person saw its preview."),
                json!({"type": "boolean"}),
            ),
            (
                "handsOver",
                Some("The catalogue says the act hands out a recovery code."),
                json!({"type": "boolean"}),
            ),
            ("language", None, json!({"type": "string"})),
            ("document", None, served("InstallationActDocument").into()),
        ],
    );
    let answer = schema.of::<ActAnswer>();
    schema.port(
        "InstallationPort",
        "The Instalación port: the runtime's sessionless installation acts, as the \
         command line serves them. A form and any password travel once, as the raw \
         body of the call that runs the act; a recovery code the act hands out comes \
         back once to be shown, and the person's copy goes back once as the raw body \
         of the read-back.",
        vec![
            method(
                "catalogue",
                "Every act the runtime serves, worded in `language`.",
                vec![("language", text)],
                catalogue.clone(),
            ),
            method(
                "run",
                "Runs one act and answers how it settled, or the code it hands out.",
                vec![("request", run)],
                answer.clone(),
            ),
            method(
                "readBack",
                "The person's copy of a handed-out code, or null to decline it.",
                vec![("copy", copy)],
                answer.clone(),
            ),
        ],
    );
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
                catalogue,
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
