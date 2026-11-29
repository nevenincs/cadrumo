//! The registered operations the AEAT access commands may submit: closed and
//! owned by the host. Each one reads or changes what the profile keeps on
//! this computer to sign in to the AEAT, or represents someone there; none
//! reaches the AEAT. A definition outside this list is refused before it
//! reaches the relay, and adding one is a decision of its own.
//!
//! The tests pin the list to the shipped operation contract manifest.

/// What an admitted definition may do to the profile's records.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Kind {
    /// Declares no effect that changes records.
    Read,
    /// Reads local state, but its contract journals the read, so it declares
    /// an updating effect. An outcome that was not observed is still a read.
    JournaledRead,
    /// Changes what the profile keeps: an outcome that was not observed is
    /// unknown, and nothing is retried.
    Change,
    /// Changes what the profile keeps from a secret the runtime takes on its
    /// secret frame, never in the request.
    SecretChange,
}
impl Kind {
    /// May change records: an outcome that was not observed is unknown.
    pub(super) fn mutation(self) -> bool {
        matches!(self, Kind::Change | Kind::SecretChange)
    }
}

pub(super) const LOCAL_READ: &str = "auth.local-read";
pub(super) const LOGOUT: &str = "auth.session.logout";
pub(super) const RESET: &str = "auth.session.reset";
pub(super) const SOURCE_REGISTER: &str = "auth.certificate.source.register";
pub(super) const SOURCE_LIST: &str = "auth.certificate.source.list";
pub(super) const SOURCE_SELECT: &str = "auth.certificate.source.select";
pub(super) const SOURCE_CHECK: &str = "auth.certificate.source.check";
pub(super) const SOURCE_REMOVE: &str = "auth.certificate.source.remove";
pub(super) const SECRET_SET: &str = "auth.certificate.secret.set";
pub(super) const SECRET_REMOVE: &str = "auth.certificate.secret.remove";
pub(super) const APODERADO_CONFIGURE: &str = "auth.apoderado.configure";
pub(super) const APODERADO_STATUS: &str = "auth.apoderado.status";
pub(super) const APODERADO_CLEAR: &str = "auth.apoderado.clear";
pub(super) const APODERADO_CHECK: &str = "auth.apoderado.check";
pub(super) const PHONE_STATE_REPORT: &str = "auth.diagnostics.phone-state-report";

/// Every definition the commands may submit, with what it may do. Sorted, so
/// a duplicate or a missing entry is visible.
pub(super) const ADMITTED: &[(&str, Kind)] = &[
    (APODERADO_CHECK, Kind::Read),
    (APODERADO_CLEAR, Kind::Change),
    (APODERADO_CONFIGURE, Kind::SecretChange),
    (APODERADO_STATUS, Kind::Read),
    (SECRET_REMOVE, Kind::Change),
    (SECRET_SET, Kind::SecretChange),
    (SOURCE_CHECK, Kind::Read),
    (SOURCE_LIST, Kind::Read),
    (SOURCE_REGISTER, Kind::Change),
    (SOURCE_REMOVE, Kind::Change),
    (SOURCE_SELECT, Kind::Change),
    (PHONE_STATE_REPORT, Kind::Change),
    (LOCAL_READ, Kind::JournaledRead),
    (LOGOUT, Kind::Change),
    (RESET, Kind::Change),
];

/// The admitted definition named `id`, or none.
pub(super) fn admitted(id: &str) -> Option<(&'static str, Kind)> {
    ADMITTED.iter().copied().find(|(known, _)| *known == id)
}
