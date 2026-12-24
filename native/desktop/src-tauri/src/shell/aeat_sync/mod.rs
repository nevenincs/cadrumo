//! The AEAT sync page's host side: named commands over the held person's
//! relay that bring AEAT data into the signed-in profile. Each command takes
//! the exact profile it was opened for and refuses a window that has switched
//! accounts. The host submits only the closed list of reads in [`admitted`];
//! it holds no tax rule, and nothing here submits a return.
//!
//! The window receives closed states and outcomes only, never an operation,
//! snapshot or row identifier, a refusal code or a path. The exceptions are
//! the Borrador 100 reads, which serve the product's own projections of the
//! drafts and their comparison, in its words, and the notification documents:
//! a read notification carries the AEAT reference its document is opened by,
//! and the stored document is served as the product projects it.
mod admitted;
mod borrador;
mod notification_document;
pub(crate) mod outcome;
mod rows;
mod run;
mod scope;

use super::coalesced::Coalesced;
use super::picked_files::Purpose;
use super::relay::{self, Failure, Result, lock, protocol};
use super::setup::{SetupHost, wire as setup_wire};
use super::user_profile::{Cue, ProfileHost, censo};
use crate::agent::person::{HeldPerson, PersonEvent};
use admitted::{Area, RowAction, admitted};
use notification_document::{
    __cmd__aeat_sync_notification_document, __cmd__aeat_sync_notification_document_capture,
    __tauri_command_name_aeat_sync_notification_document,
    __tauri_command_name_aeat_sync_notification_document_capture, aeat_sync_notification_document,
    aeat_sync_notification_document_capture,
};
use outcome::{Counts, Outcome, Reason, Word};
use run::{Part, Run, Settled, Snapshot, Step};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::{State, ipc::Channel};

/// The most areas one request may name.
const SELECTION_LIMIT: usize = 64;
/// The most years, or forms, one choice of filed declarations may name.
const CHOICE_LIMIT: usize = 256;
/// A modelo number: short, ASCII and alphanumeric.
const FORM_LENGTH: std::ops::RangeInclusive<usize> = 1..=5;
/// The most served years one reply carries.
const YEAR_LIMIT: usize = 64;
/// How long the preflight waits for the setup engine's first quick read.
const PREPARE_LIMIT: Duration = Duration::from_secs(20);
/// The most filed declaration rows one reply carries.
const FILED_LIMIT: usize = 2000;
/// The most notification rows one reply carries.
const NOTIFICATION_LIMIT: usize = 500;
/// The longest text of a notification row the window is served.
const TEXT_LIMIT: usize = 512;
/// The Borrador 100 is an annual declaration: its one period.
const BORRADOR_PERIOD: &str = "0A";
/// What the dialog's filter calls a Borrador file: a format's name.
const BORRADOR_KINDS: &str = "PDF";

/// The areas the window asks to bring: every one for "Update from AEAT", one
/// for an area's own update, or those the person chose. Without `filed` the
/// filed declarations read every year and form the discovery finds.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Selection {
    areas: Vec<Area>,
    #[serde(default)]
    filed: Option<FiledSelection>,
}

/// The years and forms of filed declarations the person chose, by the keys
/// the host served them under; never a year or form the window wrote.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct FiledSelection {
    years: Vec<String>,
    forms: Vec<String>,
}

/// A request the host accepts: its areas in run order, once each, every
/// definition they submit on the closed list, and the filed declarations'
/// years and forms where the person chose them.
#[derive(Debug, PartialEq, Eq)]
pub(crate) struct Plan {
    pub(crate) areas: Vec<Area>,
    pub(crate) filed: Option<scope::Chosen>,
    /// The whole history in one operation instead of the queue.
    pub(crate) whole_history: bool,
}
impl Plan {
    /// The whole filed history, IVA balance and notifications in one step.
    pub(crate) fn whole_history() -> Self {
        Self {
            areas: vec![Area::Filed],
            filed: None,
            whole_history: true,
        }
    }
}
impl Selection {
    /// The plan of this request for the session `identity`. Once a scope was
    /// served to the session, only its areas may be named, and a choice of
    /// years and forms must name them by the keys of the latest one.
    pub(crate) fn admit(self, book: &scope::Book, identity: &Value) -> Result<Plan> {
        if self.areas.len() > SELECTION_LIMIT {
            return Err(invalid());
        }
        let areas: Vec<Area> = Area::ORDER
            .into_iter()
            .filter(|area| self.areas.contains(area))
            .collect();
        let closed = areas
            .iter()
            .flat_map(|area| area.definitions())
            .all(|id| admitted(id).is_some());
        if areas.is_empty() || !closed {
            return Err(invalid());
        }
        let latest = book.latest(identity);
        if latest.is_some_and(|served| areas.iter().any(|area| !served.areas.contains(area))) {
            return Err(invalid());
        }
        let filed = match self.filed {
            None => None,
            Some(choice) => {
                if !areas.contains(&Area::Filed)
                    || choice.years.len() > CHOICE_LIMIT
                    || choice.forms.len() > CHOICE_LIMIT
                {
                    return Err(invalid());
                }
                Some(
                    book.resolve(identity, &choice.years, &choice.forms)
                        .ok_or_else(invalid)?,
                )
            }
        };
        Ok(Plan {
            areas,
            filed,
            whole_history: false,
        })
    }
}

fn invalid() -> Failure {
    Failure::new("invalid")
}

/// A failure the window may read: its closed code, nothing else.
fn bare(code: &'static str) -> Failure {
    Failure::new(code)
}

/// The held person for exactly `profile`, or the refusal that the window's
/// account is not the one signed in.
async fn held(host: &ProfileHost, profile: &str) -> Result<HeldPerson> {
    host.person(Some(profile)).await
}

/// The run of one signed-in session.
struct Held {
    identity: Value,
    run: Arc<Mutex<Run>>,
    task: Option<tauri::async_runtime::JoinHandle<()>>,
}
impl Held {
    fn end(&mut self) {
        if let Some(task) = self.task.take() {
            task.abort();
        }
    }
}

/// The AEAT sync run and its window cue, held by the profile host beside the
/// census session. A sign-out, a profile change or the window's close
/// discards the run.
pub(crate) struct SyncHost {
    held: Mutex<Option<Held>>,
    observer: Cue,
    changes: tokio::sync::watch::Sender<u64>,
    /// Stops the sign-in waiting on the person's phone.
    sign_in: Mutex<Option<Arc<tokio::sync::Notify>>>,
    /// The filed rows the window was served, by the keys the host minted.
    rows: Mutex<rows::Book>,
    /// The scopes the window was served to choose from, by the keys the
    /// host minted.
    scope: Mutex<scope::Book>,
    /// The status read, which the window repeats on every cue, one in flight
    /// per session at a time.
    status: Coalesced<Value, std::result::Result<Value, &'static str>>,
    /// The notifications read, as the status read.
    notifications: Coalesced<Value, std::result::Result<Option<Value>, &'static str>>,
}
impl Default for SyncHost {
    fn default() -> Self {
        Self {
            held: Mutex::new(None),
            observer: Cue::default(),
            changes: tokio::sync::watch::Sender::new(0),
            sign_in: Mutex::new(None),
            rows: Mutex::new(rows::Book::default()),
            scope: Mutex::new(scope::Book::default()),
            status: Coalesced::default(),
            notifications: Coalesced::default(),
        }
    }
}
impl SyncHost {
    fn changed(&self) {
        self.changes
            .send_modify(|revision| *revision = revision.wrapping_add(1));
    }
    pub(crate) fn close(&self) {
        if let Some(mut held) = lock(&self.held).take() {
            held.end();
        }
        self.observer.end();
        if let Some(waiting) = lock(&self.sign_in).take() {
            waiting.notify_one();
        }
        lock(&self.rows).clear();
        lock(&self.scope).clear();
        self.status.clear();
        self.notifications.clear();
    }
    /// The run of the session `identity` names. A run of another session is
    /// discarded: its person signed out or switched profile.
    fn current(&self, identity: &Value) -> Option<Arc<Mutex<Run>>> {
        let mut held = lock(&self.held);
        if held.as_ref().is_some_and(|h| h.identity != *identity) {
            if let Some(mut stale) = held.take() {
                stale.end();
            }
            drop(held);
            self.changed();
            return None;
        }
        held.as_ref().map(|h| h.run.clone())
    }
    /// Holds a fresh run of `plan` for the session `identity` names, under one
    /// hold of the lock: a run of that session that still moves is kept and
    /// none answered; a run it replaces is ended. The fresh run is claimed,
    /// and answered for a driver to follow.
    fn begin(&self, identity: &Value, plan: &Plan) -> Option<Arc<Mutex<Run>>> {
        let mut held = lock(&self.held);
        if let Some(current) = held.as_ref()
            && current.identity == *identity
            && run::lock(&current.run).active()
        {
            return None;
        }
        if let Some(mut replaced) = held.take() {
            replaced.end();
        }
        let mut fresh = Run::new(plan);
        fresh.claim();
        let fresh = Arc::new(Mutex::new(fresh));
        *held = Some(Held {
            identity: identity.clone(),
            run: fresh.clone(),
            task: None,
        });
        Some(fresh)
    }
    /// Follows `claimed`, a run whose queue the caller claimed, with a driver
    /// loop over the relay for `person`.
    fn drive(
        &self,
        host: &Arc<ProfileHost>,
        person: HeldPerson,
        profile: String,
        identity: Value,
        claimed: &Arc<Mutex<Run>>,
    ) {
        let driver = Arc::new(RelayDriver {
            host: host.clone(),
            person,
            profile,
            identity,
        });
        self.follow(claimed, driver);
    }
    /// Spawns `driver` over `claimed` while it is still the held run. A run a
    /// start replaced since it was claimed is released instead, so a retry
    /// racing a start leaves the fresh run and its driver alone. A previous
    /// loop of the same run released its claim before this one was made and
    /// ends by itself, so it is not aborted. True when a driver follows it.
    fn follow<D: run::Driver>(&self, claimed: &Arc<Mutex<Run>>, driver: Arc<D>) -> bool {
        let mut held = lock(&self.held);
        let Some(current) = held.as_mut().filter(|h| Arc::ptr_eq(&h.run, claimed)) else {
            drop(held);
            run::lock(claimed).release();
            return false;
        };
        current.task = Some(tauri::async_runtime::spawn(run::drive(
            claimed.clone(),
            driver,
        )));
        true
    }
}

/// How the terminal projection `p` settles its item when it did not succeed;
/// none for a success, whose result is read.
fn unsucceeded(p: &Value) -> Option<Settled> {
    outcome::terminal(p).map(|outcome| Settled {
        outcome,
        session_ended: outcome::session_ended(p),
        ..Settled::default()
    })
}

/// The relay side of the run: each item submitted, followed and read through
/// the one closed outcome table.
struct RelayDriver {
    host: Arc<ProfileHost>,
    person: HeldPerson,
    profile: String,
    identity: Value,
}
impl RelayDriver {
    /// Submits one admitted capture and follows it to its settlement, with no
    /// limit of its own: a lost reply or an unknown effect is unknown.
    async fn capture(&self, definition: &'static str, payload: Value) -> (Settled, Option<Value>) {
        if admitted(definition).is_none() {
            return (Settled::of(Outcome::Failed(Reason::Other)), None);
        }
        let mut events = self.host.sign_in().person_events();
        let subject = relay::subject(&self.profile);
        let submitted = {
            let _serial = self.host.serial().await;
            relay::submit(&self.person, definition, &subject, payload, true).await
        };
        let operation = match submitted {
            Ok(operation) => operation,
            Err(refused) if refused.code == "refused" => {
                let reason = outcome::reason(refused.reason.as_deref());
                return (Settled::of(Outcome::Failed(reason)), None);
            }
            Err(_) => return (Settled::of(Outcome::Unknown), None),
        };
        let relayed = relay::Relayed {
            person: &self.person,
            operation,
            definition,
            subject,
        };
        let Ok(p) = relay::follow(&mut events, &relayed, |_| false).await else {
            return (Settled::of(Outcome::Unknown), None);
        };
        if let Some(settled) = unsucceeded(&p) {
            return (settled, None);
        }
        let Ok(document) = relay::result(&relayed).await else {
            return (Settled::of(Outcome::Unknown), None);
        };
        let projection = document["projection"].clone();
        let (outcome, counts) = outcome::succeeded(definition, &projection);
        (
            Settled {
                outcome,
                counts,
                ..Settled::default()
            },
            Some(projection),
        )
    }

    /// The census item: the existing census session, followed until its
    /// comparison waits for the person or it settles.
    async fn census(&self) -> Settled {
        let mut events = self.host.sign_in().person_events();
        let mut snapshot = match censo::begin(&self.host, self.profile.clone()).await {
            Ok(snapshot) => snapshot,
            Err(failure) => {
                return Settled::of(match failure.code {
                    "refused" => Outcome::Failed(Reason::NoAccess),
                    "unknown" => Outcome::Unknown,
                    _ => Outcome::Failed(Reason::Unavailable),
                });
            }
        };
        loop {
            match census_outcome(snapshot.state(), snapshot.session_ended()) {
                Some(settled) => return settled,
                None => loop {
                    match events.recv().await {
                        Ok(PersonEvent::OperationChanged)
                        | Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => break,
                        Ok(PersonEvent::Retired)
                        | Err(tokio::sync::broadcast::error::RecvError::Closed) => {
                            return Settled::of(Outcome::Unknown);
                        }
                        _ => {}
                    }
                },
            }
            snapshot = match censo::standing(&self.host, &self.profile).await {
                Ok(snapshot) => snapshot,
                Err(_) => return Settled::of(Outcome::Unknown),
            };
        }
    }

    async fn iva(&self) -> Settled {
        let Some(years) = self.served_years("iva_wallet_years").await else {
            return Settled::of(Outcome::Failed(Reason::Unavailable));
        };
        let (Some(from), Some(to)) = (years.iter().min(), years.iter().max()) else {
            return Settled::of(Outcome::NothingFound);
        };
        let payload = json!({"profile_id": self.profile, "year_from": from, "year_to": to});
        self.capture("live.iva-wallet.history-capture", payload)
            .await
            .0
    }

    /// The years the backend serves for an area, from the status read.
    async fn served_years(&self, key: &str) -> Option<Vec<u16>> {
        served_years(&self.status().await?, key)
    }

    async fn status(&self) -> Option<Value> {
        read_status(&self.host, &self.person, &self.profile)
            .await
            .ok()
    }

    /// An identity check the backend serves as not offered for the sign-in
    /// method is not asked of AEAT.
    async fn verify(&self, definition: &'static str) -> Settled {
        let Some(status) = self.status().await else {
            return Settled::of(Outcome::Failed(Reason::Unavailable));
        };
        match check_unavailable(&status, definition) {
            Some(false) => {
                self.capture(definition, json!({ "profile_id": self.profile }))
                    .await
                    .0
            }
            Some(true) => Settled::of(Outcome::NotAvailable(Reason::SignInMethod)),
            None => Settled::of(Outcome::Failed(Reason::Unavailable)),
        }
    }

    /// The notifications list, then the documents the backend serves as
    /// still to bring for the read notifications it holds.
    async fn notifications(&self) -> Settled {
        let payload = json!({ "profile_id": self.profile });
        let (mut settled, _) = self.capture("live.notifications.capture", payload).await;
        if matches!(settled.outcome, Outcome::Brought | Outcome::NothingFound) {
            settled.documents = self.status().await.as_ref().and_then(documents_to_bring);
        }
        settled
    }

    async fn document(&self, certificado: String) -> Settled {
        let payload = json!({"profile_id": self.profile, "certificado_id": certificado});
        self.capture("live.notifications.document.capture", payload)
            .await
            .0
    }

    /// The wallet for the declaration period the backend serves; with none
    /// served there is nothing to ask AEAT for.
    async fn wallet(&self) -> Settled {
        let Some(status) = self.status().await else {
            return Settled::of(Outcome::Failed(Reason::Unavailable));
        };
        match wallet_target(&status) {
            Some(Some((year, period))) => {
                let payload = json!({"profile_id": self.profile, "target_year": year,
                    "target_period": period});
                self.capture("live.iva-wallet.capture", payload).await.0
            }
            Some(None) => Settled::of(Outcome::NotAvailable(Reason::NoPeriod)),
            None => Settled::of(Outcome::Failed(Reason::Unavailable)),
        }
    }

    /// The declaration register over the filing years the backend serves,
    /// for every form the registry knows.
    async fn expedientes(&self) -> Settled {
        let Some(years) = self.served_years("filed_declaration_years").await else {
            return Settled::of(Outcome::Failed(Reason::Unavailable));
        };
        let (Some(from), Some(to)) = (years.iter().min(), years.iter().max()) else {
            return Settled::of(Outcome::NothingFound);
        };
        let payload = json!({"profile_id": self.profile, "year_from": from, "year_to": to});
        self.capture("live.expedientes.capture.bulk", payload)
            .await
            .0
    }
}

/// The backend's name for the identity check an admitted definition asks.
fn check_name(definition: &str) -> Option<&'static str> {
    Some(match definition {
        "live.verify.nif-iva" => "nif_iva",
        "live.verify.tgvi" => "tgvi",
        _ => return None,
    })
}

/// Whether the status read serves the check `definition` asks as not
/// available for the sign-in method; none where it does not read as one.
fn check_unavailable(status: &Value, definition: &str) -> Option<bool> {
    let name = check_name(definition)?;
    let check = status["status"]["identity_checks"]
        .as_array()?
        .iter()
        .find(|check| check["check"] == name)?;
    match &check["unavailable"] {
        Value::Null => Some(false),
        Value::String(_) => Some(true),
        _ => None,
    }
}

/// The declaration the status read serves as the wallet's target: none
/// inside where it serves none, and none at all where it does not read.
fn wallet_target(status: &Value) -> Option<Option<(u16, String)>> {
    let target = &status["status"]["iva_wallet_target"];
    if target.is_null() {
        return status["status"].is_object().then_some(None);
    }
    let year = u16::try_from(target["filing_year"].as_u64()?).ok()?;
    let period = target["period"]
        .as_str()
        .filter(|p| (1..=4).contains(&p.len()) && p.bytes().all(|b| b.is_ascii_alphanumeric()))?;
    Some(Some((year, period.to_owned())))
}

/// The AEAT references of the read notifications whose document the status
/// read serves as still to bring; none where it does not read as a bounded
/// list of references.
fn documents_to_bring(status: &Value) -> Option<Vec<String>> {
    let served = status["status"]["notification_documents"].as_array()?;
    if served.len() > NOTIFICATION_LIMIT {
        return None;
    }
    served
        .iter()
        .map(|entry| {
            entry["certificado_id"]
                .as_str()
                .filter(|id| {
                    (1..=64).contains(&id.len()) && id.bytes().all(|b| b.is_ascii_alphanumeric())
                })
                .map(str::to_owned)
        })
        .collect()
}

/// The years `key` of a status read lists; none where it does not read as a
/// bounded list of years.
fn served_years(status: &Value, key: &str) -> Option<Vec<u16>> {
    let years = status["status"][key].as_array()?;
    if years.len() > YEAR_LIMIT {
        return None;
    }
    years
        .iter()
        .map(|year| year.as_u64().and_then(|y| u16::try_from(y).ok()))
        .collect()
}

/// The filing years the Borrador import offers, latest first: exactly the years
/// the backend serves a draft import for, and none where it serves none.
fn borrador_years(status: &Value) -> Vec<u16> {
    let mut years = served_years(status, "borrador_import_years").unwrap_or_default();
    years.sort_unstable_by(|a, b| b.cmp(a));
    years.dedup();
    years
}

/// The official Renta page the backend serves for getting the draft, when it
/// is an address the system browser may be handed; none otherwise.
fn borrador_page(status: &Value) -> Option<String> {
    let page = status["status"]["borrador_page_url"].as_str()?;
    super::external::admit(page).ok()?;
    Some(page.to_owned())
}

/// How the census session's state settles its item; none while it reads. A
/// pull whose AEAT session ended pauses the run like any other capture: with
/// nothing kept the item is read again on resume, otherwise it stays unknown.
fn census_outcome(state: &str, session_ended: bool) -> Option<Settled> {
    let settled = Some(match state {
        "review" => Settled {
            outcome: Outcome::Brought,
            review_pending: true,
            ..Settled::default()
        },
        "done" => Settled::of(Outcome::Brought),
        "stopped" => Settled::of(Outcome::NothingFound),
        "failed" => Settled::of(Outcome::Failed(Reason::Other)),
        "unknown" => Settled::of(Outcome::Unknown),
        _ => return None,
    });
    settled.map(|mut settled| {
        if session_ended {
            settled.session_ended = true;
            if matches!(settled.outcome, Outcome::Failed(_)) {
                settled.outcome = Outcome::Failed(Reason::SessionEnded);
            }
        }
        settled
    })
}

impl run::Driver for RelayDriver {
    async fn run(&self, step: Step) -> Settled {
        let profile = json!({ "profile_id": self.profile });
        match step {
            Step::Census => self.census().await,
            Step::Verify(definition) => self.verify(definition).await,
            Step::Notifications => self.notifications().await,
            Step::Document(certificado) => self.document(certificado).await,
            Step::Iva => self.iva().await,
            Step::Wallet => self.wallet().await,
            Step::Expedientes => self.expedientes().await,
            Step::Discover => {
                let (mut settled, document) = self.capture("live.filed-discover", profile).await;
                settled.discovered = document.as_ref().and_then(outcome::discovered);
                settled
            }
            Step::Filed { year, forms } => {
                let payload = json!({"profile_id": self.profile, "year_from": year,
                    "year_to": year, "modelos": forms});
                self.capture("live.filed-capture.bulk", payload).await.0
            }
            Step::History => self.capture(admitted::WHOLE_HISTORY, profile).await.0,
        }
    }
    async fn current(&self) -> bool {
        let Ok(person) = self.host.person(Some(&self.profile)).await else {
            return false;
        };
        relay::identity(&person)
            .await
            .is_ok_and(|identity| identity == self.identity)
    }
    fn changed(&self) {
        self.host.aeat_sync().changed();
    }
}

/// The status of the session `person` holds. The window reads it again on
/// every cue: a read asked for while one runs shares the one read begun after
/// it.
async fn read_status(host: &ProfileHost, person: &HeldPerson, profile: &str) -> Result<Value> {
    let identity = relay::identity(person).await?;
    host.aeat_sync()
        .status
        .read(identity, || async {
            host.read_run(person, "live.sync.status", json!({ "profile_id": profile }))
                .await
                .map_err(|failure| closed_read_code(&failure))
        })
        .await
        .map_err(bare)
}

/// How a read's failure reads for the window: whether the account changed, or
/// only that there is no answer.
fn closed_read_code(failure: &Failure) -> &'static str {
    if failure.code == "not_signed_in" {
        "not_signed_in"
    } else {
        "unavailable"
    }
}

/// One area as the overview shows it.
#[derive(Debug, PartialEq, Serialize)]
struct StatusArea {
    area: &'static str,
    state: &'static str,
    captured_at: Option<String>,
    last_attempt: Option<Attempt>,
    counts: Vec<CountValue>,
    update: &'static str,
}
#[derive(Debug, PartialEq, Serialize)]
struct Attempt {
    at: String,
    outcome: &'static str,
}
#[derive(Debug, PartialEq, Serialize)]
struct CountValue {
    kind: &'static str,
    value: u64,
}
#[derive(Debug, PartialEq, Serialize)]
pub struct Status {
    profile_id: String,
    areas: Vec<StatusArea>,
    /// The filing years the Borrador import offers, latest first.
    borrador_years: Vec<u16>,
    /// The official Renta page the person gets the draft from themselves.
    borrador_page: Option<String>,
}

/// The window's name for a backend area.
fn window_area(area: &str) -> Option<&'static str> {
    Some(match area {
        "census" => "census",
        "identity_checks" => "identity",
        "notifications" => "notifications",
        "iva_wallet" => "iva",
        "filed_declarations" => "filed",
        "expedientes" => "expedientes",
        "borrador_100" => "borrador",
        _ => return None,
    })
}

fn instant(value: &Value) -> Result<Option<String>> {
    match value {
        Value::Null => Ok(None),
        Value::String(text) if (1..=64).contains(&text.len()) => Ok(Some(text.clone())),
        _ => Err(protocol()),
    }
}

/// The status read's result as the overview's areas: served states, instants
/// and counts only; its refusal names stay here.
fn status_reply(profile: &str, result: &Value) -> Result<Status> {
    let areas = result["status"]["areas"].as_array().ok_or_else(protocol)?;
    let areas = areas
        .iter()
        .map(|entry| {
            let backend = entry["area"].as_str().ok_or_else(protocol)?;
            let area = window_area(backend).ok_or_else(protocol)?;
            let state = match entry["state"].as_str() {
                Some("never_brought") => "never_brought",
                Some("current") => "current",
                Some("possibly_stale") => "possibly_stale",
                Some("unavailable") if entry["refusal"] == "aeat_sync.status.capture_refused" => {
                    "capture_refused"
                }
                Some("unavailable")
                    if entry["refusal"] == "aeat_sync.status.census_history_unreadable" =>
                {
                    "capture_unreadable"
                }
                Some("unavailable") => "unavailable",
                _ => return Err(protocol()),
            };
            let last_attempt = match instant(&entry["last_attempt_at"])? {
                Some(at) => Some(Attempt {
                    at,
                    outcome: match entry["last_attempt_succeeded"].as_bool() {
                        Some(true) => "brought",
                        Some(false) => "failed",
                        None => return Err(protocol()),
                    },
                }),
                None => None,
            };
            let mut counts = Vec::new();
            if let Some(unread) = entry["unread_notification_count"].as_u64() {
                counts.push(CountValue {
                    kind: "unread_notifications",
                    value: unread,
                });
            }
            if let Some(declarations) = entry["expediente_declaration_count"].as_u64() {
                counts.push(CountValue {
                    kind: "expediente_declarations",
                    value: declarations,
                });
            }
            let refused = entry["refused_snapshots"].as_array().map_or(0, Vec::len);
            if refused > 0 && matches!(state, "current" | "possibly_stale") {
                counts.push(CountValue {
                    kind: "borrador_refused",
                    value: refused as u64,
                });
            }
            let periods = &entry["filed_periods"];
            if periods.is_object() {
                for (kind, key) in [
                    ("filed_matched", "matched"),
                    ("filed_aeat_only", "aeat_only"),
                    ("filed_local_only", "local_only"),
                    ("filed_differing", "differing"),
                ] {
                    let value = periods[key].as_u64().ok_or_else(protocol)?;
                    counts.push(CountValue { kind, value });
                }
            }
            Ok(StatusArea {
                area,
                state,
                captured_at: instant(&entry["last_brought_at"])?,
                last_attempt,
                counts,
                update: if area == "borrador" {
                    "import"
                } else {
                    "bring"
                },
            })
        })
        .collect::<Result<Vec<_>>>()?;
    Ok(Status {
        profile_id: profile.to_owned(),
        areas,
        borrador_years: borrador_years(result),
        borrador_page: borrador_page(result),
    })
}

/// What the profile holds per area, as the backend judged it, with states
/// never brought, current, possibly out of date or unavailable.
#[tauri::command]
pub async fn aeat_sync_status(
    host: State<'_, Arc<ProfileHost>>,
    language: String,
) -> Result<Status> {
    if !super::language::supported(&language) {
        return Err(invalid());
    }
    let person = host.person(None).await?;
    let profile = relay::profile_of(&person).await?;
    let result = read_status(&host, &person, &profile).await?;
    status_reply(&profile, &result)
}

/// The secure browser as the setup engine's row reads it.
#[derive(Debug, PartialEq, Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
enum Browser {
    Ready,
    Missing { bytes: Option<u64> },
    Attention,
}
#[derive(Debug, PartialEq, Serialize)]
pub struct Prepared {
    browser: Browser,
    access: &'static str,
}
/// The browser row as the preflight words it: what setup can install or
/// update is missing; anything else needs the row's own recovery.
fn browser(row: Option<&setup_wire::Row>) -> Browser {
    match row.map(|row| row.state) {
        Some(setup_wire::State::Ready) => Browser::Ready,
        Some(setup_wire::State::Absent | setup_wire::State::Stale) => Browser::Missing {
            bytes: row.and_then(|row| row.size_bytes),
        },
        _ => Browser::Attention,
    }
}

/// Whether the secure browser and the AEAT access are ready to sign in. It
/// reaches no network.
#[tauri::command]
pub async fn aeat_sync_prepare(
    host: State<'_, Arc<ProfileHost>>,
    setup: State<'_, Arc<SetupHost>>,
) -> Result<Prepared> {
    let person = host.person(None).await?;
    let profile = relay::profile_of(&person).await?;
    if admitted(admitted::READINESS).is_none() {
        return Err(bare("unavailable"));
    }
    let ready = censo::readiness_read(&host, &person, &profile)
        .await
        .map_err(|_| bare("unavailable"))?
        .ready;
    let row = setup.browser_row(PREPARE_LIMIT).await;
    Ok(Prepared {
        browser: browser(row.as_ref()),
        access: if ready { "ready" } else { "needs_access" },
    })
}

/// What a sign-in waits on, while it does.
#[derive(Clone, Copy, Debug, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SignInStage {
    WaitingForPhone,
}

/// How a settled sign-in reads for the window.
fn signed_in(p: &Value, result: Option<&Value>) -> Result<()> {
    match outcome::terminal(p) {
        None => match result {
            Some(result) if result["result"]["authenticated"] == true => Ok(()),
            Some(_) => Err(bare("refused")),
            None => Err(bare("unavailable")),
        },
        Some(Outcome::Failed(Reason::NoAccess)) => Err(bare("needs_access")),
        Some(Outcome::Failed(_)) => Err(bare("refused")),
        Some(_) => Err(bare("unavailable")),
    }
}

/// Signs in to AEAT with the profile's configured method, reusing a valid
/// session, including one made in the in-app browser. `progress` is told
/// when it waits on the person's phone.
#[tauri::command]
pub async fn aeat_sync_sign_in(
    host: State<'_, Arc<ProfileHost>>,
    progress: Channel<SignInStage>,
) -> Result<()> {
    let person = host.person(None).await?;
    let profile = relay::profile_of(&person).await?;
    let waiting = Arc::new(tokio::sync::Notify::new());
    *lock(&host.aeat_sync().sign_in) = Some(waiting.clone());
    let definition = "auth.session.acquire";
    let mut events = host.sign_in().person_events();
    let subject = relay::subject(&profile);
    let (readiness, submitted) = {
        let _serial = host.serial().await;
        let readiness = censo::readiness(&host, &person, &profile)
            .await
            .map_err(|_| bare("unavailable"))?;
        if !readiness.ready {
            return Err(bare("needs_access"));
        }
        let submitted = relay::submit(&person, definition, &subject, json!({}), true).await;
        (readiness, submitted)
    };
    let operation = match submitted {
        Ok(operation) => operation,
        Err(refused) if refused.code == "refused" => {
            return Err(match outcome::reason(refused.reason.as_deref()) {
                Reason::NoAccess => bare("needs_access"),
                _ => bare("refused"),
            });
        }
        Err(_) => return Err(bare("unavailable")),
    };
    if readiness.provider == "clave_movil" {
        let _ = progress.send(SignInStage::WaitingForPhone);
    }
    let relayed = relay::Relayed {
        person: &person,
        operation,
        definition,
        subject,
    };
    // The acquisition itself cannot be cancelled: a stop ends this wait, and
    // the session it may still make is reused by the next sign-in.
    let followed = tokio::select! {
        followed = relay::follow(&mut events, &relayed, |_| false) => followed,
        () = waiting.notified() => return Err(bare("cancelled")),
    };
    lock(&host.aeat_sync().sign_in).take();
    let p = followed.map_err(|_| bare("unavailable"))?;
    let result = if outcome::terminal(&p).is_none() {
        relay::result(&relayed)
            .await
            .ok()
            .map(|document| document["projection"].clone())
    } else {
        None
    };
    signed_in(&p, result.as_ref())
}

/// Stops a sign-in that waits on the person's phone.
#[tauri::command]
pub fn aeat_sync_sign_in_cancel(host: State<'_, Arc<ProfileHost>>) {
    if let Some(waiting) = lock(&host.aeat_sync().sign_in).take() {
        waiting.notify_one();
    }
}

/// Starts the run for `request`, or reattaches to the one still going on.
/// The request is read here, so a malformed one is refused with a code.
#[tauri::command]
pub async fn aeat_sync_start(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    request: Value,
) -> Result<()> {
    let selection = serde_json::from_value::<Selection>(request).map_err(|_| invalid())?;
    let person = held(&host, &profile).await?;
    let identity = relay::identity(&person).await?;
    let sync = host.aeat_sync();
    let plan = selection.admit(&lock(&sync.scope), &identity)?;
    if let Some(fresh) = sync.begin(&identity, &plan) {
        sync.drive(&host, person, profile, identity, &fresh);
        sync.changed();
    }
    Ok(())
}

/// What the person may choose before a run, as the status read serves it:
/// the areas a run reads from AEAT, and the years and forms of filed
/// declarations under keys the host minted. It reaches no network.
#[tauri::command]
pub async fn aeat_sync_scope(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
) -> Result<scope::Scope> {
    let person = held(&host, &profile).await?;
    let identity = relay::identity(&person).await?;
    let result = read_status(&host, &person, &profile).await?;
    let served = scope::served(&result).ok_or_else(protocol)?;
    lock(&host.aeat_sync().scope)
        .publish(&identity, served)
        .ok_or_else(|| bare("unavailable"))
}

/// Brings the whole filed history, IVA balance and notifications in one
/// operation. It has no stop point: once started it runs to its end. Refused
/// as busy while a run of the session still moves.
#[tauri::command]
pub async fn aeat_sync_whole_history(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
) -> Result<()> {
    let person = held(&host, &profile).await?;
    let identity = relay::identity(&person).await?;
    let sync = host.aeat_sync();
    let fresh = sync
        .begin(&identity, &Plan::whole_history())
        .ok_or_else(|| bare("busy"))?;
    sync.drive(&host, person, profile, identity, &fresh);
    sync.changed();
    Ok(())
}

/// The run of the window's session and its person.
/// The window's session: its person, their identity and their run.
type Session = (HeldPerson, Value, Option<Arc<Mutex<Run>>>);

async fn session(host: &ProfileHost, profile: &str) -> Result<Session> {
    let person = held(host, profile).await?;
    let identity = relay::identity(&person).await?;
    let run = host.aeat_sync().current(&identity);
    Ok((person, identity, run))
}

/// The run now going on or last ended: each area's items and their closed
/// outcomes; null before any.
#[tauri::command]
pub async fn aeat_sync_progress(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
) -> Result<Option<Snapshot>> {
    let (_, _, run) = session(&host, &profile).await?;
    Ok(run.map(|run| run::lock(&run).snapshot()))
}

/// Cues the window to read the run, its results and the overview again.
#[tauri::command]
pub fn aeat_sync_observe(host: State<'_, Arc<ProfileHost>>, updates: Channel<()>) -> u32 {
    let sync = host.aeat_sync();
    let mut changes = sync.changes.subscribe();
    let mut events = host.sign_in().person_events();
    sync.observer
        .observe(host.is_closed(), updates, |updates| async move {
            loop {
                tokio::select! {
                    changed = changes.changed() => if changed.is_err() { break },
                    event = events.recv() => match event {
                        Ok(PersonEvent::RecordsChanged | PersonEvent::Retired)
                        | Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => {}
                        Err(tokio::sync::broadcast::error::RecvError::Closed) => break,
                        _ => continue,
                    },
                }
                if updates.send(()).is_err() {
                    break;
                }
            }
        })
}

/// Ends the cue `subscription`.
#[tauri::command]
pub fn aeat_sync_unobserve(host: State<'_, Arc<ProfileHost>>, subscription: u32) {
    host.aeat_sync().observer.unobserve(subscription);
}

/// Lets the item in flight settle and starts nothing further.
#[tauri::command]
pub async fn aeat_sync_stop(host: State<'_, Arc<ProfileHost>>, profile: String) -> Result<()> {
    let (_, _, run) = session(&host, &profile).await?;
    if let Some(run) = run {
        run::lock(&run).stop();
        host.aeat_sync().changed();
    }
    Ok(())
}

fn refusal(refused: run::Refusal) -> Failure {
    bare(match refused {
        run::Refusal::Invalid => "invalid",
        run::Refusal::Refused => "refused",
        run::Refusal::Unknown => "unknown",
    })
}

/// Reads one area again, or one of its items, on the person's request. An
/// item whose outcome is unknown is read again only once the person was told
/// it may already have been brought.
#[tauri::command]
pub async fn aeat_sync_retry(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    area: Area,
    item: Option<u32>,
    acknowledged_unknown: Option<bool>,
) -> Result<()> {
    let (person, identity, run) = session(&host, &profile).await?;
    let run = run.ok_or_else(invalid)?;
    let follow = run::lock(&run)
        .retry(area, item, acknowledged_unknown == Some(true))
        .map_err(refusal)?;
    if follow {
        host.aeat_sync()
            .drive(&host, person, profile, identity, &run);
    }
    host.aeat_sync().changed();
    Ok(())
}

/// Carries a paused run on from the first item not brought, once the person
/// signed in again.
#[tauri::command]
pub async fn aeat_sync_resume(host: State<'_, Arc<ProfileHost>>, profile: String) -> Result<()> {
    let (person, identity, run) = session(&host, &profile).await?;
    let run = run.ok_or_else(|| bare("refused"))?;
    let follow = run::lock(&run).resume().map_err(refusal)?;
    if follow {
        host.aeat_sync()
            .drive(&host, person, profile, identity, &run);
    }
    host.aeat_sync().changed();
    Ok(())
}

/// One failed part, by its retry address.
#[derive(Debug, PartialEq, Serialize)]
struct FailedPart {
    part: u32,
    year: Option<u16>,
    #[serde(rename = "kind")]
    part_kind: Option<Part>,
    reason: Reason,
}
/// What the run brought for one area.
#[derive(Debug, PartialEq, Serialize)]
struct AreaResult {
    area: Area,
    outcome: Word,
    at: Option<String>,
    new_count: u64,
    changed_count: u64,
    failed: Vec<FailedPart>,
    /// Parts the backend served as not available to ask, so none was asked.
    not_available: Vec<FailedPart>,
    review_pending: bool,
    /// Declaration register only: how many declarations the latest register
    /// read lists, as the status read served it.
    register_count: Option<u64>,
}
#[derive(Debug, PartialEq, Serialize)]
pub struct Results {
    areas: Vec<AreaResult>,
    /// The filed declarations set against the profile's own records, as the
    /// status read classified them.
    filed: Vec<FiledRow>,
    /// The filing years the Borrador import offers, latest first.
    borrador_years: Vec<u16>,
    /// The official Renta page the person gets the draft from themselves.
    borrador_page: Option<String>,
}

/// One filed declaration as the window lists it, without identifiers: the
/// profile's own record, what AEAT showed and the receipt stay apart. Its
/// key is the host's own name for the row; the reads the backend offered on
/// it are served with where each stands.
#[derive(Debug, PartialEq, Serialize)]
pub struct FiledRow {
    form: String,
    year: u16,
    period: Option<String>,
    #[serde(rename = "match")]
    group: &'static str,
    record: Option<FiledRecord>,
    aeat: Option<FiledSeen>,
    receipt: &'static str,
    differences: Vec<&'static str>,
    key: Option<String>,
    actions: Vec<rows::ActionView>,
    /// The period token the backend served for the row's reads; kept here.
    #[serde(skip)]
    read_period: Option<String>,
    /// The reads the backend offered, until the book publishes them.
    #[serde(skip)]
    offered: Vec<RowAction>,
}
#[derive(Debug, PartialEq, Serialize)]
struct FiledRecord {
    status: &'static str,
    on: String,
}
#[derive(Debug, PartialEq, Serialize)]
struct FiledSeen {
    seen_on: String,
}

/// One served filed row in the window's closed words.
fn filed_row(row: &Value) -> Result<FiledRow> {
    let form = row["modelo"]
        .as_str()
        .filter(|form| {
            FORM_LENGTH.contains(&form.len()) && form.bytes().all(|b| b.is_ascii_alphanumeric())
        })
        .ok_or_else(protocol)?
        .to_owned();
    let year = row["filing_year"]
        .as_u64()
        .and_then(|year| u16::try_from(year).ok())
        .ok_or_else(protocol)?;
    let period = match &row["period"] {
        Value::Null => None,
        Value::String(period)
            if (1..=8).contains(&period.len())
                && period.bytes().all(|b| b.is_ascii_alphanumeric()) =>
        {
            Some(period.clone())
        }
        _ => return Err(protocol()),
    };
    let group = match row["match"].as_str() {
        Some("matched") => "matched",
        Some("aeat_only") => "aeat_only",
        Some("local_only") => "local_only",
        Some("differing") => "differing",
        _ => return Err(protocol()),
    };
    let record = match (
        row["local_record"].as_str(),
        instant(&row["local_record_at"])?,
    ) {
        (Some("none"), None) => None,
        (Some("draft"), Some(on)) => Some(FiledRecord {
            status: "draft",
            on,
        }),
        (Some("marked_filed"), Some(on)) => Some(FiledRecord {
            status: "marked_filed",
            on,
        }),
        _ => return Err(protocol()),
    };
    let aeat = instant(&row["aeat_shown_at"])?.map(|seen_on| FiledSeen { seen_on });
    let receipt = match row["receipt_confirmed"].as_bool() {
        Some(true) if aeat.is_some() => "confirmed",
        Some(false) => "not_confirmed",
        _ => return Err(protocol()),
    };
    let differences = row["differences"]
        .as_array()
        .ok_or_else(protocol)?
        .iter()
        .map(|difference| match difference.as_str() {
            Some("status") => Ok("status"),
            _ => Err(protocol()),
        })
        .collect::<Result<Vec<_>>>()?;
    let offered = match &row["remote_reads"] {
        Value::Null => Vec::new(),
        Value::Array(reads) if reads.len() <= RowAction::ALL.len() => reads
            .iter()
            .map(|read| {
                read.as_str()
                    .and_then(RowAction::served)
                    .ok_or_else(protocol)
            })
            .collect::<Result<Vec<_>>>()?,
        _ => return Err(protocol()),
    };
    let read_period = match &row["read_period"] {
        Value::Null => None,
        Value::String(token)
            if (1..=8).contains(&token.len())
                && token.bytes().all(|b| b.is_ascii_alphanumeric()) =>
        {
            Some(token.clone())
        }
        _ => return Err(protocol()),
    };
    if offered.is_empty() != read_period.is_none()
        || (1..offered.len()).any(|at| offered[at - 1] >= offered[at])
        || (offered.contains(&RowAction::Receipt) && aeat.is_none())
    {
        return Err(protocol());
    }
    Ok(FiledRow {
        form,
        year,
        period,
        group,
        record,
        aeat,
        receipt,
        differences,
        key: None,
        actions: Vec::new(),
        read_period,
        offered,
    })
}

/// Files `rows` in the session's book under the keys the host minted, each
/// with its offered reads and where they stand. A row the book cannot hold
/// is served without a key or actions.
fn published(book: &mut rows::Book, identity: &Value, rows: Vec<FiledRow>) -> Vec<FiledRow> {
    book.bind(identity);
    rows.into_iter()
        .map(|mut row| {
            let served = rows::Served {
                form: row.form.clone(),
                year: row.year,
                period: row.read_period.clone(),
                actions: std::mem::take(&mut row.offered),
            };
            if let Some((key, actions)) = book.publish(identity, served) {
                row.key = Some(key);
                row.actions = actions;
            }
            row
        })
        .collect()
}

/// The status read's filed rows; none while filed declarations were never
/// read from AEAT.
fn filed_rows(result: &Value) -> Result<Vec<FiledRow>> {
    let areas = result["status"]["areas"].as_array().ok_or_else(protocol)?;
    let area = areas
        .iter()
        .find(|entry| entry["area"] == "filed_declarations")
        .ok_or_else(protocol)?;
    match &area["filed_rows"] {
        Value::Null => Ok(Vec::new()),
        Value::Array(rows) if rows.len() <= FILED_LIMIT => rows.iter().map(filed_row).collect(),
        _ => Err(protocol()),
    }
}

/// The settled parts whose outcome `pick` reads a reason from.
fn parts(
    settled: &[(&run::Item, Outcome)],
    pick: impl Fn(Outcome) -> Option<Reason>,
) -> Vec<FailedPart> {
    settled
        .iter()
        .filter_map(|(item, outcome)| {
            pick(*outcome).map(|reason| FailedPart {
                part: item.id,
                year: item.year,
                part_kind: item.part,
                reason,
            })
        })
        .collect()
}

/// The run's settled areas, each at the instant the status read last saw it
/// brought, beside the served filed rows and Borrador years.
fn results_reply(run: Option<&Run>, status: Status, filed: Vec<FiledRow>) -> Results {
    let Some(run) = run else {
        return Results {
            areas: Vec::new(),
            filed,
            borrador_years: status.borrador_years,
            borrador_page: status.borrador_page,
        };
    };
    let areas = run
        .areas
        .iter()
        .filter_map(|area| {
            let worst = area.outcome()?;
            let settled: Vec<_> = area
                .items
                .iter()
                .filter_map(|item| item.outcome().map(|o| (item, o)))
                .collect();
            let name = serde_json::to_value(area.area).ok()?;
            let entry = status.areas.iter().find(|entry| name == entry.area);
            let at = entry.and_then(|entry| entry.captured_at.clone());
            let register_count = entry.and_then(|entry| {
                entry
                    .counts
                    .iter()
                    .find(|count| count.kind == "expediente_declarations")
                    .map(|count| count.value)
            });
            let total = settled
                .iter()
                .fold(Counts::default(), |sum, (item, _)| Counts {
                    new: sum.new + item.counts.new,
                    changed: sum.changed + item.counts.changed,
                });
            Some(AreaResult {
                area: area.area,
                outcome: worst.word(),
                at,
                new_count: total.new,
                changed_count: total.changed,
                failed: parts(&settled, |outcome| match outcome {
                    Outcome::Failed(reason) => Some(reason),
                    Outcome::Partial => Some(Reason::Partly),
                    _ => None,
                }),
                not_available: parts(&settled, |outcome| match outcome {
                    Outcome::NotAvailable(reason) => Some(reason),
                    _ => None,
                }),
                review_pending: settled.iter().any(|(item, _)| item.review_pending),
                register_count,
            })
        })
        .collect();
    Results {
        areas,
        filed,
        borrador_years: status.borrador_years,
        borrador_page: status.borrador_page,
    }
}

/// What the last reads came to, per area, from the run and the profile's own
/// records; it reaches no network.
#[tauri::command]
pub async fn aeat_sync_results(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    language: String,
) -> Result<Results> {
    if !super::language::supported(&language) {
        return Err(invalid());
    }
    let (person, identity, run) = session(&host, &profile).await?;
    let result = read_status(&host, &person, &profile).await?;
    let status = status_reply(&profile, &result)?;
    let filed = published(
        &mut lock(&host.aeat_sync().rows),
        &identity,
        filed_rows(&result)?,
    );
    Ok(match run {
        Some(run) => results_reply(Some(&run::lock(&run)), status, filed),
        None => results_reply(None, status, filed),
    })
}

/// How one row action settled, as the window words it.
#[derive(Debug, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "FiledRowActionSettled")
)]
pub struct RowSettled {
    outcome: Word,
    reason: Option<Reason>,
}

/// Settles a claimed row action as unknown unless it settled first: a reply
/// the window stopped waiting for may still have been brought.
struct RowClaim<'a> {
    sync: &'a SyncHost,
    identity: &'a Value,
    key: &'a str,
    action: RowAction,
    settled: bool,
}
impl RowClaim<'_> {
    fn settle(mut self, outcome: Outcome) {
        self.settled = true;
        lock(&self.sync.rows).settle(self.identity, self.key, self.action, outcome);
        self.sync.changed();
    }
}
impl Drop for RowClaim<'_> {
    fn drop(&mut self) {
        if !self.settled {
            lock(&self.sync.rows).settle(self.identity, self.key, self.action, Outcome::Unknown);
            self.sync.changed();
        }
    }
}

/// How a settled row action reads for the window.
fn row_settled(outcome: Outcome) -> RowSettled {
    RowSettled {
        outcome: outcome.word(),
        reason: match outcome {
            Outcome::Failed(reason) => Some(reason),
            _ => None,
        },
    }
}

/// Reads AEAT for one filed declaration the window was served, named by the
/// key the host minted and one of the actions the backend offered on it.
/// Refused while a run goes on; an action whose last outcome was unknown is
/// read again only once the person was told it may already have been
/// brought.
#[tauri::command]
pub async fn aeat_sync_row_action(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    row: String,
    action: RowAction,
    acknowledged_unknown: Option<bool>,
) -> Result<RowSettled> {
    let (person, identity, run) = session(&host, &profile).await?;
    if run.is_some_and(|run| run::lock(&run).active()) {
        return Err(bare("busy"));
    }
    let definition = action.definition();
    if admitted(definition).is_none() {
        return Err(invalid());
    }
    let sync = host.aeat_sync();
    let served = lock(&sync.rows)
        .claim(&identity, &row, action, acknowledged_unknown == Some(true))
        .map_err(|refused| {
            bare(match refused {
                rows::Refusal::Invalid => "invalid",
                rows::Refusal::Busy => "busy",
                rows::Refusal::Unknown => "unknown",
            })
        })?;
    let claim = RowClaim {
        sync,
        identity: &identity,
        key: &row,
        action,
        settled: false,
    };
    sync.changed();
    let Some(payload) = rows::payload(&profile, &served) else {
        claim.settle(Outcome::Failed(Reason::Other));
        return Err(invalid());
    };
    let driver = RelayDriver {
        host: host.inner().clone(),
        person,
        profile: profile.clone(),
        identity: identity.clone(),
    };
    let (settled, _) = driver.capture(definition, payload).await;
    claim.settle(settled.outcome);
    Ok(row_settled(settled.outcome))
}

/// One notification as the window lists it. Its only identifier is the AEAT
/// reference of its document, served where AEAT shows it read: only then may
/// the document be fetched or opened.
#[derive(Debug, PartialEq, Serialize)]
pub struct NotificationRow {
    subject: String,
    sender: &'static str,
    received_on: String,
    read: bool,
    read_on: Option<String>,
    document: Option<String>,
}

fn text(value: &Value) -> Result<String> {
    value
        .as_str()
        .filter(|text| text.len() <= TEXT_LIMIT)
        .map(str::to_owned)
        .ok_or_else(protocol)
}

/// The rows of the latest notifications capture, with their read state and,
/// where read, their document's reference. The notifications listed are
/// those of AEAT's own mailbox.
fn notification_rows(shown: &Value) -> Result<Vec<NotificationRow>> {
    let rows = shown["rows"].as_array().ok_or_else(protocol)?;
    rows.iter()
        .take(NOTIFICATION_LIMIT)
        .map(|row| {
            let read = row["leida"] == true;
            Ok(NotificationRow {
                subject: text(&row["concepto"])?,
                sender: "AEAT",
                received_on: text(&row["fecha_emision"])?,
                read,
                read_on: if read && row["fecha_notificacion"].is_string() {
                    Some(text(&row["fecha_notificacion"])?)
                } else {
                    None
                },
                document: notification_document::read_reference(row),
            })
        })
        .collect()
}

/// The notification rows with their read state and, where read, their
/// document's reference: the profile views' own read of the latest capture.
#[tauri::command]
pub async fn aeat_sync_notifications(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
) -> Result<Vec<NotificationRow>> {
    let identity = relay::identity(&held(&host, &profile).await?).await?;
    let shown = host
        .aeat_sync()
        .notifications
        .read(identity, || async {
            host.notifications_read(Some(&profile))
                .await
                .map(|(_, shown)| shown)
                .map_err(|failure| closed_read_code(&failure))
        })
        .await
        .map_err(bare)?;
    match shown {
        Some(shown) => notification_rows(&shown),
        None => Ok(Vec::new()),
    }
}

/// A Borrador PDF picked in the native dialog: its token and file name.
#[derive(Debug, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
pub struct BorradorFile {
    token: String,
    name: String,
}

/// Opens the native dialog for a Borrador 100 PDF; null when it closes
/// without a choice. The path stays in the host.
#[tauri::command]
pub async fn aeat_sync_borrador_pick<R: tauri::Runtime>(
    host: State<'_, Arc<ProfileHost>>,
    window: tauri::WebviewWindow<R>,
) -> Result<Option<BorradorFile>> {
    let picked = host
        .pick_one(window, Purpose::Borrador, BORRADOR_KINDS)
        .await?;
    Ok(picked.map(|picked| BorradorFile {
        token: picked.token,
        name: picked.name,
    }))
}

/// What importing a Borrador came to: a draft stored or resolved, with the
/// backend's outcome token, how many boxes were read but not kept and the
/// stored draft it came to; a refusal, with the sentence the application
/// served for it where the host relayed one; or a file that held no draft.
#[derive(Debug, PartialEq, Serialize)]
#[serde(untagged)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "BorradorGuideImport")
)]
pub enum BorradorImported {
    Stored {
        outcome: BorradorServedOutcome,
        /// Boxes the draft printed that its revision does not declare: read
        /// but not kept.
        unowned: u64,
        snapshot: BorradorStored,
    },
    Refused {
        outcome: BorradorRefused,
        /// The application's sentence for the refusal, as served; none where
        /// it served none.
        reason: Option<String>,
    },
    NothingFound {
        outcome: BorradorNothingFound,
    },
}
impl BorradorImported {
    const NOTHING_FOUND: Self = Self::NothingFound {
        outcome: BorradorNothingFound::NothingFound,
    };
    fn refused(reason: Option<String>) -> Self {
        Self::Refused {
            outcome: BorradorRefused::Refused,
            reason,
        }
    }
}

/// The outcomes the backend serves for a draft that was read: whether it was
/// stored as the active one, or resolved to one already stored.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(test, derive(schemars::JsonSchema))]
pub enum BorradorServedOutcome {
    Captured,
    CapturedSuperseded,
    AlreadyActive,
    ResolvedSuperseded,
    ResolvedDiscarded,
}

/// The outcome of an import the application refused.
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(test, derive(schemars::JsonSchema))]
pub enum BorradorRefused {
    Refused,
}

/// The outcome of an import whose file held no draft.
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(test, derive(schemars::JsonSchema))]
pub enum BorradorNothingFound {
    NothingFound,
}

/// Where a stored draft stands in its lifecycle.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "BorradorDraftState")
)]
pub enum BorradorState {
    Active,
    Superseded,
    Discarded,
}

/// The stored draft an import came to, as the backend summarised it: its
/// year, when it was stored, its counts and its lifecycle state. Never its
/// identity, source or values.
#[derive(Debug, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "BorradorImportedSnapshot")
)]
pub struct BorradorStored {
    filing_year: u16,
    captured_at: String,
    binding_count: u64,
    printed_observation_count: u64,
    state: BorradorState,
}

/// The served snapshot summary as the window's stored draft; none where the
/// backend served it out of shape.
fn borrador_stored(snapshot: &Value) -> Option<BorradorStored> {
    Some(BorradorStored {
        filing_year: snapshot["filing_year"]
            .as_u64()
            .and_then(|year| u16::try_from(year).ok())?,
        captured_at: instant(&snapshot["captured_at"]).ok()??,
        binding_count: snapshot["binding_count"].as_u64()?,
        printed_observation_count: snapshot["printed_observation_count"].as_u64()?,
        state: serde_json::from_value(snapshot["state"].clone()).ok()?,
    })
}

/// The outcome token the backend served, if it is one of the five it defines.
fn borrador_outcome(result: &Value) -> Option<BorradorServedOutcome> {
    serde_json::from_value(result["outcome"].clone()).ok()
}

/// The import's result as the window's outcome and unkept-box count. A draft
/// that kept no binding value but kept printed boxes for comparison was found.
fn borrador_import_reply(result: &Value) -> Result<BorradorImported> {
    let snapshot = &result["snapshot"];
    if snapshot["binding_count"].as_u64() == Some(0)
        && snapshot["printed_observation_count"].as_u64().unwrap_or(0) == 0
    {
        return Ok(BorradorImported::NOTHING_FOUND);
    }
    match (borrador_stored(snapshot), borrador_outcome(result)) {
        (Some(snapshot), Some(outcome)) => Ok(BorradorImported::Stored {
            outcome,
            unowned: result["unowned_casillas"]
                .as_array()
                .map_or(0, |unowned| unowned.len() as u64),
            snapshot,
        }),
        _ => Err(bare("unknown")),
    }
}

/// How a failed import reads to the window: an outcome nobody can confirm is
/// a rejection; any other failure is a refusal, carrying the sentence the
/// application served for it where the host relayed one.
fn borrador_import_failure(failure: Failure) -> Result<BorradorImported> {
    if failure.code == "unknown" || failure.code == "saved_unread" {
        return Err(bare("unknown"));
    }
    Ok(BorradorImported::refused(failure.refusal_words))
}

/// Imports a Borrador 100 document the person picked, named by its file
/// token, for the filing year the person chose.
#[tauri::command]
pub async fn aeat_sync_borrador_import(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    file: String,
    year: Option<u16>,
) -> Result<BorradorImported> {
    let year = year.ok_or_else(invalid)?;
    let person = held(&host, &profile).await?;
    let path = host.picked(&person, &file, Purpose::Borrador).await?;
    let payload = json!({
        "profile_id": profile,
        "source_path": super::picked_files::path_text(&path)?,
        "filing_year": year,
        "period": {"filing_year": year, "code": BORRADOR_PERIOD},
    });
    let imported = {
        let _serial = host.serial().await;
        host.run(&person, "live.borrador.100.import", payload, true)
            .await
    };
    match imported {
        Ok(result) => borrador_import_reply(&result),
        Err(failure) => borrador_import_failure(failure),
    }
}

/// The Borrador 100 drafts the profile holds, as the full human read serves
/// them: the stored drafts the selector names, with each capture's
/// provenance. It reaches no network.
#[tauri::command]
pub async fn aeat_sync_borrador_read(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    selector: borrador::Selector,
) -> Result<Value> {
    borrador::read(&host, borrador::Reading::Read, profile, selector).await
}

/// The same drafts as the query serves them, without the capture's
/// provenance. It reaches no network.
#[tauri::command]
pub async fn aeat_sync_borrador_query(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    selector: borrador::Selector,
) -> Result<Value> {
    borrador::read(&host, borrador::Reading::Query, profile, selector).await
}

/// The year's newest readable Borrador 100 draft beside the saved Modelo 100
/// calculation, box by box, in `language`. It reaches no network and changes
/// no record.
#[tauri::command]
pub async fn aeat_sync_borrador_compare(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    year: u16,
    language: String,
) -> Result<Value> {
    borrador::compare(&host, profile, year, language).await
}

pub fn commands<R: tauri::Runtime>() -> crate::app::Commands<R> {
    crate::app::commands![
        aeat_sync_status,
        aeat_sync_prepare,
        aeat_sync_sign_in,
        aeat_sync_sign_in_cancel,
        aeat_sync_start,
        aeat_sync_scope,
        aeat_sync_whole_history,
        aeat_sync_progress,
        aeat_sync_observe,
        aeat_sync_unobserve,
        aeat_sync_stop,
        aeat_sync_retry,
        aeat_sync_resume,
        aeat_sync_results,
        aeat_sync_row_action,
        aeat_sync_notifications,
        aeat_sync_notification_document,
        aeat_sync_notification_document_capture,
        aeat_sync_borrador_pick,
        aeat_sync_borrador_import,
        aeat_sync_borrador_read,
        aeat_sync_borrador_query,
        aeat_sync_borrador_compare
    ]
}

#[cfg(test)]
mod tests;
#[cfg(test)]
mod window_schema;
