//! The schema the window's AEAT update types are generated from.

use super::RowSettled;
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
        .root::<Part>();
    assert_current(
        SCHEMA_FILE,
        &schema.document(),
        "CADRUMO_AEAT_SYNC_SCHEMA_OUT",
        "src/shell/aeat_sync/aeat_sync.schema.json",
    );
}
