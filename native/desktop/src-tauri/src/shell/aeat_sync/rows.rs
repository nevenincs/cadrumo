//! The filed declaration rows the window was served, each under a key the
//! host minted, with the reads of AEAT the backend offered for it. The window
//! names a row by its key and an action; the declaration's coordinates stay
//! here, and the payload is built only from what the status read served.
use super::admitted::RowAction;
use super::outcome::{Outcome, Reason};
use serde::Serialize;
use serde_json::{Value, json};
use std::collections::BTreeMap;

/// The most rows one session's book keeps.
const BOOK_LIMIT: usize = 4000;

/// One served declaration as the host addresses it: the coordinates the
/// backend served and the reads it offered.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Served {
    pub(crate) form: String,
    pub(crate) year: u16,
    /// The registry period token the backend served for the row's reads.
    pub(crate) period: Option<String>,
    pub(crate) actions: Vec<RowAction>,
}

/// Where one action of one row stands, as the window words it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "FiledRowActionState")
)]
pub(crate) enum ActionState {
    Idle,
    Running,
    Brought,
    NothingFound,
    Failed,
    Unknown,
}

/// One action offered on a row, with where it stands.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "FiledRowActionView")
)]
pub(crate) struct ActionView {
    pub(crate) action: RowAction,
    pub(crate) state: ActionState,
    pub(crate) reason: Option<Reason>,
}

/// Why the host refuses a row action before submitting it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Refusal {
    /// No such row, or the row does not offer the action.
    Invalid,
    /// The action is already running for the row.
    Busy,
    /// Its last outcome was unknown and the person was not told it may
    /// already have been brought.
    Unknown,
}

#[derive(Debug)]
struct Entry {
    served: Served,
    running: Vec<RowAction>,
    last: BTreeMap<RowAction, Outcome>,
}

/// The rows of one signed-in session. Another session's rows are discarded.
#[derive(Debug, Default)]
pub(crate) struct Book {
    identity: Option<Value>,
    rows: Vec<Entry>,
}

fn key_of(index: usize) -> String {
    format!("row-{index}")
}

fn index_of(key: &str) -> Option<usize> {
    let digits = key.strip_prefix("row-")?;
    if digits.is_empty() || digits.len() > 6 || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    digits.parse().ok()
}

fn state_of(outcome: Outcome) -> (ActionState, Option<Reason>) {
    match outcome {
        Outcome::Brought => (ActionState::Brought, None),
        // No row read settles partly; were one to, the person looks again.
        Outcome::Partial => (ActionState::Failed, Some(Reason::Partly)),
        Outcome::NothingFound => (ActionState::NothingFound, None),
        // A row read is always asked of AEAT; one the backend did not offer
        // is refused before it runs.
        Outcome::Failed(reason) | Outcome::NotAvailable(reason) => {
            (ActionState::Failed, Some(reason))
        }
        Outcome::Unknown => (ActionState::Unknown, None),
    }
}

impl Book {
    /// Keeps the book for `identity`, discarding another session's rows.
    pub(crate) fn bind(&mut self, identity: &Value) {
        if self.identity.as_ref() != Some(identity) {
            self.identity = Some(identity.clone());
            self.rows.clear();
        }
    }

    pub(crate) fn clear(&mut self) {
        self.identity = None;
        self.rows.clear();
    }

    /// The key of `served` for `identity`, stable while the session lasts,
    /// with each offered action and where it stands. The offered actions are
    /// the latest the backend served; none when the book is full.
    pub(crate) fn publish(
        &mut self,
        identity: &Value,
        served: Served,
    ) -> Option<(String, Vec<ActionView>)> {
        self.bind(identity);
        let index = match self.rows.iter().position(|entry| {
            entry.served.form == served.form
                && entry.served.year == served.year
                && entry.served.period == served.period
        }) {
            Some(index) => {
                self.rows[index].served.actions = served.actions;
                index
            }
            None if self.rows.len() < BOOK_LIMIT => {
                self.rows.push(Entry {
                    served,
                    running: Vec::new(),
                    last: BTreeMap::new(),
                });
                self.rows.len() - 1
            }
            None => return None,
        };
        let entry = &self.rows[index];
        let views = entry
            .served
            .actions
            .iter()
            .map(|action| {
                let (state, reason) = if entry.running.contains(action) {
                    (ActionState::Running, None)
                } else {
                    entry
                        .last
                        .get(action)
                        .map_or((ActionState::Idle, None), |outcome| state_of(*outcome))
                };
                ActionView {
                    action: *action,
                    state,
                    reason,
                }
            })
            .collect();
        Some((key_of(index), views))
    }

    /// Marks `action` of the row `key` running and answers its coordinates.
    /// An action whose last outcome was unknown runs again only once the
    /// person was told it may already have been brought.
    pub(crate) fn claim(
        &mut self,
        identity: &Value,
        key: &str,
        action: RowAction,
        acknowledged_unknown: bool,
    ) -> Result<Served, Refusal> {
        if self.identity.as_ref() != Some(identity) {
            return Err(Refusal::Invalid);
        }
        let entry = index_of(key)
            .and_then(|index| self.rows.get_mut(index))
            .ok_or(Refusal::Invalid)?;
        if !entry.served.actions.contains(&action) {
            return Err(Refusal::Invalid);
        }
        if entry.running.contains(&action) {
            return Err(Refusal::Busy);
        }
        if entry.last.get(&action) == Some(&Outcome::Unknown) && !acknowledged_unknown {
            return Err(Refusal::Unknown);
        }
        entry.running.push(action);
        Ok(entry.served.clone())
    }

    /// Records how `action` of the row `key` settled.
    pub(crate) fn settle(
        &mut self,
        identity: &Value,
        key: &str,
        action: RowAction,
        outcome: Outcome,
    ) {
        if self.identity.as_ref() != Some(identity) {
            return;
        }
        if let Some(entry) = index_of(key).and_then(|index| self.rows.get_mut(index)) {
            entry.running.retain(|running| *running != action);
            entry.last.insert(action, outcome);
        }
    }
}

/// The payload every row action submits for `served`, for `profile`: the
/// served coordinates only, which the three reads name alike. None where the
/// row served no period for its reads.
pub(crate) fn payload(profile: &str, served: &Served) -> Option<Value> {
    let period = served.period.as_deref()?;
    Some(json!({
        "profile_id": profile,
        "modelo": served.form,
        "year": served.year,
        "period": period,
    }))
}
