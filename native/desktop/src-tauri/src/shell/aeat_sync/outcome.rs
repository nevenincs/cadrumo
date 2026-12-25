//! The one closed table that reads how an admitted operation settled: its
//! terminal condition, effect and refusal code, and its result's typed
//! counts, as one closed outcome. Codes stay here; the window is served
//! the outcome and a closed reason only.
use serde::Serialize;
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

/// The refusal a live capture settles with when the AEAT session it read
/// through has ended: the run pauses for a new sign-in.
pub(crate) const SESSION_ENDED: &str = "REFUSED_APPLICATION_LIVE_AEAT_SESSION_ENDED";

/// Refusals that say the profile's AEAT access is not set up or not enough.
const NO_ACCESS: [&str; 5] = [
    "REFUSED_APPLICATION_LIVE_NIF_IVA_CERTIFICATE_REQUIRED",
    "REFUSED_AUTH_CERTIFICATE_SOURCE_NOT_FOUND",
    "REFUSED_AUTH_LOGIN_PRECONDITION",
    "REFUSED_AUTH_PROVIDER_NOT_CONFIGURED",
    "REFUSED_CLAVE_CREDENTIALS_INCOMPLETE",
];
/// Refusals that say something the read needs is not there now.
const UNAVAILABLE: [&str; 1] = ["REFUSED_BROWSER_NOT_READY"];

/// Why an item did not bring anything, as the window words it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatSyncReason")
)]
pub(crate) enum Reason {
    SessionEnded,
    NoAccess,
    Unavailable,
    Refused,
    Other,
    /// The backend serves the read as not offered for the profile's sign-in
    /// method.
    SignInMethod,
    /// The backend serves no declaration period for the read to target.
    NoPeriod,
    /// Part of what the read covers was kept and part failed.
    Partly,
}

/// How an item settled.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) enum Outcome {
    Brought,
    /// Something was kept and some of what the read covers failed.
    Partial,
    NothingFound,
    Failed(Reason),
    /// The backend served the read as not available now, so nothing was
    /// asked of AEAT. Never resumed or retried.
    NotAvailable(Reason),
    /// Not observed: it may have been brought. Never retried by the host.
    #[default]
    Unknown,
}

/// What a brought item added or found different, where its result says.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct Counts {
    pub(crate) new: u64,
    pub(crate) changed: u64,
}

/// A refusal code as its closed reason.
pub(crate) fn reason(code: Option<&str>) -> Reason {
    match code {
        Some(SESSION_ENDED) => Reason::SessionEnded,
        Some(code) if NO_ACCESS.contains(&code) => Reason::NoAccess,
        Some(code) if UNAVAILABLE.contains(&code) => Reason::Unavailable,
        _ => Reason::Refused,
    }
}

/// How the terminal projection `p` settled before its result is read: a
/// success needs its result, anything else is decided here. A refusal or
/// failure that may have written something is unknown.
pub(crate) fn terminal(p: &Value) -> Option<Outcome> {
    if p["terminal_condition"] == "succeeded" {
        return None;
    }
    // A capture may end its session part way, after earlier parts were kept,
    // and one that may write reports that before it reads: only an ended
    // session that kept nothing is read again on resume. Either pauses the
    // run, which [`session_ended`] tells apart from the item's outcome.
    if p["effect"] != "none" {
        return Some(Outcome::Unknown);
    }
    if p["refusal_ref"] == SESSION_ENDED {
        return Some(Outcome::Failed(Reason::SessionEnded));
    }
    Some(match p["terminal_condition"].as_str() {
        Some("refused") => Outcome::Failed(reason(p["refusal_ref"].as_str())),
        Some("failed" | "cancelled" | "interrupted") => Outcome::Failed(Reason::Other),
        _ => Outcome::Unknown,
    })
}

/// Whether the terminal projection `p` settled because its AEAT session
/// ended: the run pauses there for a new sign-in, whatever the item's outcome.
pub(crate) fn session_ended(p: &Value) -> bool {
    p["terminal_condition"] != "succeeded" && p["refusal_ref"] == SESSION_ENDED
}

fn count(value: &Value) -> Option<u64> {
    value.as_u64()
}

/// The succeeded result `document` of `definition` as an outcome and its
/// counts. A document that does not read as its definition's result is
/// unknown: the capture ran, and what it kept was not observed.
pub(crate) fn succeeded(definition: &str, document: &Value) -> (Outcome, Counts) {
    let unknown = (Outcome::Unknown, Counts::default());
    let found = |any: bool| {
        if any {
            Outcome::Brought
        } else {
            Outcome::NothingFound
        }
    };
    match definition {
        "live.verify.nif-iva" | "live.verify.tgvi" => {
            // A verdict is what the check brings; an unknown verdict is a
            // check that got no answer.
            match document["verdict"].as_str() {
                Some("valid" | "invalid") => (Outcome::Brought, Counts::default()),
                Some("unknown") => (Outcome::Failed(Reason::Unavailable), Counts::default()),
                _ => unknown,
            }
        }
        "live.notifications.capture" => match count(&document["row_count"]) {
            Some(rows) => (found(rows > 0), Counts::default()),
            None => unknown,
        },
        "live.iva-wallet.history-capture" => {
            let (Some(captured), Some(calculated), Some(failed)) = (
                count(&document["captured_count"]),
                count(&document["calculation_observation_count"]),
                count(&document["failed_declaration_count"]),
            ) else {
                return unknown;
            };
            let outcome = if failed > 0 {
                Outcome::Failed(Reason::Other)
            } else {
                found(captured + calculated > 0)
            };
            (
                outcome,
                Counts {
                    new: captured,
                    changed: 0,
                },
            )
        }
        "live.filed-capture.bulk" => {
            let (Some(captured), Some(failed), Some(conflicts), Some(pairs)) = (
                count(&document["captured_count"]),
                count(&document["failed_count"]),
                count(&document["filing_evidence_conflict_count"]),
                document["pair_outcomes"].as_array(),
            ) else {
                return unknown;
            };
            // Rows read that the profile already held are found, not new.
            let rows: u64 = pairs
                .iter()
                .filter_map(|pair| count(&pair["row_count"]))
                .sum();
            let outcome = if failed > 0 {
                Outcome::Failed(Reason::Other)
            } else {
                found(captured > 0 || rows > 0)
            };
            (
                outcome,
                Counts {
                    new: captured,
                    changed: conflicts,
                },
            )
        }
        "live.filed-capture.single" | "live.filed-capture.source" => {
            let (Some(captured), Some(reached), Some(calculated), Some(stamped), Some(conflicts)) = (
                count(&document["captured_count"]),
                count(&document["reached_count"]),
                count(&document["calculation_observation_count"]),
                count(&document["filing_evidence_stamped_count"]),
                count(&document["filing_evidence_conflict_count"]),
            ) else {
                return unknown;
            };
            // A declaration reached that the profile already held is found, not new.
            (
                found(captured + reached + calculated + stamped > 0),
                Counts {
                    new: captured,
                    changed: conflicts,
                },
            )
        }
        "live.justificante.capture" => {
            // A capture that settled keeps the receipt it fetched; one AEAT does
            // not show is refused before it settles.
            match (
                document["snapshot_id"].as_str(),
                document["filing_evidence_stamped"].as_bool(),
            ) {
                (Some(_), Some(_)) => (Outcome::Brought, Counts::default()),
                _ => unknown,
            }
        }
        "live.justificante.list" => match count(&document["total"]) {
            Some(rows) => (found(rows > 0), Counts::default()),
            None => unknown,
        },
        "live.justificante.show" => match document["snapshot_id"].as_str() {
            Some(_) => (Outcome::Brought, Counts::default()),
            None => unknown,
        },
        "live.iva-wallet.capture" | "live.notifications.document.history" => {
            let key = if definition == "live.iva-wallet.capture" {
                "row_count"
            } else {
                "count"
            };
            match count(&document[key]) {
                Some(rows) => (found(rows > 0), Counts::default()),
                None => unknown,
            }
        }
        "live.expedientes.capture.bulk" => {
            // A register read keeps a fresh snapshot of every declaration it
            // lists: the result names how many are listed, not which are new.
            let (Some(_), Some(declarations), Some(failed)) = (
                count(&document["captured_snapshot_count"]),
                count(&document["declaration_count"]),
                count(&document["failed_count"]),
            ) else {
                return unknown;
            };
            let outcome = if failed > 0 {
                Outcome::Failed(Reason::Other)
            } else {
                found(declarations > 0)
            };
            (outcome, Counts::default())
        }
        "live.expedientes.latest" => match &document["snapshot_id"] {
            Value::Null if document["bucket_id"].is_string() => {
                (Outcome::NothingFound, Counts::default())
            }
            Value::String(_) => (
                found(count(&document["declaration_count"]).unwrap_or(0) > 0),
                Counts::default(),
            ),
            _ => unknown,
        },
        "live.expedientes.show" => match document["snapshot_id"].as_str() {
            Some(_) => (Outcome::Brought, Counts::default()),
            None => unknown,
        },
        "live.notifications.document.capture" => {
            // A document already in custody is found, not new.
            match (
                document["attachment_id"].as_str(),
                document["already_in_custody"].as_bool(),
            ) {
                (Some(_), Some(held)) => (
                    Outcome::Brought,
                    Counts {
                        new: u64::from(!held),
                        changed: 0,
                    },
                ),
                _ => unknown,
            }
        }
        "live.notifications.open-message" => match (
            document["outcome"].as_str(),
            document["document_attachment_id"].as_str(),
        ) {
            (Some("opened"), Some(_)) => (Outcome::Brought, Counts { new: 1, changed: 0 }),
            // The page was not the expected one, so nothing was pressed.
            (Some("page_not_recognised"), None) => (Outcome::NothingFound, Counts::default()),
            _ => unknown,
        },
        "live.filed-discover" => match discovered(document) {
            Some(pairs) => (found(!pairs.is_empty()), Counts::default()),
            None => unknown,
        },
        "live.filed-history.pull" => whole_history(document).unwrap_or(unknown),
        _ => unknown,
    }
}

/// The one-step whole-history pull: its declarations, IVA balance and
/// notifications stages, each settled on its own. Something kept beside a
/// failed stage or pair is partial; none where the result does not read as
/// the pull's.
fn whole_history(document: &Value) -> Option<(Outcome, Counts)> {
    // The host never asks for a dry run, which keeps nothing.
    if document["dry_run"].as_bool()? {
        return None;
    }
    let captured = count(&document["captured_count"])?;
    let reached = count(&document["reached_count"])?;
    let notified = count(&document["notificaciones_row_count"])?;
    let stage_failures = document["stage_failures"].as_array()?.len();
    let pairs = document["pairs"].as_array()?;
    let mut refused = 0;
    let mut rows = 0;
    for pair in pairs {
        refused += usize::from(pair["refused"].as_bool()?);
        rows += count(&pair["row_count"])?;
    }
    // A stage the pull did not run or skipped for want of a target is not a
    // failure; any status outside the pull's closed words is unknown.
    let wallet = match document["iva_wallet_status"].as_str()? {
        "reconciled" => Some(true),
        "failed" => Some(false),
        "not_attempted" | "skipped_no_target" => None,
        _ => return None,
    };
    let notifications = match document["notificaciones_status"].as_str()? {
        "captured" => Some(true),
        "failed" => Some(false),
        "not_attempted" => None,
        _ => return None,
    };
    // Discovery that found nothing to walk ends the pull before its other
    // stages and names that as its one stage failure: nothing was found.
    let ended_at_discovery = pairs.is_empty() && wallet.is_none() && notifications.is_none();
    let failed = !ended_at_discovery
        && (stage_failures > 0
            || refused > 0
            || wallet == Some(false)
            || notifications == Some(false));
    let kept = captured + reached + rows + notified > 0 || wallet == Some(true);
    let outcome = match (kept, failed) {
        (true, true) => Outcome::Partial,
        (true, false) => Outcome::Brought,
        (false, true) => Outcome::Failed(Reason::Other),
        (false, false) => Outcome::NothingFound,
    };
    Some((
        outcome,
        Counts {
            new: captured,
            changed: 0,
        },
    ))
}

/// The forms to bring, by year: those the AEAT register holds declarations
/// for, and those whose search gave no answer, so the capture asks again and
/// says how it went. What the register merely offers is not read. None where
/// the document does not read as a discovery.
pub(crate) fn discovered(document: &Value) -> Option<BTreeMap<u16, BTreeSet<String>>> {
    let mut found: BTreeMap<u16, BTreeSet<String>> = BTreeMap::new();
    let filed = document["filed"].as_array()?;
    let unanswered = document["unanswered"].as_array()?;
    for pair in filed.iter().chain(unanswered) {
        let year = u16::try_from(pair["ejercicio"].as_u64()?).ok()?;
        let form = pair["modelo"].as_str()?;
        if !(1..=8).contains(&form.len()) || !form.bytes().all(|b| b.is_ascii_alphanumeric()) {
            return None;
        }
        found.entry(year).or_default().insert(form.to_owned());
    }
    Some(found)
}

/// How an item or an area settled, as the window words it. `not_available`
/// is a read the backend served as not offered now, so nothing was asked of
/// AEAT; `partial` kept something while another part of the read failed.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatSyncOutcome")
)]
pub(crate) enum Word {
    Brought,
    Partial,
    NothingFound,
    Failed,
    NotAvailable,
    Unknown,
}

impl Outcome {
    /// The outcome as the window words it.
    pub(crate) fn word(self) -> Word {
        match self {
            Self::Brought => Word::Brought,
            Self::Partial => Word::Partial,
            Self::NothingFound => Word::NothingFound,
            Self::Failed(_) => Word::Failed,
            Self::NotAvailable(_) => Word::NotAvailable,
            Self::Unknown => Word::Unknown,
        }
    }
}

/// The worst of an area's outcomes: unknown outranks a failure, a failure
/// something kept with failures, that anything brought, something brought
/// nothing found, and nothing found a read that was not available to ask.
pub(crate) fn worst(outcomes: impl IntoIterator<Item = Outcome>) -> Option<Outcome> {
    let rank = |outcome: &Outcome| match outcome {
        Outcome::NotAvailable(_) => 0,
        Outcome::NothingFound => 1,
        Outcome::Brought => 2,
        Outcome::Partial => 3,
        Outcome::Failed(_) => 4,
        Outcome::Unknown => 5,
    };
    outcomes.into_iter().max_by_key(rank)
}
