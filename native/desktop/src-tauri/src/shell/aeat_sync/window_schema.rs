//! The schema the window's AEAT update types are generated from.

use super::RowSettled;
use super::messages::MessageOpened;
use super::rows::ActionView;
use super::run::Part;
use super::scope::Scope;
use crate::shell::host_schema::{HostSchema, assert_current};

/// The schema the window's generated types are written from.
const SCHEMA_FILE: &str = include_str!("aeat_sync.schema.json");

#[test]
fn the_aeat_sync_schema_file_is_current() {
    let mut schema = HostSchema::new();
    schema
        .root::<Scope>()
        .root::<ActionView>()
        .root::<RowSettled>()
        .root::<Part>()
        .root::<MessageOpened>();
    assert_current(
        SCHEMA_FILE,
        &schema.document(),
        "CADRUMO_AEAT_SYNC_SCHEMA_OUT",
        "src/shell/aeat_sync/aeat_sync.schema.json",
    );
}

/// The schema the window's generated Borrador guide types are written from.
const BORRADOR_GUIDE_FILE: &str = include_str!("borrador_guide.schema.json");

#[test]
fn the_borrador_guide_schema_file_is_current() {
    use super::{BorradorFile, BorradorImported};
    use crate::shell::host_schema::method;
    let mut schema = HostSchema::new();
    let text = schema.of::<String>();
    let year = schema.of::<u16>();
    let picked = schema.of::<Option<BorradorFile>>();
    let imported = schema.of::<BorradorImported>();
    schema.port(
        "BorradorGuidePort",
        "The host side of the guide to a Renta draft. Opening the page uses the \
         shell's system browser; the PDF reaches the profile only through the \
         import.",
        vec![
            method(
                "pickBorrador",
                "Null when the person closes the dialog without choosing.",
                vec![],
                picked,
            ),
            method(
                "importBorrador",
                "Imports the chosen PDF, named by its token, for the filing `year` the \
                 person chose among the served ones. An import the host could not \
                 settle is a rejection with `{ code: \"unknown\" }`.",
                vec![("profile", text.clone()), ("file", text), ("year", year)],
                imported,
            ),
        ],
    );
    assert_current(
        BORRADOR_GUIDE_FILE,
        &schema.document(),
        "CADRUMO_BORRADOR_GUIDE_SCHEMA_OUT",
        "src/shell/aeat_sync/borrador_guide.schema.json",
    );
}
