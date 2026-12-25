//! The AEAT messages the profile holds, as the window lists them, the capture
//! that brings the PDF of a read one, and the one act that opens an unread
//! one at AEAT for the person. The window names a message by the AEAT
//! reference the list served it under; the host reads the request again
//! against the latest stored list before it submits anything.
//!
//! Opening an unread message notifies the person, so the host submits it only
//! for a message the backend serves as one that can be opened here, with the
//! version of the notice the person accepted, and never while another opening
//! runs. It never retries: an outcome nobody observed is unknown.
use super::admitted::admitted;
use super::outcome::{Outcome, Reason};
use super::{
    RelayDriver, RowSettled, SyncHost, bare, closed_read_code, invalid, row_settled, session,
};
use crate::agent::person::HeldPerson;
use crate::shell::relay::{self, Result, protocol};
use crate::shell::user_profile::ProfileHost;
use serde::Serialize;
use serde_json::{Value, json};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use tauri::State;

/// The stored message list; local, it reaches no network.
const MESSAGES: &str = "live.notifications.messages";
/// The person's own act of opening one unread message at AEAT.
const OPEN: &str = "live.notifications.open-message";
/// The notices a message can be opened under, as the list serves them.
const NOTICES: [&str; 2] = ["access", "listed"];
/// The longest notice version the host passes on.
const VERSION_LIMIT: usize = 16;

/// Whether `message` has the shape of an AEAT reference the list serves.
fn reference(message: &str) -> bool {
    (1..=64).contains(&message.len()) && message.bytes().all(|b| b.is_ascii_alphanumeric())
}

/// Whether an opening runs, in this host. The next one waits for the person
/// to ask again: nothing is queued.
#[derive(Debug, Default)]
pub(crate) struct Opening(AtomicBool);
impl Opening {
    /// Claims the one opening, or none while another runs.
    pub(super) fn claim(&self) -> Option<OpeningClaim<'_>> {
        (!self.0.swap(true, Ordering::AcqRel)).then(|| OpeningClaim(&self.0))
    }
}
/// Releases the claim however the opening ends.
#[derive(Debug)]
pub(super) struct OpeningClaim<'a>(&'a AtomicBool);
impl Drop for OpeningClaim<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

/// The stored message list for the session `person` holds, as the backend
/// serves it. Callers that ask while one read runs share the next one.
async fn read_messages(host: &ProfileHost, person: &HeldPerson, profile: &str) -> Result<Value> {
    admitted(MESSAGES).ok_or_else(invalid)?;
    let identity = relay::identity(person).await?;
    host.aeat_sync()
        .messages
        .read(identity, || async {
            host.read_run(person, MESSAGES, json!({ "profile_id": profile }))
                .await
                .map_err(|failure| closed_read_code(&failure))
        })
        .await
        .map_err(bare)
}

/// The served message `message` names; none where the list does not hold it.
fn listed<'a>(served: &'a Value, message: &str) -> Option<&'a Value> {
    served["messages"]
        .as_array()?
        .iter()
        .find(|row| row["certificado_id"] == message)
}

/// The served list as the window reads it: every message with its reference,
/// without the names and tax numbers of who it is addressed to.
fn window_messages(mut served: Value) -> Result<Value> {
    let document = served.as_object_mut().ok_or_else(protocol)?;
    document.remove("bucket_id");
    let rows = document
        .get_mut("messages")
        .and_then(Value::as_array_mut)
        .ok_or_else(protocol)?;
    for row in rows {
        let row = row.as_object_mut().ok_or_else(protocol)?;
        if !row
            .get("certificado_id")
            .and_then(Value::as_str)
            .is_some_and(reference)
        {
            return Err(protocol());
        }
        row.remove("recipient_nif");
        row.remove("recipient_name");
    }
    Ok(served)
}

/// The messages of the latest register reading with where each stands and
/// whether its PDF is held. It reaches no network.
#[tauri::command]
pub async fn aeat_sync_messages(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
) -> Result<Value> {
    let (person, _, _) = session(&host, &profile).await?;
    window_messages(read_messages(&host, &person, &profile).await?)
}

/// Whether the list serves the PDF of `message` as still to be brought from
/// AEAT, which it does only for a message AEAT shows as read.
fn to_bring(served: &Value, message: &str) -> bool {
    listed(served, message).is_some_and(|row| row["pdf_state"] == "not_downloaded")
}

/// Brings from AEAT the PDF of a message it shows as read and the list serves
/// as not downloaded. Refused while an update goes on; an outcome that was
/// not observed is unknown, and the list says whether it was brought.
#[tauri::command]
pub async fn aeat_sync_message_capture(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    message: String,
) -> Result<RowSettled> {
    if !reference(&message) {
        return Err(invalid());
    }
    let (person, identity, run) = session(&host, &profile).await?;
    if run.is_some_and(|run| super::run::lock(&run).active()) {
        return Err(bare("busy"));
    }
    if !to_bring(&read_messages(&host, &person, &profile).await?, &message) {
        return Err(invalid());
    }
    let driver = RelayDriver {
        host: host.inner().clone(),
        person,
        profile,
        identity,
    };
    let settled = driver.document(message).await;
    host.aeat_sync().changed();
    Ok(row_settled(settled.outcome))
}

/// What opening one message at AEAT came to.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(test, derive(schemars::JsonSchema))]
pub enum MessageOpenedOutcome {
    /// AEAT served the message and its PDF is stored.
    Opened,
    /// The AEAT page was not the expected one: nothing was pressed.
    PageNotRecognised,
    /// The attempt ended before anything was pressed.
    NotOpened,
    /// The message may have been opened, and no PDF is stored.
    Unknown,
}

/// How opening one message settled, as the window words it.
#[derive(Debug, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema))]
pub struct MessageOpened {
    outcome: MessageOpenedOutcome,
    /// Why nothing was opened, where the attempt ended before pressing.
    reason: Option<Reason>,
    /// The stored PDF, once opened.
    document: Option<String>,
}
impl MessageOpened {
    fn of(outcome: MessageOpenedOutcome) -> Self {
        Self {
            outcome,
            reason: None,
            document: None,
        }
    }
}

/// Reads how the act settled for `message`. Only an answer that names the
/// message and, once opened, its stored PDF is taken at its word; a refusal
/// or failure that declares no effect opened nothing; the rest is unknown.
fn opened(message: &str, settled: Outcome, answer: Option<&Value>) -> MessageOpened {
    let unknown = MessageOpened::of(MessageOpenedOutcome::Unknown);
    let Some(answer) = answer else {
        return match settled {
            Outcome::Failed(reason) => MessageOpened {
                reason: Some(reason),
                ..MessageOpened::of(MessageOpenedOutcome::NotOpened)
            },
            _ => unknown,
        };
    };
    if answer["certificado_id"] != message {
        return unknown;
    }
    match (
        answer["outcome"].as_str(),
        answer["document_attachment_id"].as_str(),
    ) {
        (Some("opened"), Some(document)) => MessageOpened {
            document: Some(document.to_owned()),
            ..MessageOpened::of(MessageOpenedOutcome::Opened)
        },
        (Some("page_not_recognised"), None) => {
            MessageOpened::of(MessageOpenedOutcome::PageNotRecognised)
        }
        _ => unknown,
    }
}

/// The request for the message the person accepted the notice for, or the
/// refusal: the list must still serve it to be opened here under the notice
/// the person read, in the version they read.
fn open_request(
    served: &Value,
    profile: &str,
    message: &str,
    notice: &str,
    notice_version: &str,
    language: &str,
) -> Result<Value> {
    let row = listed(served, message).ok_or_else(invalid)?;
    if !NOTICES.contains(&notice)
        || row["open_notice"] != notice
        || served["access_notice_version"] != notice_version
    {
        return Err(invalid());
    }
    Ok(json!({
        "profile_id": profile,
        "certificado_id": message,
        "notice": notice,
        "notice_version": notice_version,
        "language": language,
        "accepted": true,
    }))
}

/// Opens at AEAT the one unread message the person accepted the notice for.
/// Refused before anything is sent where the notice was not accepted, the
/// latest list does not serve the message to be opened under that notice,
/// another opening runs or an update goes on. It is submitted once.
#[tauri::command]
pub async fn aeat_sync_message_open(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    message: String,
    notice: String,
    notice_version: String,
    language: String,
    accepted: bool,
) -> Result<MessageOpened> {
    if !accepted
        || !reference(&message)
        || !NOTICES.contains(&notice.as_str())
        || notice_version.len() > VERSION_LIMIT
        || !crate::shell::language::supported(&language)
        || admitted(OPEN).is_none()
    {
        return Err(invalid());
    }
    let (person, identity, run) = session(&host, &profile).await?;
    if run.is_some_and(|run| super::run::lock(&run).active()) {
        return Err(bare("busy"));
    }
    let sync: &SyncHost = host.aeat_sync();
    let _claim = sync.opening.claim().ok_or_else(|| bare("busy"))?;
    let served = read_messages(&host, &person, &profile).await?;
    let request = open_request(
        &served,
        &profile,
        &message,
        &notice,
        &notice_version,
        &language,
    )?;
    let driver = RelayDriver {
        host: host.inner().clone(),
        person,
        profile,
        identity,
    };
    let (settled, answer) = driver.capture(OPEN, request).await;
    sync.changed();
    Ok(opened(&message, settled.outcome, answer.as_ref()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn served(notice: Option<&str>) -> Value {
        json!({"bucket_id": "b", "captured_at": null, "listed_at_aeat": null,
            "access_notice_version": "1",
            "messages": [{"certificado_id": "C1", "open_notice": notice,
                "subject": "s", "recipient_nif": "00000000T", "recipient_name": "N"}]})
    }

    #[test]
    fn a_reference_is_the_bounded_alphanumeric_text_the_list_serves() {
        assert!(reference("A1B2C3"));
        assert!(reference(&"9".repeat(64)));
        for refused in ["", "A-1", "A 1", "../x", "Ñ1"] {
            assert!(!reference(refused), "{refused:?}");
        }
        assert!(!reference(&"9".repeat(65)));
    }

    #[test]
    fn a_pdf_is_brought_only_where_the_list_serves_it_as_not_downloaded() {
        let served = json!({"messages": [
            {"certificado_id": "C1", "pdf_state": "not_downloaded"},
            {"certificado_id": "C2", "pdf_state": "held"},
            {"certificado_id": "C3", "pdf_state": "not_read_at_aeat"},
            {"certificado_id": "C4"},
        ]});
        assert!(to_bring(&served, "C1"));
        for refused in ["C2", "C3", "C4", "C5"] {
            assert!(!to_bring(&served, refused), "{refused}");
        }
        assert!(!to_bring(&Value::Null, "C1"));
    }

    #[test]
    fn a_message_is_opened_only_where_the_list_serves_it_as_one_to_open() {
        for notice in NOTICES {
            let list = served(Some(notice));
            let request = open_request(&list, "p", "C1", notice, "1", "ca").unwrap();
            assert_eq!(
                request,
                json!({"profile_id": "p", "certificado_id": "C1", "notice": notice,
                    "notice_version": "1", "language": "ca", "accepted": true})
            );
        }
        let access = || served(Some("access"));
        for (list, message, notice, version) in [
            (served(None), "C1", "access", "1"),
            (access(), "C2", "access", "1"),
            (access(), "C1", "access", "2"),
            (json!({"messages": []}), "C1", "access", "1"),
            // The notice changed since the person read it, either way.
            (access(), "C1", "listed", "1"),
            (served(Some("listed")), "C1", "access", "1"),
            // A notice this host does not know, though the list serves it.
            (served(Some("other")), "C1", "other", "1"),
        ] {
            let refused = open_request(&list, "p", message, notice, version, "es").unwrap_err();
            assert_eq!(refused.code, "invalid", "{message} {notice} {version}");
        }
    }

    #[test]
    fn a_second_opening_is_refused_while_one_runs() {
        let opening = Opening::default();
        let first = opening.claim();
        assert!(first.is_some());
        assert!(opening.claim().is_none());
        assert!(opening.claim().is_none(), "a refusal releases nothing");
        drop(first);
        assert!(opening.claim().is_some());
    }

    #[test]
    fn only_an_observed_answer_is_taken_at_its_word() {
        use MessageOpenedOutcome as Word;
        let answer = |outcome: &str, document: Value| {
            json!({"certificado_id": "C1", "outcome": outcome,
                "document_attachment_id": document})
        };
        let read = |settled, answer: Option<Value>| opened("C1", settled, answer.as_ref());
        let held = read(Outcome::Brought, Some(answer("opened", json!("d"))));
        assert_eq!(
            (held.outcome, held.document.as_deref()),
            (Word::Opened, Some("d"))
        );
        for (settled, given, word) in [
            (
                Outcome::NothingFound,
                Some(answer("page_not_recognised", Value::Null)),
                Word::PageNotRecognised,
            ),
            (
                Outcome::Unknown,
                Some(answer("unknown", Value::Null)),
                Word::Unknown,
            ),
            (
                Outcome::Unknown,
                Some(answer("opened", Value::Null)),
                Word::Unknown,
            ),
            (
                Outcome::Unknown,
                Some(answer("else", Value::Null)),
                Word::Unknown,
            ),
            (Outcome::Unknown, None, Word::Unknown),
            (Outcome::Brought, None, Word::Unknown),
        ] {
            assert_eq!(read(settled, given.clone()).outcome, word, "{given:?}");
        }
        let other = opened("C2", Outcome::Brought, Some(&answer("opened", json!("d"))));
        assert_eq!(other, MessageOpened::of(Word::Unknown));
        let refused = read(Outcome::Failed(Reason::NoAccess), None);
        assert_eq!(
            (refused.outcome, refused.reason),
            (Word::NotOpened, Some(Reason::NoAccess))
        );
    }

    #[test]
    fn the_window_is_served_the_messages_without_who_they_are_addressed_to() {
        let shown = window_messages(served(Some("listed"))).unwrap();
        assert!(shown.get("bucket_id").is_none());
        assert_eq!(
            shown["messages"][0],
            json!({"certificado_id": "C1", "open_notice": "listed", "subject": "s"})
        );
        assert_eq!(shown["captured_at"], Value::Null);
        assert!(window_messages(json!({"messages": null})).is_err());
        assert!(window_messages(json!({"messages": [{"certificado_id": "C-1"}]})).is_err());
    }
}
