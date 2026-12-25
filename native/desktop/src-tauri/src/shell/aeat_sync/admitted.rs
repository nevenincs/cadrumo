//! The registered operations the AEAT sync commands may submit: closed and
//! owned by the host. Every one reads AEAT or the local profile, or compares
//! what the profile holds, but one: opening an unread message, which the
//! person starts and accepts. None submits a return. A definition outside this list is refused before it reaches the
//! relay, and adding one is a decision of its own.
//!
//! The tests pin the list to the shipped operation contract manifest.

/// What an admitted definition may do to the profile's records.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Kind {
    /// Declares no effect that changes records.
    Read,
    /// Reads AEAT and stores what it read in the profile: an outcome that was
    /// not observed is unknown.
    Capture,
    /// The person's own act: opens at AEAT the one unread message they accepted
    /// the notice for, and stores it. No run, area or retry submits it.
    PersonAct,
    /// Establishes the AEAT session the captures read through.
    Session,
    /// Reads the profile's local AEAT access readiness; reaches no network.
    /// Its contract journals the read, so it declares an updating effect.
    Readiness,
}

/// The local read the preflight asks whether AEAT access is set up, the same
/// one the census flow asks.
pub(super) const READINESS: &str = "auth.local-read";

/// The one-step whole-history pull: the filed history, IVA balance and
/// notifications in one operation, the alternative to the per-item queue.
pub(super) const WHOLE_HISTORY: &str = "live.filed-history.pull";

/// The areas a run brings, in the fixed order they run.
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, serde::Deserialize, serde::Serialize,
)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatSyncBringArea")
)]
pub(crate) enum Area {
    Census,
    Identity,
    Notifications,
    Iva,
    Filed,
    Expedientes,
}
impl Area {
    pub(crate) const ORDER: [Area; 6] = [
        Area::Census,
        Area::Identity,
        Area::Notifications,
        Area::Iva,
        Area::Filed,
        Area::Expedientes,
    ];
    /// The definitions the area's items submit, in the order they run. The
    /// census runs through the existing census session, which has its own
    /// host commands.
    pub(super) fn definitions(self) -> &'static [&'static str] {
        match self {
            Area::Census => &[],
            Area::Identity => &["live.verify.nif-iva", "live.verify.tgvi"],
            Area::Notifications => &[
                "live.notifications.capture",
                "live.notifications.document.capture",
            ],
            Area::Iva => &["live.iva-wallet.history-capture", "live.iva-wallet.capture"],
            Area::Filed => &["live.filed-discover", "live.filed-capture.bulk"],
            Area::Expedientes => &["live.expedientes.capture.bulk"],
        }
    }
}

/// A read of AEAT the person starts for one filed declaration the status read
/// served, named as the backend offers it on the row.
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, serde::Deserialize, serde::Serialize,
)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "FiledRowAction")
)]
pub(crate) enum RowAction {
    /// The declaration read again from the AEAT register.
    Recapture,
    /// The earlier declarations its registry revision takes values from.
    Sources,
    /// The declaration's justificante.
    Receipt,
}
impl RowAction {
    pub(crate) const ALL: [RowAction; 3] =
        [RowAction::Recapture, RowAction::Sources, RowAction::Receipt];
    /// The backend's word for the action on a served row.
    pub(super) fn served(word: &str) -> Option<RowAction> {
        Some(match word {
            "recapture" => RowAction::Recapture,
            "sources" => RowAction::Sources,
            "receipt" => RowAction::Receipt,
            _ => return None,
        })
    }
    /// The definition the action submits.
    pub(super) fn definition(self) -> &'static str {
        match self {
            RowAction::Recapture => "live.filed-capture.single",
            RowAction::Sources => "live.filed-capture.source",
            RowAction::Receipt => "live.justificante.capture",
        }
    }
}

/// Every definition the commands may submit, with what it may do. Sorted, so
/// a duplicate or a missing entry is visible.
pub(super) const ADMITTED: &[(&str, Kind)] = &[
    (READINESS, Kind::Readiness),
    ("auth.session.acquire", Kind::Session),
    ("live.borrador.100.compare", Kind::Read),
    ("live.borrador.100.import", Kind::Capture),
    ("live.borrador.100.query", Kind::Read),
    ("live.borrador.100.read", Kind::Read),
    ("live.expedientes.capture.bulk", Kind::Capture),
    ("live.expedientes.latest", Kind::Read),
    ("live.expedientes.show", Kind::Read),
    ("live.filed-capture.bulk", Kind::Capture),
    ("live.filed-capture.single", Kind::Capture),
    ("live.filed-capture.source", Kind::Capture),
    ("live.filed-discover", Kind::Capture),
    (WHOLE_HISTORY, Kind::Capture),
    ("live.iva-wallet.capture", Kind::Capture),
    ("live.iva-wallet.history-capture", Kind::Capture),
    ("live.justificante.capture", Kind::Capture),
    ("live.justificante.list", Kind::Read),
    ("live.justificante.show", Kind::Read),
    ("live.notifications.capture", Kind::Capture),
    ("live.notifications.document.capture", Kind::Capture),
    ("live.notifications.document.history", Kind::Read),
    ("live.notifications.latest", Kind::Read),
    ("live.notifications.messages", Kind::Read),
    ("live.notifications.open-message", Kind::PersonAct),
    ("live.notifications.show", Kind::Read),
    ("live.sync.status", Kind::Read),
    ("live.verify.nif-iva", Kind::Capture),
    ("live.verify.tgvi", Kind::Capture),
];

/// The admitted definition named `id`, or none.
pub(super) fn admitted(id: &str) -> Option<(&'static str, Kind)> {
    ADMITTED.iter().copied().find(|(known, _)| *known == id)
}
