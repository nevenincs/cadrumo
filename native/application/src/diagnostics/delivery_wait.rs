//! Waiting for the diagnostic writer without expecting any particular speed of it.
//!
//! One source for every test that reads what the writer delivered: the library's own tests,
//! this crate's integration tests and the tests of the crates that embed it, the last two
//! through the `diagnostics-test-support` feature.

use super::Diagnostics;
use std::time::Duration;

/// How long the writer may complete nothing and enter no stage before it is taken to be hung.
/// Opening a log file has been seen to stall for over 30 s while the machine was saturated, so
/// this is far beyond any stall that ends.
const STALL: Duration = Duration::from_secs(180);

/// Returns once the writer has delivered everything recorded before the call.
///
/// A writer on a busy machine is slow, not wrong, so this waits for as long as it keeps
/// working. It fails only when the writer has completed nothing and entered no stage for
/// `STALL`, and then names the stage it is held in and where its last batch spent its time.
pub fn delivered(diagnostics: &Diagnostics) {
    assert!(
        diagnostics.drain_logs(STALL),
        "log writer made no progress for {STALL:?}: {:?}",
        diagnostics.log_delivery_status()
    );
}
