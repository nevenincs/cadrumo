//! The held person's registered-operation relay, shared by the host modules
//! that submit through it: submission, observation until a projection
//! settles, the result read, and the closed failure codes the window maps to
//! its own words. No operation's meaning lives here.
use crate::agent::person::{HeldPerson, PersonEvent};
use cadrumo_application::diagnostics::service::{DetailAnswer, SettleWake};
use cadrumo_application::error::application::ApplicationError;
use cadrumo_application::runtime_client::framing::MAXIMUM_SECRET_BYTES;
use serde::Serialize;
use serde_json::{Value, json};
use std::{sync::Mutex, time::Duration};

/// How long a submitted operation is followed before its outcome is unknown.
pub(crate) const SETTLE_LIMIT: Duration = Duration::from_secs(90);
/// The runtime's refusal of an operation it no longer knows.
pub(crate) const UNKNOWN_OPERATION: &str = "unknown_operation";

/// Execution is definitively stopped; its previously published effect remains
/// unresolved. This is presentation evidence, never a no-write/rollback claim.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct TerminalFailure {
    pub(crate) operation_id: String,
    pub(crate) definition_id: String,
    pub(crate) effect: TerminalFailureEffect,
    pub(crate) refusal_words: Option<String>,
}
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum TerminalFailureEffect {
    Unknown,
    Partial,
    Updated,
}

#[derive(Debug, Serialize)]
pub struct Failure {
    pub(crate) code: &'static str,
    pub(crate) operation_id: Option<String>,
    /// The runtime's closed refusal code, where one was given.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) reason: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) terminal_failure: Option<Box<TerminalFailure>>,
    /// The finished sentence the application served for a refusal, in the
    /// language it worded it in, where the operation serves one. The window
    /// shows it as served.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) refusal_words: Option<String>,
    /// The step the application served for putting a refusal right, as
    /// served, where it served one. The window runs only kinds it knows.
    /// Boxed: few refusals carry one, and every relay result carries the room.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) next_step: Option<Box<Value>>,
}
impl Failure {
    pub(crate) fn new(code: &'static str) -> Self {
        Self {
            code,
            operation_id: None,
            reason: None,
            terminal_failure: None,
            refusal_words: None,
            next_step: None,
        }
    }
}
impl From<ApplicationError> for Failure {
    fn from(_: ApplicationError) -> Self {
        Self::new("unavailable")
    }
}
pub(crate) type Result<T> = std::result::Result<T, Failure>;
pub(crate) fn lock<T>(value: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    value.lock().unwrap_or_else(|e| e.into_inner())
}
pub(crate) fn protocol() -> Failure {
    Failure::new("unavailable")
}

pub(crate) async fn identity(person: &HeldPerson) -> Result<Value> {
    let person = person.clone();
    // The same mutex is held by blocking IPC exchanges. Never wait on it
    // on a Tokio executor thread: that can also starve the read's timer.
    Ok(super::blocking(move || Ok(lock(&person).identity.clone())).await?)
}
pub(crate) async fn profile_of(person: &HeldPerson) -> Result<String> {
    Ok(identity(person).await?["profile_id"]
        .as_str()
        .ok_or_else(protocol)?
        .to_owned())
}
pub(crate) async fn call(person: &HeldPerson, request: Value) -> Result<Value> {
    let person = person.clone();
    Ok(super::blocking(move || lock(&person).exchange(request)).await?)
}

/// A request whose text is overwritten when it is dropped, sent or not. Its
/// value can be borrowed but never moved out, so no unwiped copy outlives it.
pub(crate) struct Wiped(pub(crate) Value);
/// Says that a request is there, never what it holds.
impl std::fmt::Debug for Wiped {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str("Wiped(..)")
    }
}
impl Drop for Wiped {
    fn drop(&mut self) {
        cadrumo_application::person_operations::sensitive::wipe(&mut self.0);
    }
}

/// The JSON object a command's raw body carries, for private input that
/// never travels as an ordinary argument. The body is read from a copy that
/// is overwritten once parsed, and anything but an object within `limit`
/// bytes is refused.
pub(crate) fn wiped_body(body: &tauri::ipc::InvokeBody, limit: usize) -> Result<Wiped> {
    let tauri::ipc::InvokeBody::Raw(bytes) = body else {
        return Err(Failure::new("invalid"));
    };
    // A derived reader also takes an array of fields: only an object is read.
    if bytes.len() > limit || bytes.trim_ascii_start().first() != Some(&b'{') {
        return Err(Failure::new("invalid"));
    }
    let copied = zeroize::Zeroizing::new(bytes.to_vec());
    let parsed = serde_json::from_slice(&copied).map_err(|_| Failure::new("invalid"))?;
    let read = Wiped(parsed);
    if !read.0.is_object() {
        return Err(Failure::new("invalid"));
    }
    Ok(read)
}
pub(crate) async fn call_wiping(person: &HeldPerson, request: Wiped) -> Result<Value> {
    let person = person.clone();
    Ok(super::blocking(move || {
        let mut request = request;
        lock(&person).exchange_wiping(&mut request.0)
    })
    .await?)
}

/// One operation this host submitted, as the relay names it.
pub(crate) struct Relayed<'a> {
    pub(crate) person: &'a HeldPerson,
    pub(crate) operation: String,
    pub(crate) definition: &'a str,
    pub(crate) subject: String,
}

pub(crate) fn subject(profile: &str) -> String {
    format!("profile:{profile}")
}

/// Submits `payload` for `definition` and answers the operation id. A refused
/// submission is `refused` with the relay's code; one whose answer was lost
/// is `unknown` for a mutation, which may have been admitted.
pub(crate) async fn submit(
    person: &HeldPerson,
    definition: &str,
    subject: &str,
    payload: Value,
    mutation: bool,
) -> Result<String> {
    let submitted = call(
        person,
        json!({"action":"operation_submit", "definition_id":definition,
        "subject_ref":subject, "payload":payload}),
    )
    .await;
    accepted(submitted, mutation)
}

/// The submission request for `payload`, which is moved into it, not copied.
pub(crate) fn submission(definition: &str, subject: &str, payload: Value) -> Wiped {
    let mut request = Wiped(
        json!({"action":"operation_submit", "definition_id":definition,
        "subject_ref":subject, "payload":null}),
    );
    request.0["payload"] = payload;
    request
}

/// The secret submission request for `payload`, with `secret` moved into it,
/// not copied: its text is overwritten when the request is dropped. `secret`
/// is the exact text of the runtime's secret frame, in the form the
/// definition's executor parses, and is refused here, before it reaches the
/// relay, unless it fits one frame: the relay ends the held session for a
/// request it cannot take.
pub(crate) fn secret_submission(
    definition: &str,
    subject: &str,
    payload: Value,
    secret: String,
) -> Result<Wiped> {
    let mut request = Wiped(
        json!({"action":"operation_secret_submit", "definition_id":definition,
        "subject_ref":subject, "payload":null, "secret":null}),
    );
    request.0["payload"] = payload;
    request.0["secret"] = Value::String(secret);
    let bytes = request.0["secret"].as_str().map_or(0, str::len);
    if !(1..=MAXIMUM_SECRET_BYTES).contains(&bytes) {
        return Err(Failure::new("invalid"));
    }
    admit_size(&request.0)?;
    Ok(request)
}

/// Submits `payload` for `definition`, whose contract requires an ephemeral
/// secret, and hands the runtime `secret` on its secret frame; answers the
/// operation id once the operation is started. A refusal is `refused` with the
/// relay's code, and nothing was sent on the secret frame unless the runtime
/// had said it was ready for it. A lost answer is `unknown`: the secret may
/// have been taken, and nothing is retried. The request, `secret` included,
/// is overwritten once it is sent.
pub(crate) async fn submit_secret(
    person: &HeldPerson,
    definition: &str,
    subject: &str,
    payload: Value,
    secret: String,
) -> Result<String> {
    let request = secret_submission(definition, subject, payload, secret)?;
    submit_wiping(person, request, true).await
}

/// The relay ends the held session for a payload over its own bound, so the
/// host refuses one well before it: number spellings can differ between the
/// two JSON encoders by a character or two.
const PAYLOAD_HEADROOM: usize = 256;
/// The longest payload, in bytes of compact JSON, the host sends: the
/// document the native relay carries, less the headroom.
pub(crate) const PAYLOAD_LIMIT: usize =
    cadrumo_application::person_operations::protocol::PROJECTION_DOCUMENT_MAX_BYTES
        - PAYLOAD_HEADROOM;

/// Refuses a submission the relay could not take, before anything is written
/// to it. A request that is too large is the window's to make smaller; the
/// host never splits one.
pub(crate) fn admit_size(document: &Value) -> Result<()> {
    let fits_payload = crate::agent::person::encoded(&document["payload"]).bytes <= PAYLOAD_LIMIT;
    if !fits_payload || !crate::agent::person::request_fits(document) {
        return Err(Failure::new("too_large"));
    }
    Ok(())
}

/// As [`submit`], for a request built by [`submission`]: its text is
/// overwritten once it is sent.
pub(crate) async fn submit_wiping(
    person: &HeldPerson,
    request: Wiped,
    mutation: bool,
) -> Result<String> {
    accepted(call_wiping(person, request).await, mutation)
}

fn accepted(submitted: Result<Value>, mutation: bool) -> Result<String> {
    let lost = || Failure::new(if mutation { "unknown" } else { "unavailable" });
    let submitted = submitted.map_err(|_| lost())?;
    if submitted["kind"] == "operation_refused" {
        // The relay answers "unavailable" when the runtime's reply was lost
        // after the submission was written: a mutation may have been taken.
        if mutation && submitted["code"] == "unavailable" {
            return Err(lost());
        }
        let mut refused = Failure::new("refused");
        refused.reason = submitted["code"].as_str().map(str::to_owned);
        return Err(refused);
    }
    Ok(submitted["operation_id"]
        .as_str()
        .filter(|id| super::setup::wire::is_hex64(id))
        .ok_or_else(lost)?
        .to_owned())
}

/// The operation's current public projection, checked to be the one submitted.
pub(crate) async fn observe(relayed: &Relayed<'_>) -> Result<Value> {
    let reply = call(
        relayed.person,
        json!({"action":"operation_observe", "operation_id":relayed.operation, "after_cursor":0}),
    )
    .await?;
    // The runtime no longer knows the operation: there is nothing more to
    // observe of it, though a write it no longer knows may still have taken
    // effect. Its caller says which.
    if reply["kind"] == "operation_refused" && reply["code"] == UNKNOWN_OPERATION {
        let mut gone = Failure::new("not_admitted");
        gone.reason = Some(UNKNOWN_OPERATION.into());
        return Err(gone);
    }
    let p = &reply["observation"]["projection"];
    if reply["kind"] != "operation_observed"
        || p["operation_id"] != relayed.operation
        || p["definition_id"] != relayed.definition
        || p["subject_ref"] != relayed.subject
    {
        return Err(protocol());
    }
    Ok(p.clone())
}

/// Observes until the operation is terminal or `stop` accepts its projection,
/// waking on the runtime's change cue rather than a timer. Subscribe `events`
/// before submitting: the observe request installs the watch before answering,
/// so a fast settlement cannot lose its wake.
pub(crate) async fn follow(
    events: &mut tokio::sync::broadcast::Receiver<PersonEvent>,
    relayed: &Relayed<'_>,
    stop: impl Fn(&Value) -> bool,
) -> Result<Value> {
    follow_traced(events, relayed, stop, &mut FollowTrace::default()).await
}

/// What following an operation saw so far: its observes, their time, how many
/// of the waits between them a cue ended, and what woke the last one. Kept by
/// the caller, so a follow cut off by its bound still tells how far it got.
#[derive(Clone, Copy, Debug)]
pub(crate) struct FollowTrace {
    pub(crate) observes: u32,
    pub(crate) cues: u32,
    pub(crate) observe: Duration,
    pub(crate) wake: SettleWake,
}
impl Default for FollowTrace {
    fn default() -> Self {
        Self {
            observes: 0,
            cues: 0,
            observe: Duration::ZERO,
            wake: SettleWake::First,
        }
    }
}

/// [`follow`], noting in `trace` what each observe took and what woke it.
pub(crate) async fn follow_traced(
    events: &mut tokio::sync::broadcast::Receiver<PersonEvent>,
    relayed: &Relayed<'_>,
    stop: impl Fn(&Value) -> bool,
    trace: &mut FollowTrace,
) -> Result<Value> {
    let mut recheck = FOLLOW_RECHECK_FIRST;
    loop {
        let started = std::time::Instant::now();
        let projection = observe(relayed).await;
        trace.observes = trace.observes.saturating_add(1);
        trace.observe += started.elapsed();
        let projection = projection?;
        if projection["lifecycle"] == "terminal" || stop(&projection) {
            return Ok(projection);
        }
        // The runtime's cue is how a settlement is normally learned; looking
        // again after a bound keeps a late or lost cue from holding a settled
        // answer back until some unrelated change wakes this wait.
        let cued = next_cue(events, recheck).await?;
        if cued {
            trace.cues = trace.cues.saturating_add(1);
        }
        trace.wake = if cued {
            SettleWake::Cue
        } else {
            SettleWake::Recheck
        };
        recheck = next_recheck(recheck, cued);
    }
}

/// The first wait for an operation cue before observing again, and the
/// longest it grows to while no cue arrives.
const FOLLOW_RECHECK_FIRST: Duration = Duration::from_millis(250);
const FOLLOW_RECHECK_LONGEST: Duration = Duration::from_secs(1);

/// The next wait: back to the first after a cue, else twice the last, at most the longest.
fn next_recheck(last: Duration, cued: bool) -> Duration {
    if cued {
        FOLLOW_RECHECK_FIRST
    } else {
        (last * 2).min(FOLLOW_RECHECK_LONGEST)
    }
}

/// Waits up to `wait` for a cue that an operation may have advanced: true for
/// a cue (or missed events), false when the wait ran out, an error when the
/// session is gone.
async fn next_cue(
    events: &mut tokio::sync::broadcast::Receiver<PersonEvent>,
    wait: Duration,
) -> Result<bool> {
    let cue = async {
        loop {
            match events.recv().await {
                Ok(PersonEvent::OperationChanged)
                | Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => return Ok(true),
                Ok(PersonEvent::Retired)
                | Err(tokio::sync::broadcast::error::RecvError::Closed) => return Err(protocol()),
                _ => {}
            }
        }
    };
    tokio::time::timeout(wait, cue).await.unwrap_or(Ok(false))
}

/// Asks the runtime to stop a read without effect that the window stopped
/// waiting for, so its worker does not go on computing an answer nobody
/// reads. Only a read its runtime says can be cancelled now is asked, at the
/// revision just observed; a read that settled meanwhile, a refusal or a lost
/// reply leaves nothing more to do. Never for a mutation: its outcome stays
/// unknown, and nothing is sent for it again.
pub(crate) async fn abandon(relayed: &Relayed<'_>) {
    let Ok(p) = observe(relayed).await else {
        return;
    };
    if p["lifecycle"] == "terminal" || p["cancellable_now"] != true {
        return;
    }
    let _ = call(
        relayed.person,
        json!({"action":"operation_cancel", "operation_id":relayed.operation,
            "expected_revision":p["revision"]}),
    )
    .await;
}

/// The longest sentence a refusal is relayed with.
const REFUSAL_WORDS_LIMIT: usize = 1024;

/// The finished sentence a registered error detail carries for the refusal,
/// where it carries one within the bound. The host words nothing itself.
pub(crate) fn refusal_words(detail: &Value) -> Option<String> {
    detail["refusal_words"]
        .as_str()
        .map(str::trim)
        .filter(|words| !words.is_empty() && words.chars().count() <= REFUSAL_WORDS_LIMIT)
        .map(str::to_owned)
}

/// The settled operation's result document, or its declared refusal detail.
pub(crate) async fn result(relayed: &Relayed<'_>) -> Result<Value> {
    answered(relayed).await.0
}

/// The settled operation's document as [`result`] reads it, with the
/// runtime's own answer where the relay could not read the detail a stop
/// recorded: what a `no_result` stood for, for the log.
pub(crate) async fn answered(relayed: &Relayed<'_>) -> (Result<Value>, Option<DetailAnswer>) {
    let result = match call(
        relayed.person,
        json!({"action":"operation_result", "operation_id":relayed.operation}),
    )
    .await
    {
        Ok(result) => result,
        Err(failure) => return (Err(failure), None),
    };
    if result["kind"] == "operation_refused" {
        // The relay's closed code says why nothing could be read; the failure
        // stays `unavailable` for every caller.
        let mut refused = protocol();
        refused.reason = result["code"].as_str().map(str::to_owned);
        let answer = result["answer"].as_str().and_then(DetailAnswer::parse);
        return (Err(refused), answer);
    }
    if result["kind"] != "operation_result"
        || result["operation_id"] != relayed.operation
        || result["definition_id"] != relayed.definition
    {
        return (Err(protocol()), None);
    }
    (Ok(result["document"].clone()), None)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_refusal_is_relayed_with_only_a_bounded_sentence_the_application_served() {
        let served = json!({"detail_version":1,"kind":"registered_error","refusal_words":" Row 2 needs a date of birth. "});
        assert_eq!(
            refusal_words(&served).as_deref(),
            Some("Row 2 needs a date of birth.")
        );
        for unserved in [
            json!({"kind":"registered_error"}),
            json!({"refusal_words":""}),
            json!({"refusal_words":"   "}),
            json!({"refusal_words":7}),
            json!({"refusal_words":"a".repeat(REFUSAL_WORDS_LIMIT + 1)}),
            json!(null),
        ] {
            assert_eq!(refusal_words(&unserved), None, "{unserved}");
        }
    }

    #[tokio::test(start_paused = true)]
    async fn a_follow_looks_again_when_no_cue_arrives_within_its_bound() {
        let (sender, mut events) = tokio::sync::broadcast::channel(4);
        let started = tokio::time::Instant::now();
        assert!(!next_cue(&mut events, FOLLOW_RECHECK_FIRST).await.unwrap());
        assert_eq!(started.elapsed(), FOLLOW_RECHECK_FIRST);
        // Other cues are not an operation's and do not end the wait early.
        sender.send(PersonEvent::RecordsChanged).unwrap();
        sender.send(PersonEvent::LanguageChanged).unwrap();
        let started = tokio::time::Instant::now();
        assert!(!next_cue(&mut events, FOLLOW_RECHECK_LONGEST).await.unwrap());
        assert_eq!(started.elapsed(), FOLLOW_RECHECK_LONGEST);
    }

    #[test]
    fn the_recheck_backs_off_to_one_second_and_a_cue_resets_it() {
        let ms = Duration::from_millis;
        let mut wait = FOLLOW_RECHECK_FIRST;
        let mut seen = vec![wait];
        for _ in 0..4 {
            wait = next_recheck(wait, false);
            seen.push(wait);
        }
        assert_eq!(seen, [ms(250), ms(500), ms(1000), ms(1000), ms(1000)]);
        assert_eq!(next_recheck(ms(1000), true), ms(250));
        assert_eq!(next_recheck(ms(250), true), ms(250));
    }

    #[tokio::test(start_paused = true)]
    async fn an_operation_cue_or_missed_events_end_the_wait_at_once() {
        let (sender, mut events) = tokio::sync::broadcast::channel(2);
        sender.send(PersonEvent::OperationChanged).unwrap();
        let started = tokio::time::Instant::now();
        assert!(next_cue(&mut events, FOLLOW_RECHECK_LONGEST).await.unwrap());
        assert_eq!(started.elapsed(), Duration::ZERO);
        for _ in 0..3 {
            sender.send(PersonEvent::RecordsChanged).unwrap();
        }
        assert!(next_cue(&mut events, FOLLOW_RECHECK_LONGEST).await.unwrap());
    }

    #[tokio::test(start_paused = true)]
    async fn a_retired_or_closed_session_ends_the_follow() {
        let (sender, mut events) = tokio::sync::broadcast::channel(2);
        sender.send(PersonEvent::Retired).unwrap();
        assert!(next_cue(&mut events, FOLLOW_RECHECK_LONGEST).await.is_err());
        drop(sender);
        assert!(next_cue(&mut events, FOLLOW_RECHECK_LONGEST).await.is_err());
    }

    #[test]
    fn a_raw_body_is_read_only_as_one_bounded_object() {
        let raw = |text: &str| tauri::ipc::InvokeBody::Raw(text.as_bytes().to_vec());
        let read = wiped_body(&raw(r#" {"amount":1234.56,"iban":"ES00"}"#), 64).unwrap();
        assert_eq!(read.0["amount"], 1234.56);
        for refused in [
            raw(r#"["amount",1]"#),
            raw("{"),
            raw(&format!(r#"{{"pad":"{}"}}"#, "a".repeat(64))),
            tauri::ipc::InvokeBody::Json(json!({"amount": 1})),
        ] {
            assert_eq!(wiped_body(&refused, 64).unwrap_err().code, "invalid");
        }
        let mut read = read;
        cadrumo_application::person_operations::sensitive::wipe(&mut read.0);
        assert_eq!(read.0, json!({"amount": 0, "iban": ""}));
    }

    #[test]
    fn a_secret_submission_names_the_relays_members_and_keeps_no_text_once_dropped() {
        let request = secret_submission(
            "auth.credential.save",
            "profile:00000000-0000-4000-8000-000000000000",
            json!({"provider": "certificate"}),
            r#"{"password":"horse-staple"}"#.to_owned(),
        )
        .unwrap();
        let (_, members) = cadrumo_application::person_operations::relay::RELAY_ACTION_KEYS
            .iter()
            .find(|(action, _)| *action == "operation_secret_submit")
            .unwrap();
        let mut named: Vec<&str> = request
            .0
            .as_object()
            .unwrap()
            .keys()
            .map(String::as_str)
            .collect();
        named.sort_unstable();
        let mut relay: Vec<&str> = members.iter().copied().chain(["action"]).collect();
        relay.sort_unstable();
        assert_eq!(named, relay);
        assert_eq!(request.0["action"], "operation_secret_submit");
        assert_eq!(request.0["secret"], r#"{"password":"horse-staple"}"#);
        assert!(!format!("{request:?}").contains("horse-staple"));
        let mut request = request;
        cadrumo_application::person_operations::sensitive::wipe(&mut request.0);
        assert_eq!(request.0["secret"], "");
    }

    #[test]
    fn a_secret_beyond_one_frame_or_empty_is_refused_before_it_reaches_the_relay() {
        let submit = |secret: String| {
            secret_submission(
                "auth.credential.save",
                "profile:00000000-0000-4000-8000-000000000000",
                json!({"provider": "certificate"}),
                secret,
            )
        };
        assert!(submit("a".repeat(MAXIMUM_SECRET_BYTES)).is_ok());
        for refused in [String::new(), "a".repeat(MAXIMUM_SECRET_BYTES + 1)] {
            assert_eq!(submit(refused).unwrap_err().code, "invalid");
        }
        // The bound counts bytes: each of these characters takes three.
        let wide = "\u{20ac}".repeat(MAXIMUM_SECRET_BYTES / 3 + 1);
        assert_eq!(submit(wide).unwrap_err().code, "invalid");
    }

    #[test]
    fn a_request_the_relay_cannot_take_is_refused_before_it_is_written() {
        let request = |payload: Value| {
            submission(
                "family.example",
                "profile:00000000-0000-4000-8000-000000000000",
                payload,
            )
        };
        let near = "a".repeat(PAYLOAD_LIMIT - r#"{"csv_text":""}"#.len());
        assert!(admit_size(&request(json!({ "csv_text": near })).0).is_ok());
        let over = format!("{near}a");
        assert_eq!(
            admit_size(&request(json!({ "csv_text": over })).0)
                .unwrap_err()
                .code,
            "too_large"
        );
        // The bound counts bytes: each of these characters takes three.
        let wide = "\u{20ac}".repeat(near.len() / 3 + 1);
        assert_eq!(
            admit_size(&request(json!({ "csv_text": wide })).0)
                .unwrap_err()
                .code,
            "too_large"
        );
    }
}
