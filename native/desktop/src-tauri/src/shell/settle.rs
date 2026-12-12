//! Following an operation a window submitted over the held person's relay,
//! until it settles or waits on the person: the outcome the window is told,
//! the review it reads and answers by digest, cancellation at an observed
//! revision, and the record of which operations this window may still
//! follow. Shared by the host families; no family's meaning lives here: a
//! caller names the definition, says whether it may write, which result
//! fields name a file, and which folders its payload put files from.
use super::relay::{
    self, Failure, Relayed, Result, TerminalFailure, TerminalFailureEffect, lock, protocol,
};
use super::user_profile::ProfileHost;
use crate::agent::person::{HeldPerson, PersonEvent};
use cadrumo_application::diagnostics::{
    Diagnostics,
    service::{DetailAnswer, DetailUnread, OperationRef, ServiceFact, SettleEnd},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::time::{Duration, Instant};
use std::{
    collections::VecDeque,
    sync::{
        Arc, Mutex,
        atomic::{AtomicU8, Ordering},
    },
};
use tokio::sync::broadcast::Receiver;

/// How many settled operations the window keeps after it has their outcome.
/// One it can still answer or observe is never dropped for room.
const TRACKED_LIMIT: usize = 64;
/// How many operations the window follows at all. At the ceiling a settled
/// one makes room first, then a read still running; a write or a review
/// waiting for its answer never does, and a new submission is refused.
pub(super) const FOLLOWED_CEILING: usize = 4 * TRACKED_LIMIT;

/// Where following an operation stands for the window.
const OPEN: u8 = 0;
const REVIEW: u8 = 1;
const DONE: u8 = 2;

fn failure(code: &'static str) -> Failure {
    Failure::new(code)
}

/// What the settle loop needs to know of one admitted definition.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Settling {
    pub(super) id: &'static str,
    /// May change records: an outcome that was not observed is unknown.
    pub(super) mutation: bool,
    /// Result fields that name a file the worker read or wrote.
    pub(super) result_paths: &'static [&'static str],
}

/// Where an operation the window submitted stands. A refusal the runtime
/// settled carries its closed code and, where the definition declares one,
/// its detail document.
#[derive(Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Outcome {
    Settled {
        operation_id: String,
        revision: u64,
        result: Value,
    },
    Refused {
        operation_id: String,
        revision: u64,
        reason: Option<String>,
        detail: Option<Value>,
    },
    /// Paused until the person answers the review it shows.
    Review {
        operation_id: String,
        revision: u64,
        cancellable: bool,
    },
    Running {
        operation_id: String,
        revision: u64,
        cancellable: bool,
    },
}
impl Outcome {
    pub(crate) fn operation_id(&self) -> &str {
        match self {
            Self::Settled { operation_id, .. }
            | Self::Refused { operation_id, .. }
            | Self::Review { operation_id, .. }
            | Self::Running { operation_id, .. } => operation_id,
        }
    }
}

/// The review a paused operation shows, with the digest an answer must name.
#[derive(Debug, Serialize)]
pub struct ReviewDocument {
    operation_id: String,
    revision: u64,
    pub(super) review_digest: String,
    expires_at: Option<String>,
    pub(super) review: Value,
}

#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    Apply,
    Reject,
}

/// What a projection says to do next.
#[derive(Debug, PartialEq)]
enum Phase {
    Succeeded,
    /// Settled without changing anything: refused, failed or cancelled.
    Stopped(Option<String>),
    /// Settled with an effect the projection does not name.
    Unknown,
    Review,
    Running,
}
fn phase(p: &Value) -> Phase {
    if p["lifecycle"] == "terminal" {
        if p["terminal_condition"] == "succeeded" {
            Phase::Succeeded
        } else if p["effect"] != "none" {
            Phase::Unknown
        } else {
            Phase::Stopped(
                p["refusal_ref"]
                    .as_str()
                    .or_else(|| p["failure_error_code"].as_str())
                    .map(str::to_owned),
            )
        }
    } else if p["pending_interaction"]["disposition"] == "review_available" {
        Phase::Review
    } else {
        Phase::Running
    }
}
/// Whether following can stop before settlement: the person must act.
fn waits_on_person(p: &Value) -> bool {
    !matches!(
        p["pending_interaction"]["disposition"].as_str(),
        Some("none") | None
    )
}

/// The review this window read for an operation: an answer binds to it.
#[derive(Clone, Debug)]
pub(super) struct Shown {
    interaction_id: Value,
    revision: Value,
    digest: String,
}
/// One operation this window submitted, for the session that submitted it.
#[derive(Clone, Debug)]
pub(super) struct Tracked {
    pub(super) operation: String,
    pub(super) definition: Settling,
    pub(super) subject: String,
    pub(super) identity: Value,
    pub(super) shown: Option<Shown>,
    /// The folders of the files the host put in its payload.
    folders: Vec<String>,
    /// Where following the operation stands: still open, waiting at a
    /// review, or done, when the window has all it can learn of it because
    /// it settled or was a read whose outcome was lost and is read again
    /// instead. Shared by every copy of this record, so a copy that follows
    /// the operation tells the window's record.
    state: Arc<AtomicU8>,
    /// Where following it records how it settled, if anywhere.
    timing: Timing,
}

/// The diagnostics a followed operation's settle timing goes to.
#[derive(Clone, Default)]
struct Timing(Option<Arc<Diagnostics>>);
impl std::fmt::Debug for Timing {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(if self.0.is_some() {
            "Timing(recorded)"
        } else {
            "Timing(none)"
        })
    }
}
impl Tracked {
    pub(super) fn new(
        operation: String,
        definition: Settling,
        subject: String,
        identity: Value,
        folders: Vec<String>,
    ) -> Self {
        Self {
            operation,
            definition,
            subject,
            identity,
            shown: None,
            folders,
            state: Arc::new(AtomicU8::new(OPEN)),
            timing: Timing::default(),
        }
    }
    /// Records how following the operation went, where its window records it.
    /// Only the closed classes, the counts and the milliseconds are recorded.
    fn timed_settle(
        &self,
        end: SettleEnd,
        trace: &relay::FollowTrace,
        outcome: Duration,
        elapsed: Duration,
    ) {
        if let Some(diagnostics) = &self.timing.0 {
            diagnostics.service(
                None,
                ServiceFact::OperationSettle {
                    operation: OperationRef::parse(&self.operation),
                    end,
                    wake: trace.wake,
                    observes: trace.observes,
                    cues: trace.cues,
                    observe_ms: millis(trace.observe),
                    outcome_ms: millis(outcome),
                    elapsed_ms: millis(elapsed),
                },
            );
        }
    }
    /// Records that the detail a stopped operation recorded could not be
    /// read, where its window records it. The relay's own record names the
    /// operation and its codes; this one says the window went without it.
    fn detail_unread(&self, cause: DetailUnread, answer: Option<DetailAnswer>) {
        if let Some(diagnostics) = &self.timing.0 {
            diagnostics.service(
                None,
                ServiceFact::OperationDetailUnread {
                    operation: OperationRef::parse(&self.operation),
                    mutation: self.definition.mutation,
                    cause,
                    answer,
                },
            );
        }
    }
    /// The stopped operation's detail as the window is given it, or `None`,
    /// recorded with its cause, when it could not be read.
    fn read_detail(&self, (read, answer): (Result<Value>, Option<DetailAnswer>)) -> Option<Value> {
        match read {
            Ok(document) => {
                let detail = self.reduced(&document["projection"]);
                if detail.is_object() {
                    return Some(detail);
                }
                self.detail_unread(DetailUnread::Malformed, None);
            }
            Err(failure) => self.detail_unread(
                match failure.reason.as_deref() {
                    Some("no_result") => DetailUnread::NoResult,
                    Some(_) => DetailUnread::Refused,
                    None => DetailUnread::Lost,
                },
                answer,
            ),
        }
        None
    }
    /// Notes what following the operation answered. A review, a running
    /// operation and a write of unknown outcome stay to be followed; one the
    /// runtime no longer knows leaves nothing more to follow, whatever the
    /// window is told of it.
    pub(super) fn record(&self, followed: &Result<Outcome>) {
        let state = match followed {
            Ok(Outcome::Settled { .. } | Outcome::Refused { .. }) => DONE,
            Ok(Outcome::Review { .. }) => REVIEW,
            Ok(Outcome::Running { .. }) => OPEN,
            Err(failure) if failure.reason.as_deref() == Some(relay::UNKNOWN_OPERATION) => DONE,
            Err(_) if self.definition.mutation => OPEN,
            Err(_) => DONE,
        };
        self.state.store(state, Ordering::Release);
    }
    fn is_done(&self) -> bool {
        self.state.load(Ordering::Acquire) == DONE
    }
    /// A read still running: one the window can read again.
    fn is_open_read(&self) -> bool {
        !self.definition.mutation && self.state.load(Ordering::Acquire) == OPEN
    }
    fn relayed<'a>(&'a self, person: &'a HeldPerson) -> Relayed<'a> {
        Relayed {
            person,
            operation: self.operation.clone(),
            definition: self.definition.id,
            subject: self.subject.clone(),
        }
    }
    /// What the window is shown of a document the runtime answered for it.
    fn reduced(&self, document: &Value) -> Value {
        reduced(document, self.definition.result_paths, &self.folders)
    }
}

/// The operations this window submitted, for the session that submitted them.
#[derive(Default)]
pub(super) struct Operations(Mutex<VecDeque<Tracked>>, Timing);
impl Operations {
    /// A window's operations, each recording how it settled in `diagnostics`.
    pub(super) fn measured(diagnostics: Arc<Diagnostics>) -> Self {
        Self(Mutex::default(), Timing(Some(diagnostics)))
    }
    /// `tracked`, recording how it settles where this window's operations do.
    pub(super) fn timed(&self, mut tracked: Tracked) -> Tracked {
        tracked.timing = self.1.clone();
        tracked
    }
    /// Makes room for one more operation of the session `identity`, before
    /// it is submitted: at the ceiling the oldest settled operation goes,
    /// else the oldest read still running. Refuses when every one left is a
    /// write or a review the window must still be able to follow.
    pub(super) fn room(&self, identity: &Value) -> Result<()> {
        let mut operations = lock(&self.0);
        operations.retain(|other| &other.identity == identity);
        if operations.len() < FOLLOWED_CEILING {
            return Ok(());
        }
        let oldest = operations
            .iter()
            .position(Tracked::is_done)
            .or_else(|| operations.iter().position(Tracked::is_open_read))
            .ok_or_else(|| failure("unavailable"))?;
        operations.remove(oldest);
        Ok(())
    }
    pub(super) fn track(&self, tracked: Tracked) {
        let mut operations = lock(&self.0);
        // A new session's window follows none of the previous session's.
        operations.retain(|other| other.identity == tracked.identity);
        // Only an operation the window has all of makes room, oldest first:
        // reads never push out a review waiting for its answer. Room is made
        // before the new one, which settles only once it has been followed.
        let mut done = operations.iter().filter(|other| other.is_done()).count();
        while done >= TRACKED_LIMIT {
            let Some(oldest) = operations.iter().position(Tracked::is_done) else {
                break;
            };
            operations.remove(oldest);
            done -= 1;
        }
        operations.push_back(tracked);
        // Submissions made side by side each found room before any was
        // tracked; the ceiling is kept here too, as `room` keeps it, short of
        // a write or a review the window must still follow.
        while operations.len() > FOLLOWED_CEILING {
            let Some(oldest) = operations
                .iter()
                .position(Tracked::is_done)
                .or_else(|| operations.iter().position(Tracked::is_open_read))
            else {
                break;
            };
            operations.remove(oldest);
        }
    }
    pub(super) fn find(&self, operation: &str) -> Result<Tracked> {
        lock(&self.0)
            .iter()
            .find(|tracked| tracked.operation == operation)
            .cloned()
            .ok_or_else(|| failure("not_admitted"))
    }
    fn show(&self, operation: &str, shown: Option<Shown>) {
        if let Some(tracked) = lock(&self.0)
            .iter_mut()
            .find(|tracked| tracked.operation == operation)
        {
            tracked.shown = shown;
        }
    }
    pub(super) fn clear(&self) {
        lock(&self.0).clear();
    }
}

/// Reduces every absolute path a result names under one of `keys` to its
/// file name. The window names files and never holds where they are, and a
/// folder can carry the person's own name.
fn file_names(value: &mut Value, keys: &[&str]) {
    // Split on both separators: the worker's platform decides the spelling,
    // not the host's.
    fn named(text: &mut String) {
        let bytes = text.as_bytes();
        let drive = bytes.len() > 2
            && bytes[0].is_ascii_alphabetic()
            && bytes[1] == b':'
            && matches!(bytes[2], b'\\' | b'/');
        // A local attachment's locator can also be a file URI.
        let uri = text
            .get(..5)
            .is_some_and(|scheme| scheme.eq_ignore_ascii_case("file:"));
        if drive || uri || text.starts_with(['/', '\\']) {
            let name = text
                .rsplit(['/', '\\'])
                .next()
                .unwrap_or_default()
                .to_owned();
            *text = name;
        }
    }
    match value {
        Value::Object(fields) => {
            for (key, field) in fields.iter_mut() {
                match field {
                    Value::String(text) if keys.contains(&key.as_str()) => named(text),
                    Value::Array(items) if keys.contains(&key.as_str()) => {
                        for item in items.iter_mut() {
                            match item {
                                Value::String(text) => named(text),
                                other => file_names(other, keys),
                            }
                        }
                    }
                    other => file_names(other, keys),
                }
            }
        }
        Value::Array(items) => items.iter_mut().for_each(|item| file_names(item, keys)),
        _ => {}
    }
}

/// What the window is shown of a document the runtime answered for an
/// operation: every path reduced to its file name, wherever the worker
/// quoted it, as in a message, a review line or a row's source.
pub(super) fn reduced(document: &Value, keys: &[&str], folders: &[String]) -> Value {
    fn strip(value: &mut Value, folders: &[(String, String)]) {
        match value {
            Value::String(text) => {
                for (folder, name) in folders {
                    if text.contains(folder.as_str()) {
                        *text = text
                            .replace(&format!("{folder}\\"), "")
                            .replace(&format!("{folder}/"), "")
                            .replace(folder.as_str(), name);
                    }
                }
            }
            Value::Array(items) => items.iter_mut().for_each(|item| strip(item, folders)),
            Value::Object(fields) => fields.values_mut().for_each(|field| strip(field, folders)),
            _ => {}
        }
    }
    let mut document = document.clone();
    file_names(&mut document, keys);
    // The worker may spell a folder with either separator; the deepest
    // folder goes first so a nested one is not cut at its parent.
    let mut spellings: Vec<(String, String)> = folders
        .iter()
        .flat_map(|folder| {
            let name = folder
                .rsplit(['/', '\\'])
                .next()
                .unwrap_or_default()
                .to_owned();
            [
                (folder.clone(), name.clone()),
                (folder.replace('\\', "/"), name),
            ]
        })
        .collect();
    spellings.sort_by_key(|(folder, _)| std::cmp::Reverse(folder.len()));
    spellings.dedup();
    strip(&mut document, &spellings);
    document
}

/// Only a native-observed terminal stop carries this evidence: a failure, or
/// a refusal that settled with an effect it may have left. Execution stopped
/// for good either way, so the operation no longer runs and holds nothing
/// beyond its own declaration; what it may have written stays unresolved.
/// Missing, malformed or other terminal conditions cannot enable review.
fn terminal_failure(p: &Value, tracked: &Tracked) -> Option<TerminalFailure> {
    if p["lifecycle"] != "terminal"
        || !(p["terminal_condition"] == "failed" || p["terminal_condition"] == "refused")
        || p["operation_id"] != tracked.operation
        || p["definition_id"] != tracked.definition.id
    {
        return None;
    }
    let effect = match p["effect"].as_str()? {
        "unknown" => TerminalFailureEffect::Unknown,
        "partial" => TerminalFailureEffect::Partial,
        "updated" => TerminalFailureEffect::Updated,
        _ => return None,
    };
    Some(TerminalFailure {
        operation_id: tracked.operation.clone(),
        definition_id: tracked.definition.id.to_owned(),
        effect,
        refusal_words: None,
    })
}

fn served_failure_words(document: &Value) -> Option<String> {
    document["projection"]["refusal_words"]
        .as_str()
        .filter(|words| !words.trim().is_empty() && words.chars().count() <= 2048)
        .map(str::to_owned)
}

/// The outcome a projection settles to, reading the result where there is one.
async fn outcome(relayed: &Relayed<'_>, p: &Value, tracked: &Tracked) -> Result<Outcome> {
    let mutation = tracked.definition.mutation;
    let operation_id = relayed.operation.clone();
    let revision = p["revision"].as_u64().ok_or_else(protocol)?;
    let cancellable = p["cancellable_now"] == true;
    Ok(match phase(p) {
        Phase::Succeeded => {
            let unread = || {
                failure(if mutation {
                    "saved_unread"
                } else {
                    "unavailable"
                })
            };
            let document = relay::result(relayed).await.map_err(|_| unread())?;
            let result = tracked.reduced(&document["projection"]);
            if !result.is_object() {
                return Err(unread());
            }
            Outcome::Settled {
                operation_id,
                revision,
                result,
            }
        }
        Phase::Unknown => {
            let mut unresolved = failure("unknown");
            // The runtime's closed code says why it stopped; the effect it
            // may have left is what keeps the outcome unknown.
            unresolved.reason = p["failure_error_code"]
                .as_str()
                .or_else(|| p["refusal_ref"].as_str())
                .map(str::to_owned);
            if let Some(mut stopped) = terminal_failure(p, tracked) {
                // RESULT authority and the declared error schema own this
                // sentence. No exception/context is copied into the failure.
                stopped.refusal_words = tracked
                    .read_detail(relay::answered(relayed).await)
                    .and_then(|detail| served_failure_words(&json!({ "projection": detail })));
                unresolved.terminal_failure = Some(Box::new(stopped));
            }
            return Err(unresolved);
        }
        Phase::Stopped(reason) => {
            // A refused or failed stop carries the detail its definition
            // declares, or the registered error detail with the sentence the
            // backend words for it; the relay refuses the read when there is
            // none. The window shows that sentence as served.
            let detail =
                if p["terminal_condition"] == "refused" || p["terminal_condition"] == "failed" {
                    tracked.read_detail(relay::answered(relayed).await)
                } else {
                    None
                };
            Outcome::Refused {
                operation_id,
                revision,
                reason,
                detail,
            }
        }
        Phase::Review => Outcome::Review {
            operation_id,
            revision,
            cancellable,
        },
        Phase::Running => Outcome::Running {
            operation_id,
            revision,
            cancellable,
        },
    })
}

/// A lost answer is unknown for a mutation, and names its operation. So is
/// a write the runtime no longer knows: that does not show it never took
/// effect, so it is never offered again as not admitted.
fn attributed(mut failure: Failure, tracked: &Tracked) -> Failure {
    let forgotten = failure.reason.as_deref() == Some(relay::UNKNOWN_OPERATION);
    if tracked.definition.mutation && (failure.code == "unavailable" || forgotten) {
        failure.code = "unknown";
    }
    failure.operation_id = Some(tracked.operation.clone());
    failure
}

/// Follows a submitted or answered operation until it settles or waits on
/// the person, within the relay's bound. An outcome not observed in time is
/// unknown for a mutation, which is never sent again.
pub(super) async fn settle(
    events: &mut Receiver<PersonEvent>,
    tracked: &Tracked,
    person: &HeldPerson,
) -> Result<Outcome> {
    let relayed = tracked.relayed(person);
    let mutation = tracked.definition.mutation;
    let started = Instant::now();
    let mut trace = relay::FollowTrace::default();
    let mut reached = None;
    let mut outcome_took = Duration::ZERO;
    let settled = tokio::time::timeout(relay::SETTLE_LIMIT, async {
        let p = relay::follow_traced(events, &relayed, waits_on_person, &mut trace).await?;
        reached = Some(if p["lifecycle"] == "terminal" {
            SettleEnd::Settled
        } else {
            SettleEnd::Person
        });
        let reading = Instant::now();
        let read = outcome(&relayed, &p, tracked).await;
        outcome_took = reading.elapsed();
        read
    })
    .await;
    let end = match &settled {
        Err(_) => SettleEnd::Unobserved,
        Ok(Err(_)) => SettleEnd::Failed,
        Ok(Ok(_)) => reached.unwrap_or(SettleEnd::Failed),
    };
    tracked.timed_settle(end, &trace, outcome_took, started.elapsed());
    let settled = match settled {
        Ok(settled) => settled,
        Err(_) if mutation => Err(failure("unknown")),
        Err(_) => {
            // Nobody waits for the read's answer any more.
            relay::abandon(&relayed).await;
            Err(failure("unavailable"))
        }
    };
    let settled = settled.map_err(|failure| attributed(failure, tracked));
    tracked.record(&settled);
    settled
}

fn millis(elapsed: Duration) -> u64 {
    u64::try_from(elapsed.as_millis()).unwrap_or(u64::MAX)
}

/// Where a tracked operation stands now, without waiting.
pub(super) async fn observe_on(tracked: &Tracked, person: &HeldPerson) -> Result<Outcome> {
    let relayed = tracked.relayed(person);
    let observed = match relay::observe(&relayed).await {
        Ok(p) => outcome(&relayed, &p, tracked).await,
        Err(failure) => Err(failure),
    };
    let observed = observed.map_err(|failure| attributed(failure, tracked));
    tracked.record(&observed);
    observed
}

fn review_refusal(reply: &Value) -> Failure {
    let mut refused = failure(match reply["code"].as_str() {
        // The review moved on, or its document changed: read it again.
        Some("not_pending" | "review_changed") => "review_changed",
        _ => "refused",
    });
    refused.reason = reply["code"].as_str().map(str::to_owned);
    refused
}

/// Reads the review a tracked operation shows and remembers its digest, the
/// one an answer must name.
pub(super) async fn review_on(
    operations: &Operations,
    tracked: &Tracked,
    person: &HeldPerson,
) -> Result<ReviewDocument> {
    let reply = relay::call(
        person,
        json!({"action":"operation_review", "operation_id":tracked.operation}),
    )
    .await?;
    if reply["kind"] == "operation_refused" {
        operations.show(&tracked.operation, None);
        return Err(review_refusal(&reply));
    }
    let digest = reply["review_digest"]
        .as_str()
        .filter(|digest| super::setup::wire::is_hex64(digest));
    let revision = reply["revision"].as_u64();
    let review = &reply["document"]["projection"];
    let (Some(digest), Some(revision), true, true, true) = (
        digest,
        revision,
        reply["kind"] == "operation_review" && reply["operation_id"] == tracked.operation,
        reply["interaction_id"].is_string(),
        review.is_object(),
    ) else {
        return Err(protocol());
    };
    operations.show(
        &tracked.operation,
        Some(Shown {
            interaction_id: reply["interaction_id"].clone(),
            revision: reply["revision"].clone(),
            digest: digest.to_owned(),
        }),
    );
    Ok(ReviewDocument {
        operation_id: tracked.operation.clone(),
        revision,
        review_digest: digest.to_owned(),
        expires_at: reply["expires_at"].as_str().map(str::to_owned),
        review: tracked.reduced(review),
    })
}

/// Answers the review the window read, bound to the digest it showed. The
/// relay reads the review again and refuses an answer to a changed one. As
/// for a submission, an account that changed while the answer settled leaves
/// it unknown: the answer may have been taken.
pub(super) async fn answer_on(
    session: &impl Session,
    operations: &Operations,
    tracked: &Tracked,
    person: &HeldPerson,
    events: &mut Receiver<PersonEvent>,
    review_digest: &str,
    decision: Decision,
) -> Result<Outcome> {
    let shown = tracked
        .shown
        .as_ref()
        .filter(|shown| shown.digest == review_digest)
        .ok_or_else(|| failure("review_changed"))?;
    let unknown = || {
        let mut unknown = failure("unknown");
        unknown.operation_id = Some(tracked.operation.clone());
        unknown
    };
    let reply = relay::call(
        person,
        json!({"action":"operation_respond", "operation_id":tracked.operation,
            "interaction_id":shown.interaction_id, "revision":shown.revision,
            "review_digest":shown.digest,
            "decision": match decision { Decision::Apply => "apply", Decision::Reject => "reject" }}),
    )
    .await
    .map_err(|_| unknown())?;
    operations.show(&tracked.operation, None);
    if reply["kind"] == "operation_refused" {
        // The relay answers "unavailable" when the runtime's reply was lost
        // after the answer may have been taken.
        if reply["code"] == "unavailable" {
            return Err(unknown());
        }
        return Err(review_refusal(&reply));
    }
    if reply["kind"] != "operation_responded" || reply["operation_id"] != tracked.operation {
        return Err(unknown());
    }
    let outcome = settle(events, tracked, person).await?;
    held_by(session, person, outcome, tracked.definition.mutation).await
}

/// Asks the runtime to cancel at the revision the window observed, then
/// reports where the operation stands.
pub(super) async fn cancel_on(
    tracked: &Tracked,
    person: &HeldPerson,
    revision: u64,
) -> Result<Outcome> {
    let reply = relay::call(
        person,
        json!({"action":"operation_cancel", "operation_id":tracked.operation,
            "expected_revision":revision}),
    )
    .await
    .map_err(|_| {
        let mut unknown = failure("unknown");
        unknown.operation_id = Some(tracked.operation.clone());
        unknown
    })?;
    if reply["kind"] == "operation_refused" {
        let mut refused = failure("refused");
        refused.reason = reply["code"].as_str().map(str::to_owned);
        refused.operation_id = Some(tracked.operation.clone());
        return Err(refused);
    }
    observe_on(tracked, person).await
}

/// The one lock every submission of the window's profile is made under.
pub(super) trait Serial: Sync {
    fn serial(&self) -> impl Future<Output = tokio::sync::MutexGuard<'_, ()>> + Send;
}
impl Serial for ProfileHost {
    fn serial(&self) -> impl Future<Output = tokio::sync::MutexGuard<'_, ()>> + Send {
        ProfileHost::serial(self)
    }
}
#[cfg(test)]
impl Serial for tokio::sync::Mutex<()> {
    fn serial(&self) -> impl Future<Output = tokio::sync::MutexGuard<'_, ()>> + Send {
        self.lock()
    }
}

/// Follows `tracked`, an operation whose run can outlast any one wait, until
/// it is terminal, holding no lock: `advanced` is called each time its
/// projection's revision moves, and the window's record of it is settled at
/// the end. Ends early, leaving the record open, when the session is gone.
pub(super) async fn follow_detached(
    mut events: Receiver<PersonEvent>,
    tracked: Tracked,
    person: HeldPerson,
    advanced: impl Fn(),
) {
    let relayed = tracked.relayed(&person);
    let mut last: Option<u64> = None;
    loop {
        let seen = last;
        let Ok(p) = relay::follow(&mut events, &relayed, |p| p["revision"].as_u64() != seen).await
        else {
            return;
        };
        last = p["revision"].as_u64();
        advanced();
        if p["lifecycle"] == "terminal" {
            break;
        }
    }
    let _ = observe_on(&tracked, &person).await;
}

/// The held person, only while it is the session that submitted `tracked`.
pub(super) async fn holding(profile: &ProfileHost, tracked: &Tracked) -> Result<HeldPerson> {
    let person = profile
        .person(tracked.identity["profile_id"].as_str())
        .await?;
    if relay::identity(&person).await? != tracked.identity {
        return Err(failure("not_signed_in"));
    }
    Ok(person)
}

/// Rejects an answer read while the window's account changed underneath.
pub(super) async fn still_holding(profile: &ProfileHost, person: &HeldPerson) -> Result<()> {
    let identity = relay::identity(person).await?;
    let current = profile.person(identity["profile_id"].as_str()).await?;
    if relay::identity(&current).await? != identity {
        return Err(failure("not_signed_in"));
    }
    Ok(())
}

/// The window's hold on its signed-in session, which a settled outcome is
/// checked against before the window is told it.
pub(super) trait Session {
    /// Fails when the window no longer holds `person`'s session.
    fn holds(&self, person: &HeldPerson) -> impl Future<Output = Result<()>> + Send;
}
impl Session for ProfileHost {
    fn holds(&self, person: &HeldPerson) -> impl Future<Output = Result<()>> + Send {
        still_holding(self, person)
    }
}

/// The outcome of an operation submitted for `person`, while that is still
/// the session the window holds. An account that changed after a write was
/// sent leaves the write unknown, never "not sent": it may have committed.
pub(super) async fn still_held(
    profile: &ProfileHost,
    person: &HeldPerson,
    outcome: Outcome,
    mutation: bool,
) -> Result<Outcome> {
    held_by(profile, person, outcome, mutation).await
}
async fn held_by(
    session: &impl Session,
    person: &HeldPerson,
    outcome: Outcome,
    mutation: bool,
) -> Result<Outcome> {
    if let Err(changed) = session.holds(person).await {
        if !mutation {
            return Err(changed);
        }
        let mut unknown = failure("unknown");
        unknown.operation_id = Some(outcome.operation_id().to_owned());
        return Err(unknown);
    }
    Ok(outcome)
}

#[cfg(test)]
mod tests {
    use super::*;

    const PATHS: &[&str] = &[
        "files",
        "output_path",
        "path",
        "provider_locator",
        "source_name",
        "source_path",
    ];
    const READ: Settling = Settling {
        id: "family.example-read",
        mutation: false,
        result_paths: PATHS,
    };
    const REVIEWED: Settling = Settling {
        id: "family.example-review",
        mutation: true,
        result_paths: PATHS,
    };

    #[test]
    fn results_name_files_and_never_where_they_are() {
        let mut result = json!({
            "sources": [{"path": r"C:\Users\alba\AEAT\justificante.pdf", "sha256": "ab"}],
            "rows": [{"source_path": "/home/alba/modelos/303.txt", "holder": r"C:\Users\alba"}],
            "output_path": r"\\server\share\modelo-303.txt",
            "files": [r"D:\export\a.ofx", "b.ofx"],
            "review": {"path": "casillas[0].value"},
            "queue": [
                {"provider_locator": r"C:\Users\alba\Facturas\gasolina.pdf"},
                {"provider_locator": "file:///home/alba/facturas/luz.pdf"},
                {"provider_locator": "drive:1AbCdEf"},
            ],
        });
        file_names(&mut result, PATHS);
        assert_eq!(result["sources"][0]["path"], "justificante.pdf");
        assert_eq!(result["sources"][0]["sha256"], "ab");
        assert_eq!(result["rows"][0]["source_path"], "303.txt");
        assert_eq!(result["rows"][0]["holder"], r"C:\Users\alba");
        assert_eq!(result["output_path"], "modelo-303.txt");
        assert_eq!(result["files"], json!(["a.ofx", "b.ofx"]));
        assert_eq!(result["review"]["path"], "casillas[0].value");
        assert_eq!(result["queue"][0]["provider_locator"], "gasolina.pdf");
        assert_eq!(result["queue"][1]["provider_locator"], "luz.pdf");
        assert_eq!(result["queue"][2]["provider_locator"], "drive:1AbCdEf");
    }

    #[test]
    fn a_folder_the_host_filled_in_is_never_shown_wherever_the_worker_quotes_it() {
        let folders = [
            r"C:\Users\alba\Bancos".to_owned(),
            r"C:\Users\alba\Bancos\2026".to_owned(),
        ];
        let document = json!({
            "unresolved": [{"source_name": r"C:\Users\alba\Bancos\2026\n26.csv", "reason": "duplicate"}],
            "message": r"could not read C:/Users/alba/Bancos/ing.csv",
            "context": [{"value": r"in C:\Users\alba\Bancos"}],
            "lines": [r"C:\Users\alba\Bancos\2026\abril\bbva.csv: 3 rows"],
            "supplier": "C:\\Users\\albacete",
            "amount": 12,
        });
        let shown = reduced(&document, PATHS, &folders);
        assert_eq!(shown["unresolved"][0]["source_name"], "n26.csv");
        assert_eq!(shown["unresolved"][0]["reason"], "duplicate");
        assert_eq!(shown["message"], "could not read ing.csv");
        assert_eq!(shown["context"][0]["value"], "in Bancos");
        assert_eq!(shown["lines"][0], r"abril\bbva.csv: 3 rows");
        assert_eq!(shown["supplier"], "C:\\Users\\albacete");
        assert_eq!(shown["amount"], 12);
        assert!(!shown.to_string().contains("alba\\"));
    }

    fn projection(lifecycle: &str) -> Value {
        json!({"lifecycle":lifecycle, "terminal_condition":null, "effect":"none",
            "refusal_ref":null, "failure_error_code":null, "revision":3, "cancellable_now":false,
            "pending_interaction":{"disposition":"none"}})
    }

    #[test]
    fn terminal_failure_metadata_requires_exact_native_observed_identity_and_unresolved_effect() {
        let tracked = Tracked::new(
            "a".repeat(64),
            REVIEWED,
            "profile:test".into(),
            Value::Null,
            Vec::new(),
        );
        let failed = json!({"operation_id":tracked.operation,"definition_id":REVIEWED.id,
            "lifecycle":"terminal","terminal_condition":"failed","effect":"unknown"});
        let terminal = terminal_failure(&failed, &tracked).unwrap();
        assert_eq!(terminal.operation_id, tracked.operation);
        assert_eq!(terminal.effect, TerminalFailureEffect::Unknown);
        assert!(terminal.refusal_words.is_none());
        for (key, value) in [
            ("lifecycle", json!("running")),
            ("terminal_condition", json!("succeeded")),
            ("operation_id", json!("b".repeat(64))),
            ("definition_id", json!("other.definition")),
            ("effect", json!("none")),
            ("effect", Value::Null),
        ] {
            let mut changed = failed.clone();
            changed[key] = value;
            assert!(terminal_failure(&changed, &tracked).is_none(), "{key}");
        }
        for effect in ["partial", "updated"] {
            let mut changed = failed.clone();
            changed["effect"] = json!(effect);
            assert!(terminal_failure(&changed, &tracked).is_some());
        }
        // A refusal that settled with an unresolved effect also stopped for good.
        let mut refused = failed.clone();
        refused["terminal_condition"] = json!("refused");
        assert_eq!(
            terminal_failure(&refused, &tracked).unwrap().effect,
            TerminalFailureEffect::Unknown
        );
        refused["effect"] = json!("none");
        assert!(terminal_failure(&refused, &tracked).is_none());
    }

    #[test]
    fn terminal_failure_words_are_only_the_bounded_served_sentence() {
        let words = "  Review the invoice evidence.  ";
        let document = json!({"projection":{"refusal_words":words,"context":[{"value":"private_canary"}],"message":"not the served sentence"}});
        assert_eq!(served_failure_words(&document).as_deref(), Some(words));
        for value in [
            Value::Null,
            json!(""),
            json!("  "),
            json!("x".repeat(2049)),
            json!({"message":"private_canary"}),
        ] {
            assert!(served_failure_words(&json!({"projection":{"refusal_words":value}})).is_none());
        }
    }

    #[test]
    fn only_a_settled_no_effect_stop_is_a_refusal_and_any_other_effect_is_unknown() {
        let mut p = projection("terminal");
        p["terminal_condition"] = json!("succeeded");
        p["effect"] = json!("updated");
        assert_eq!(phase(&p), Phase::Succeeded);
        p["terminal_condition"] = json!("refused");
        p["effect"] = json!("none");
        p["refusal_ref"] = json!("REFUSED_CLI_VALIDATION_BOUNDARY");
        assert_eq!(
            phase(&p),
            Phase::Stopped(Some("REFUSED_CLI_VALIDATION_BOUNDARY".into()))
        );
        p["terminal_condition"] = json!("failed");
        p["refusal_ref"] = Value::Null;
        p["failure_error_code"] = json!("FAIL_EXAMPLE");
        assert_eq!(phase(&p), Phase::Stopped(Some("FAIL_EXAMPLE".into())));
        for effect in ["unknown", "partial", "updated"] {
            p["effect"] = json!(effect);
            assert_eq!(phase(&p), Phase::Unknown, "{effect}");
        }
        let mut paused = projection("running");
        assert_eq!(phase(&paused), Phase::Running);
        assert!(!waits_on_person(&paused));
        paused["pending_interaction"] = json!({"disposition":"review_available"});
        assert_eq!(phase(&paused), Phase::Review);
        assert!(waits_on_person(&paused));
        // An input or choice the window cannot answer still stops following.
        paused["pending_interaction"] = json!({"disposition":"unsupported"});
        assert_eq!(phase(&paused), Phase::Running);
        assert!(waits_on_person(&paused));
    }

    #[test]
    fn a_window_follows_only_its_own_sessions_operations() {
        let operations = Operations::default();
        let tracked = |operation: &str, session: &str| {
            Tracked::new(
                operation.into(),
                READ,
                "profile:p".into(),
                json!({"profile_id":"p","session_id":session}),
                Vec::new(),
            )
        };
        operations.track(tracked("a", "one"));
        assert!(operations.find("a").is_ok());
        assert_eq!(operations.find("b").unwrap_err().code, "not_admitted");
        operations.track(tracked("b", "two"));
        assert!(
            operations.find("a").is_err(),
            "a new session forgets the last"
        );
        operations.clear();
        assert!(operations.find("b").is_err());
    }

    fn settled(operation: &str) -> Result<Outcome> {
        Ok(Outcome::Settled {
            operation_id: operation.into(),
            revision: 2,
            result: json!({}),
        })
    }

    #[test]
    fn reads_never_push_out_an_operation_the_window_can_still_answer_or_observe() {
        let operations = Operations::default();
        let identity = json!({"profile_id":"p","session_id":"one"});
        let track = |operation: &str, definition: Settling| {
            let tracked = Tracked::new(
                operation.into(),
                definition,
                "profile:p".into(),
                identity.clone(),
                Vec::new(),
            );
            operations.track(tracked.clone());
            tracked
        };
        let review = track("review", REVIEWED);
        review.record(&Ok(Outcome::Review {
            operation_id: "review".into(),
            revision: 2,
            cancellable: true,
        }));
        let unknown = track("unknown", REVIEWED);
        unknown.record(&Err(Failure::new("unknown")));
        track("running", READ);
        for at in 0..4 * TRACKED_LIMIT {
            let read = track(&format!("read{at}"), READ);
            read.record(&settled(&read.operation));
        }
        for kept in ["review", "unknown", "running"] {
            assert!(operations.find(kept).is_ok(), "{kept} is still followed");
        }
        assert!(
            operations.find("read0").is_err(),
            "the oldest settled read makes room first"
        );
        let newest = format!("read{}", 4 * TRACKED_LIMIT - 1);
        assert!(operations.find(&newest).is_ok());
        let kept = lock(&operations.0).len();
        assert_eq!(
            kept,
            TRACKED_LIMIT + 3,
            "settled ones stay within the bound"
        );
        // A copy that followed the operation tells the window's record.
        let found = operations.find("running").unwrap();
        found.record(&Err(Failure::new("unavailable")));
        let review = operations.find("review").unwrap();
        review.record(&settled("review"));
        track("last", READ).record(&settled("last"));
        assert!(
            operations.find("running").is_err(),
            "a lost read is read again"
        );
        assert!(operations.find("unknown").is_ok());
        assert_eq!(lock(&operations.0).len(), TRACKED_LIMIT + 1);
    }

    /// A window following `operations` of one session, as `(id, definition,
    /// what following it answered)`.
    fn following(
        operations: &[(String, Settling, Option<Result<Outcome>>)],
    ) -> (Operations, Value) {
        let identity = json!({"profile_id":"p","session_id":"one"});
        let window = Operations::default();
        for (operation, definition, followed) in operations {
            let tracked = Tracked::new(
                operation.clone(),
                *definition,
                "profile:p".into(),
                identity.clone(),
                Vec::new(),
            );
            window.track(tracked.clone());
            if let Some(followed) = followed {
                tracked.record(followed);
            }
        }
        (window, identity)
    }
    fn waiting(operation: &str) -> Option<Result<Outcome>> {
        Some(Ok(Outcome::Review {
            operation_id: operation.into(),
            revision: 2,
            cancellable: true,
        }))
    }

    #[test]
    fn a_write_the_runtime_no_longer_knows_leaves_nothing_to_follow() {
        let operations: Vec<_> = (0..FOLLOWED_CEILING)
            .map(|at| (format!("write{at}"), REVIEWED, None))
            .collect();
        let (window, identity) = following(&operations);
        assert!(window.room(&identity).is_err());
        // Following one of them again finds the runtime has none such: the
        // window is told its outcome is still unknown, and it makes room.
        let forgotten = window.find("write7").unwrap();
        let mut gone = Failure::new("not_admitted");
        gone.reason = Some(relay::UNKNOWN_OPERATION.into());
        let told = attributed(gone, &forgotten);
        assert_eq!(
            (told.code, told.operation_id.as_deref()),
            ("unknown", Some("write7"))
        );
        forgotten.record(&Err(told));
        window.room(&identity).unwrap();
        assert!(window.find("write7").is_err());
        // A read the runtime no longer knows is simply not admitted.
        let read = Tracked::new(
            "read".into(),
            READ,
            "profile:p".into(),
            identity.clone(),
            Vec::new(),
        );
        let mut gone = Failure::new("not_admitted");
        gone.reason = Some(relay::UNKNOWN_OPERATION.into());
        assert_eq!(attributed(gone, &read).code, "not_admitted");
        // An unknown outcome still keeps a write followed.
        let unknown = window.find("write8").unwrap();
        unknown.record(&Err(Failure::new("unknown")));
        assert!(!unknown.is_done());
    }

    #[test]
    fn tracking_past_the_ceiling_drops_what_room_would_have() {
        let mut operations: Vec<_> = (0..FOLLOWED_CEILING - 1)
            .map(|at| (format!("write{at}"), REVIEWED, None))
            .collect();
        operations.insert(0, ("settled".into(), READ, Some(settled("settled"))));
        let (window, identity) = following(&operations);
        assert_eq!(lock(&window.0).len(), FOLLOWED_CEILING);
        // Two submissions found room side by side before either was tracked.
        for late in ["late0", "late1"] {
            window.track(Tracked::new(
                late.into(),
                REVIEWED,
                "profile:p".into(),
                identity.clone(),
                Vec::new(),
            ));
        }
        assert!(window.find("settled").is_err(), "the settled one went");
        assert_eq!(
            lock(&window.0).len(),
            FOLLOWED_CEILING + 1,
            "writes the window must follow are never dropped"
        );
        assert!(window.find("late1").is_ok());
    }

    #[test]
    fn at_the_ceiling_a_settled_operation_makes_room_first() {
        let mut operations: Vec<_> = (0..FOLLOWED_CEILING - 2)
            .map(|at| (format!("write{at}"), REVIEWED, None))
            .collect();
        operations.insert(1, ("read".into(), READ, None));
        operations.insert(2, ("settled".into(), READ, Some(settled("settled"))));
        let (window, identity) = following(&operations);
        assert_eq!(lock(&window.0).len(), FOLLOWED_CEILING);
        window.room(&identity).unwrap();
        assert!(window.find("settled").is_err());
        assert!(
            window.find("read").is_ok(),
            "a running read waits for no settled one"
        );
        assert_eq!(lock(&window.0).len(), FOLLOWED_CEILING - 1);
    }

    #[test]
    fn at_the_ceiling_with_nothing_settled_the_oldest_running_read_makes_room() {
        let mut operations: Vec<_> = (0..FOLLOWED_CEILING - 3)
            .map(|at| {
                (
                    format!("write{at}"),
                    REVIEWED,
                    waiting(&format!("write{at}")),
                )
            })
            .collect();
        // A read paused at a review is followed like any review.
        operations.insert(0, ("paused".into(), READ, waiting("paused")));
        operations.insert(1, ("read".into(), READ, None));
        operations.push(("later".into(), READ, None));
        let (window, identity) = following(&operations);
        window.room(&identity).unwrap();
        assert!(window.find("read").is_err(), "the oldest running read goes");
        for kept in ["paused", "later", "write0"] {
            assert!(window.find(kept).is_ok(), "{kept}");
        }
    }

    #[test]
    fn at_the_ceiling_of_writes_and_waiting_reviews_a_new_submission_is_refused() {
        let operations: Vec<_> = (0..FOLLOWED_CEILING)
            .map(|at| {
                let operation = format!("write{at}");
                let followed = if at % 2 == 0 {
                    waiting(&operation)
                } else {
                    None
                };
                (operation, REVIEWED, followed)
            })
            .collect();
        let (window, identity) = following(&operations);
        let refused = window.room(&identity).unwrap_err();
        assert_eq!((refused.code, refused.operation_id), ("unavailable", None));
        assert_eq!(
            lock(&window.0).len(),
            FOLLOWED_CEILING,
            "nothing was dropped"
        );
        // Another session's window starts with room.
        assert!(
            window
                .room(&json!({"profile_id":"p","session_id":"two"}))
                .is_ok()
        );
    }

    /// A session the window still holds, or one it lost.
    struct Holding(bool);
    impl Session for Holding {
        async fn holds(&self, _person: &HeldPerson) -> Result<()> {
            if self.0 {
                Ok(())
            } else {
                Err(failure("not_signed_in"))
            }
        }
    }

    #[test]
    fn outcomes_and_failures_reach_the_window_in_the_contracts_shape() {
        let settled = Outcome::Settled {
            operation_id: "op".into(),
            revision: 4,
            result: json!({"rows":[]}),
        };
        assert_eq!(
            serde_json::to_value(&settled).unwrap(),
            json!({"kind":"settled","operation_id":"op","revision":4,"result":{"rows":[]}})
        );
        let running = Outcome::Running {
            operation_id: "op".into(),
            revision: 2,
            cancellable: true,
        };
        assert_eq!(
            serde_json::to_value(&running).unwrap(),
            json!({"kind":"running","operation_id":"op","revision":2,"cancellable":true})
        );
        let review = Outcome::Review {
            operation_id: "op".into(),
            revision: 2,
            cancellable: false,
        };
        assert_eq!(serde_json::to_value(&review).unwrap()["kind"], "review");
        let mut failure = Failure::new("refused");
        assert_eq!(
            serde_json::to_value(&failure).unwrap(),
            json!({"code":"refused","operation_id":null}),
            "a failure without a reason keeps the profile pages' shape"
        );
        failure.reason = Some("subject_busy".into());
        assert_eq!(
            serde_json::to_value(&failure).unwrap()["reason"],
            "subject_busy"
        );
        assert_eq!(
            review_refusal(&json!({"kind":"operation_refused","code":"not_pending"})).code,
            "review_changed"
        );
        assert_eq!(
            review_refusal(&json!({"kind":"operation_refused","code":"unavailable"})).code,
            "refused"
        );
        let lost = attributed(
            Failure::new("unavailable"),
            &Tracked::new("op".into(), REVIEWED, "s".into(), json!({}), Vec::new()),
        );
        assert_eq!(
            (lost.code, lost.operation_id.as_deref()),
            ("unknown", Some("op")),
            "a lost answer to a mutation is unknown, never unavailable"
        );
        let read = attributed(
            Failure::new("unavailable"),
            &Tracked::new("op".into(), READ, "s".into(), json!({}), Vec::new()),
        );
        assert_eq!(read.code, "unavailable");
    }

    mod relayed {
        use super::super::super::scripted::{OPERATION, PROFILE, holder, observed, resulted, step};
        use super::*;

        const HELD: Holding = Holding(true);

        fn subject() -> String {
            relay::subject(PROFILE)
        }
        fn tracked(definition: Settling, identity: &Value) -> Tracked {
            Tracked::new(
                OPERATION.into(),
                definition,
                subject(),
                identity.clone(),
                Vec::new(),
            )
        }
        fn review(digest: &str, projection: Value) -> Value {
            json!({"kind":"operation_review","operation_id":OPERATION,
                "interaction_id":"i-1","revision":5,"expires_at":null,
                "review_digest":digest, "document":{"projection":projection}})
        }

        #[tokio::test]
        async fn a_settled_effect_the_projection_does_not_name_is_unknown() {
            let held = holder(|_| {
                vec![
                    step(
                        "operation_observe",
                        json!([["operation_id", OPERATION]]),
                        observed(
                            REVIEWED.id,
                            &subject(),
                            "terminal",
                            json!({"terminal_condition":"failed","effect":"partial"}),
                        ),
                        false,
                    ),
                    step(
                        "operation_result",
                        json!([]),
                        json!({"kind":"operation_refused","code":"no_result"}),
                        false,
                    ),
                ]
            });
            let mut events = held.events.subscribe();
            let lost = settle(
                &mut events,
                &tracked(REVIEWED, &held.identity),
                &held.person,
            )
            .await
            .unwrap_err();
            assert_eq!(lost.code, "unknown");
            assert_eq!(lost.operation_id.as_deref(), Some(OPERATION));
            assert_eq!(
                lost.terminal_failure.as_ref().unwrap().effect,
                TerminalFailureEffect::Partial
            );
            assert!(lost.terminal_failure.unwrap().refusal_words.is_none());
        }

        #[tokio::test]
        async fn a_refusal_with_an_effect_is_a_terminal_stop_whose_effect_stays_as_settled() {
            for (effect, kept) in [
                ("partial", Some(TerminalFailureEffect::Partial)),
                ("unknown", Some(TerminalFailureEffect::Unknown)),
                ("updated", Some(TerminalFailureEffect::Updated)),
            ] {
                let held = holder(|_| {
                    vec![
                        step(
                            "operation_observe",
                            json!([["operation_id", OPERATION]]),
                            observed(
                                REVIEWED.id,
                                &subject(),
                                "terminal",
                                json!({"terminal_condition":"refused","effect":effect,
                                    "refusal_ref":"REFUSED_EXAMPLE"}),
                            ),
                            false,
                        ),
                        step(
                            "operation_result",
                            json!([]),
                            json!({"kind":"operation_refused","code":"no_result"}),
                            false,
                        ),
                    ]
                });
                let mut events = held.events.subscribe();
                let lost = settle(
                    &mut events,
                    &tracked(REVIEWED, &held.identity),
                    &held.person,
                )
                .await
                .unwrap_err();
                assert_eq!(lost.code, "unknown", "{effect}");
                assert_eq!(lost.reason.as_deref(), Some("REFUSED_EXAMPLE"), "{effect}");
                assert_eq!(
                    lost.terminal_failure.map(|failure| failure.effect),
                    kept,
                    "{effect}"
                );
            }
        }

        #[tokio::test]
        async fn failed_unknown_effect_keeps_only_the_served_sentence_in_terminal_metadata() {
            let words = "Review the invoice evidence before calculating again.";
            let held = holder(|_| {
                vec![
                    step(
                        "operation_observe",
                        json!([]),
                        observed(
                            REVIEWED.id,
                            &subject(),
                            "terminal",
                            json!({"terminal_condition":"failed","effect":"unknown",
                                "failure_error_code":"ERROR_FINANCIAL_AGGREGATION_VALIDATION"}),
                        ),
                        false,
                    ),
                    step(
                        "operation_result",
                        json!([]),
                        resulted(
                            REVIEWED.id,
                            json!({"refusal_words":words,"context":[{"value":"private_canary"}],"message":"not the served sentence"}),
                        ),
                        false,
                    ),
                ]
            });
            let mut events = held.events.subscribe();
            let failure = settle(
                &mut events,
                &tracked(REVIEWED, &held.identity),
                &held.person,
            )
            .await
            .unwrap_err();
            assert_eq!(failure.code, "unknown");
            assert_eq!(
                failure.reason.as_deref(),
                Some("ERROR_FINANCIAL_AGGREGATION_VALIDATION")
            );
            let terminal = failure.terminal_failure.as_ref().unwrap();
            assert_eq!(terminal.operation_id, OPERATION);
            assert_eq!(terminal.definition_id, REVIEWED.id);
            assert_eq!(terminal.effect, TerminalFailureEffect::Unknown);
            assert_eq!(terminal.refusal_words.as_deref(), Some(words));
            assert!(
                !serde_json::to_value(failure)
                    .unwrap()
                    .to_string()
                    .contains("private_canary")
            );
        }

        #[tokio::test]
        async fn a_pending_input_stops_following_as_running() {
            let held = holder(|_| {
                vec![step(
                    "operation_observe",
                    json!([]),
                    observed(
                        REVIEWED.id,
                        &subject(),
                        "running",
                        json!({"pending_interaction":{"disposition":"unsupported"},
                            "revision":4, "cancellable_now":true}),
                    ),
                    false,
                )]
            });
            let mut events = held.events.subscribe();
            let outcome = settle(
                &mut events,
                &tracked(REVIEWED, &held.identity),
                &held.person,
            )
            .await
            .unwrap();
            assert_eq!(
                outcome,
                Outcome::Running {
                    operation_id: OPERATION.into(),
                    revision: 4,
                    cancellable: true,
                }
            );
        }

        #[tokio::test]
        async fn a_settled_refusal_carries_its_code_and_declared_detail() {
            let detail = json!({"detail_version":1,"kind":"registered_error",
                "error_code":"REFUSED_CLI_VALIDATION_BOUNDARY","context":[],
                "source_path": r"C:\Users\alba\justificante.pdf"});
            let held = holder(|_| {
                vec![
                    step(
                        "operation_observe",
                        json!([]),
                        observed(
                            READ.id,
                            &subject(),
                            "terminal",
                            json!({"terminal_condition":"refused",
                                "refusal_ref":"REFUSED_CLI_VALIDATION_BOUNDARY"}),
                        ),
                        false,
                    ),
                    step(
                        "operation_result",
                        json!([]),
                        resulted(READ.id, detail.clone()),
                        false,
                    ),
                ]
            });
            let mut events = held.events.subscribe();
            let outcome = settle(&mut events, &tracked(READ, &held.identity), &held.person)
                .await
                .unwrap();
            let Outcome::Refused { reason, detail, .. } = outcome else {
                panic!("the refusal settled");
            };
            assert_eq!(reason.as_deref(), Some("REFUSED_CLI_VALIDATION_BOUNDARY"));
            assert_eq!(detail.unwrap()["source_path"], "justificante.pdf");
        }

        #[tokio::test]
        async fn a_failed_stop_relays_the_served_words_of_its_error_detail_unchanged() {
            let words =
                "Direct debit for this filing closed on 2026-04-15 (Orden HAC/3625/2003, art. 3).";
            let detail = json!({"detail_version":1,"kind":"registered_error",
                "error_code":"REFUSED_MODELO_DOMICILIATION_PAST_CUTOFF","context":[],
                "refusal_words":words,"refusal_words_language":"en"});
            let held = holder(|_| {
                vec![
                    step(
                        "operation_observe",
                        json!([]),
                        observed(
                            READ.id,
                            &subject(),
                            "terminal",
                            json!({"terminal_condition":"failed",
                                "failure_error_code":"REFUSED_MODELO_DOMICILIATION_PAST_CUTOFF"}),
                        ),
                        false,
                    ),
                    step(
                        "operation_result",
                        json!([]),
                        resulted(READ.id, detail.clone()),
                        false,
                    ),
                ]
            });
            let mut events = held.events.subscribe();
            let outcome = settle(&mut events, &tracked(READ, &held.identity), &held.person)
                .await
                .unwrap();
            let Outcome::Refused { detail, .. } = outcome else {
                panic!("the failure settled without effect");
            };
            let detail = detail.unwrap();
            assert_eq!(detail["refusal_words"], words);
            assert_eq!(detail["refusal_words_language"], "en");
        }

        #[tokio::test]
        async fn a_detail_the_window_cannot_read_is_recorded_with_its_cause_once() {
            use cadrumo_application::diagnostics::service::DetailUnread;
            let refused = |code: &str| {
                json!({"kind":"operation_refused","profile_id":PROFILE,"session_id":"s",
                    "code":code})
            };
            for (reply, cause) in [
                (refused("no_result"), Some(DetailUnread::NoResult)),
                (
                    refused("result_projection_unavailable"),
                    Some(DetailUnread::Refused),
                ),
                (
                    json!({"kind":"operation_result","operation_id":"another",
                        "definition_id":READ.id,"document":{}}),
                    Some(DetailUnread::Lost),
                ),
                (
                    resulted(READ.id, json!("words")),
                    Some(DetailUnread::Malformed),
                ),
                (resulted(READ.id, json!({"refusal_words":"Served."})), None),
            ] {
                let held = holder(|_| {
                    vec![
                        step(
                            "operation_observe",
                            json!([]),
                            observed(
                                READ.id,
                                &subject(),
                                "terminal",
                                json!({"terminal_condition":"refused",
                                    "refusal_ref":"REFUSED_MODELO_LEDGER_PREFLIGHT_BLOCKED"}),
                            ),
                            false,
                        ),
                        step("operation_result", json!([]), reply.clone(), false),
                    ]
                });
                let diagnostics = Arc::new(Diagnostics::default());
                let operations = Operations::measured(diagnostics.clone());
                let read = operations.timed(tracked(READ, &held.identity));
                let mut events = held.events.subscribe();
                let outcome = settle(&mut events, &read, &held.person).await.unwrap();
                let Outcome::Refused { reason, detail, .. } = outcome else {
                    panic!("the refusal settled: {reply}");
                };
                assert_eq!(
                    reason.as_deref(),
                    Some("REFUSED_MODELO_LEDGER_PREFLIGHT_BLOCKED")
                );
                assert_eq!(detail.is_some(), cause.is_none(), "{reply}");
                let unread: Vec<DetailUnread> = diagnostics
                    .snapshot(u64::MAX)
                    .events
                    .iter()
                    .filter_map(|event| match event.service {
                        Some(ServiceFact::OperationDetailUnread {
                            operation: Some(operation),
                            mutation: false,
                            cause,
                            ..
                        }) if operation.to_string() == OPERATION => Some(cause),
                        _ => None,
                    })
                    .collect();
                assert_eq!(unread, cause.into_iter().collect::<Vec<_>>(), "{reply}");
            }
        }

        #[tokio::test]
        async fn a_review_is_answered_only_with_the_digest_the_window_was_shown() {
            let digest = "c".repeat(64);
            let held = holder(|_| {
                vec![
                    step(
                        "operation_review",
                        json!([["operation_id", OPERATION]]),
                        review(
                            &"c".repeat(64),
                            json!({"proposal":{"value":"1"},
                                "source_path": r"C:\Users\alba\303.txt"}),
                        ),
                        false,
                    ),
                    step(
                        "operation_respond",
                        json!([
                            ["interaction_id", "i-1"],
                            ["revision", 5],
                            ["review_digest", "c".repeat(64)],
                            ["decision", "apply"]
                        ]),
                        json!({"kind":"operation_responded","operation_id":OPERATION,"decision":"apply"}),
                        true,
                    ),
                    step(
                        "operation_observe",
                        json!([]),
                        observed(
                            REVIEWED.id,
                            &subject(),
                            "terminal",
                            json!({"terminal_condition":"succeeded","effect":"updated","revision":7}),
                        ),
                        false,
                    ),
                    step(
                        "operation_result",
                        json!([]),
                        resulted(REVIEWED.id, json!({"outcome":"applied"})),
                        false,
                    ),
                ]
            });
            let operations = Operations::default();
            operations.track(tracked(REVIEWED, &held.identity));
            let mut events = held.events.subscribe();
            let unshown = operations.find(OPERATION).unwrap();
            assert_eq!(
                answer_on(
                    &HELD,
                    &operations,
                    &unshown,
                    &held.person,
                    &mut events,
                    &digest,
                    Decision::Apply
                )
                .await
                .unwrap_err()
                .code,
                "review_changed",
                "nothing was shown yet: no answer is sent"
            );
            let shown = review_on(&operations, &unshown, &held.person)
                .await
                .unwrap();
            assert_eq!(shown.review_digest, digest);
            assert_eq!(
                shown.review["source_path"], "303.txt",
                "a review names files and never where they are"
            );
            let tracked = operations.find(OPERATION).unwrap();
            assert_eq!(
                answer_on(
                    &HELD,
                    &operations,
                    &tracked,
                    &held.person,
                    &mut events,
                    &"d".repeat(64),
                    Decision::Apply
                )
                .await
                .unwrap_err()
                .code,
                "review_changed",
                "another digest is refused here, without an exchange"
            );
            let settled = answer_on(
                &HELD,
                &operations,
                &tracked,
                &held.person,
                &mut events,
                &digest,
                Decision::Apply,
            )
            .await
            .unwrap();
            assert_eq!(
                settled,
                Outcome::Settled {
                    operation_id: OPERATION.into(),
                    revision: 7,
                    result: json!({"outcome":"applied"}),
                }
            );
            assert!(operations.find(OPERATION).unwrap().shown.is_none());
        }

        /// The review, its answer and its settlement, as the relay replies.
        fn answered(digest: &str) -> Vec<Value> {
            vec![
                step(
                    "operation_review",
                    json!([["operation_id", OPERATION]]),
                    review(digest, json!({"proposal":{}})),
                    false,
                ),
                step(
                    "operation_respond",
                    json!([["review_digest", digest], ["decision", "apply"]]),
                    json!({"kind":"operation_responded","operation_id":OPERATION,"decision":"apply"}),
                    true,
                ),
                step(
                    "operation_observe",
                    json!([]),
                    observed(
                        REVIEWED.id,
                        &subject(),
                        "terminal",
                        json!({"terminal_condition":"succeeded","effect":"updated","revision":7}),
                    ),
                    false,
                ),
                step(
                    "operation_result",
                    json!([]),
                    resulted(REVIEWED.id, json!({"outcome":"classified"})),
                    false,
                ),
            ]
        }

        #[tokio::test]
        async fn a_review_is_answered_after_many_more_reads_than_the_window_keeps() {
            let digest = "c".repeat(64);
            let held = holder(|_| answered(&"c".repeat(64)));
            let operations = Operations::default();
            let waiting = tracked(REVIEWED, &held.identity);
            operations.track(waiting.clone());
            waiting.record(&Ok(Outcome::Review {
                operation_id: OPERATION.into(),
                revision: 5,
                cancellable: true,
            }));
            for at in 0..2 * TRACKED_LIMIT {
                let read = Tracked::new(
                    format!("{at:064x}"),
                    READ,
                    subject(),
                    held.identity.clone(),
                    Vec::new(),
                );
                operations.track(read.clone());
                read.record(&settled(&read.operation));
            }
            let found = operations.find(OPERATION).unwrap();
            review_on(&operations, &found, &held.person).await.unwrap();
            let found = operations.find(OPERATION).unwrap();
            let mut events = held.events.subscribe();
            let outcome = answer_on(
                &HELD,
                &operations,
                &found,
                &held.person,
                &mut events,
                &digest,
                Decision::Apply,
            )
            .await
            .unwrap();
            assert!(matches!(outcome, Outcome::Settled { revision: 7, .. }));
        }

        #[tokio::test]
        async fn a_followed_operation_records_whether_a_cue_or_the_recheck_woke_its_settlement() {
            use cadrumo_application::diagnostics::service::SettleWake;
            for (cued, wake) in [(true, SettleWake::Cue), (false, SettleWake::Recheck)] {
                let held = holder(|_| {
                    vec![
                        step(
                            "operation_observe",
                            json!([]),
                            observed(READ.id, &subject(), "running", json!({})),
                            cued,
                        ),
                        step(
                            "operation_observe",
                            json!([]),
                            observed(
                                READ.id,
                                &subject(),
                                "terminal",
                                json!({"terminal_condition":"succeeded","revision":2}),
                            ),
                            false,
                        ),
                        step(
                            "operation_result",
                            json!([]),
                            resulted(READ.id, json!({"outcome":"read"})),
                            false,
                        ),
                    ]
                });
                let diagnostics = Arc::new(Diagnostics::default());
                let operations = Operations::measured(diagnostics.clone());
                let read = operations.timed(tracked(READ, &held.identity));
                let mut events = held.events.subscribe();
                let outcome = settle(&mut events, &read, &held.person).await.unwrap();
                assert!(matches!(outcome, Outcome::Settled { revision: 2, .. }));
                let facts: Vec<ServiceFact> = diagnostics
                    .snapshot(u64::MAX)
                    .events
                    .iter()
                    .filter_map(|event| event.service)
                    .collect();
                let [
                    ServiceFact::OperationSettle {
                        operation: Some(operation),
                        end: SettleEnd::Settled,
                        wake: woken,
                        observes: 2,
                        cues,
                        elapsed_ms,
                        observe_ms,
                        outcome_ms,
                    },
                ] = facts[..]
                else {
                    panic!("one settle record: {facts:?}");
                };
                assert_eq!(operation.to_string(), OPERATION);
                assert_eq!(woken, wake);
                assert_eq!(cues, u32::from(cued));
                assert!(observe_ms + outcome_ms <= elapsed_ms);
            }
        }

        #[tokio::test]
        async fn an_answer_that_settled_after_the_account_changed_is_unknown() {
            let digest = "c".repeat(64);
            let held = holder(|_| answered(&"c".repeat(64)));
            let operations = Operations::default();
            operations.track(tracked(REVIEWED, &held.identity));
            let found = operations.find(OPERATION).unwrap();
            review_on(&operations, &found, &held.person).await.unwrap();
            let found = operations.find(OPERATION).unwrap();
            let mut events = held.events.subscribe();
            let lost = answer_on(
                &Holding(false),
                &operations,
                &found,
                &held.person,
                &mut events,
                &digest,
                Decision::Apply,
            )
            .await
            .unwrap_err();
            assert_eq!(
                (lost.code, lost.operation_id.as_deref()),
                ("unknown", Some(OPERATION)),
                "the answer may have been taken"
            );
        }

        #[tokio::test]
        async fn an_answer_is_unknown_when_its_reply_was_lost_and_changed_when_refused_so() {
            for (code, expected) in [
                ("unavailable", "unknown"),
                ("review_changed", "review_changed"),
            ] {
                let held = holder(|_| {
                    vec![
                        step(
                            "operation_review",
                            json!([]),
                            review(&"c".repeat(64), json!({"proposal":{}})),
                            false,
                        ),
                        step(
                            "operation_respond",
                            json!([]),
                            json!({"kind":"operation_refused","code":code,"holder_operation_id":null}),
                            false,
                        ),
                    ]
                });
                let operations = Operations::default();
                operations.track(tracked(REVIEWED, &held.identity));
                let tracked = operations.find(OPERATION).unwrap();
                review_on(&operations, &tracked, &held.person)
                    .await
                    .unwrap();
                let tracked = operations.find(OPERATION).unwrap();
                let mut events = held.events.subscribe();
                let failed = answer_on(
                    &HELD,
                    &operations,
                    &tracked,
                    &held.person,
                    &mut events,
                    &"c".repeat(64),
                    Decision::Reject,
                )
                .await
                .unwrap_err();
                assert_eq!(failed.code, expected, "{code}");
                if expected == "unknown" {
                    assert_eq!(failed.operation_id.as_deref(), Some(OPERATION));
                }
                assert!(operations.find(OPERATION).unwrap().shown.is_none());
            }
        }

        #[tokio::test]
        async fn a_cancel_names_the_observed_revision_and_a_refusal_keeps_its_code() {
            let held = holder(|_| {
                vec![step(
                    "operation_cancel",
                    json!([["operation_id", OPERATION], ["expected_revision", 9]]),
                    json!({"kind":"operation_refused","code":"cancellation_unsupported",
                        "holder_operation_id":null}),
                    false,
                )]
            });
            let refused = cancel_on(&tracked(REVIEWED, &held.identity), &held.person, 9)
                .await
                .unwrap_err();
            assert_eq!(refused.code, "refused");
            assert_eq!(refused.reason.as_deref(), Some("cancellation_unsupported"));
            assert_eq!(refused.operation_id.as_deref(), Some(OPERATION));
        }
    }
}
