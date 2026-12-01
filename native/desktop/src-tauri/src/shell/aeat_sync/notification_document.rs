//! The document of one notification AEAT shows as read, as the window opens
//! it from the notification list: the product's own projection of the stored
//! document, or that the profile does not hold it yet, with the capture that
//! brings it. The window names a document by the AEAT reference the list
//! served it under; the host reads the request again against the latest
//! stored list and the status read before it submits anything.
use super::admitted::admitted;
use super::{
    RelayDriver, RowSettled, bare, documents_to_bring, invalid, read_status, row_settled, session,
};
use crate::agent::person::HeldPerson;
use crate::shell::relay::{Result, protocol};
use crate::shell::user_profile::ProfileHost;
use serde::Serialize;
use serde_json::{Value, json};
use std::sync::Arc;
use tauri::State;

/// The stored document read; local, it reaches no network.
const VIEW: &str = "live.notifications.document.view";

/// Where one read notification's document stands.
#[derive(Debug, PartialEq, Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum DocumentView {
    /// The profile holds it: the product's projection of the stored
    /// document, passed on unchanged.
    Held { view: Value },
    /// AEAT shows the notification read and the profile does not hold its
    /// document yet.
    NotCaptured,
}

/// Whether `document` has the shape of an AEAT reference the list serves.
pub(super) fn reference(document: &str) -> bool {
    (1..=64).contains(&document.len()) && document.bytes().all(|b| b.is_ascii_alphanumeric())
}

/// The reference of a row of the latest stored list, where AEAT shows it read:
/// only then may its document be fetched or opened.
pub(super) fn read_reference(row: &Value) -> Option<String> {
    if row["leida"] != true {
        return None;
    }
    row["certificado_id"]
        .as_str()
        .filter(|id| reference(id))
        .map(str::to_owned)
}

/// Whether the latest stored list shows `document` as a read notification.
fn listed_as_read(shown: Option<&Value>, document: &str) -> bool {
    shown
        .and_then(|shown| shown["rows"].as_array())
        .is_some_and(|rows| {
            rows.iter()
                .any(|row| read_reference(row).as_deref() == Some(document))
        })
}

/// Refuses a document the latest stored list does not show as read.
async fn readable(host: &ProfileHost, profile: &str, document: &str) -> Result<()> {
    if !reference(document) {
        return Err(invalid());
    }
    let (_, shown) = host
        .notifications_read(Some(profile))
        .await
        .map_err(|failure| {
            bare(if failure.code == "not_signed_in" {
                "not_signed_in"
            } else {
                "unavailable"
            })
        })?;
    if !listed_as_read(shown.as_ref(), document) {
        return Err(invalid());
    }
    Ok(())
}

/// Whether the status read serves `document` as still to bring; none where
/// the store could not say which documents it holds.
async fn to_bring(
    host: &ProfileHost,
    person: &HeldPerson,
    profile: &str,
    document: &str,
) -> Result<bool> {
    let status = read_status(host, person, profile).await?;
    let served = documents_to_bring(&status).ok_or_else(|| bare("unavailable"))?;
    Ok(served.iter().any(|id| id == document))
}

/// The stored document's projection, checked to be the one asked for.
fn held(view: Value, document: &str) -> Result<DocumentView> {
    if view["certificado_id"] != document {
        return Err(protocol());
    }
    Ok(DocumentView::Held { view })
}

/// Opens the document of a notification AEAT shows as read: the product's
/// reading of it, the reason it could not be read, or that the profile does
/// not hold it yet. It reaches no network.
#[tauri::command]
pub async fn aeat_sync_notification_document(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    document: String,
) -> Result<DocumentView> {
    admitted(VIEW).ok_or_else(invalid)?;
    let (person, _, _) = session(&host, &profile).await?;
    readable(&host, &profile, &document).await?;
    if to_bring(&host, &person, &profile, &document).await? {
        return Ok(DocumentView::NotCaptured);
    }
    let view = host
        .run(
            &person,
            VIEW,
            json!({ "profile_id": profile, "certificado_id": document }),
            false,
        )
        .await
        .map_err(|failure| {
            bare(if failure.code == "not_signed_in" {
                "not_signed_in"
            } else {
                "unavailable"
            })
        })?;
    held(view, &document)
}

/// Brings from AEAT the document of a notification it shows as read and the
/// status read serves as still to bring. Refused while an update goes on; an
/// outcome that was not observed is unknown, and opening the document again
/// says whether it was brought.
#[tauri::command]
pub async fn aeat_sync_notification_document_capture(
    host: State<'_, Arc<ProfileHost>>,
    profile: String,
    document: String,
) -> Result<RowSettled> {
    let (person, identity, run) = session(&host, &profile).await?;
    if run.is_some_and(|run| super::run::lock(&run).active()) {
        return Err(bare("busy"));
    }
    readable(&host, &profile, &document).await?;
    if !to_bring(&host, &person, &profile, &document).await? {
        return Err(invalid());
    }
    let driver = RelayDriver {
        host: host.inner().clone(),
        person,
        profile,
        identity,
    };
    let settled = driver.document(document).await;
    host.aeat_sync().changed();
    Ok(row_settled(settled.outcome))
}

#[cfg(test)]
mod tests {
    use super::*;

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
    fn only_a_row_aeat_shows_read_names_its_document() {
        let row = |id: &str, leida: Value| json!({"certificado_id": id, "leida": leida});
        assert_eq!(
            read_reference(&row("C1", json!(true))).as_deref(),
            Some("C1")
        );
        assert_eq!(read_reference(&row("C1", json!(false))), None);
        assert_eq!(read_reference(&row("C1", Value::Null)), None);
        assert_eq!(read_reference(&row("C-1", json!(true))), None);
        let shown = json!({"rows": [row("C1", json!(true)), row("C2", json!(false))]});
        assert!(listed_as_read(Some(&shown), "C1"));
        assert!(!listed_as_read(Some(&shown), "C2"));
        assert!(!listed_as_read(Some(&shown), "C3"));
        assert!(!listed_as_read(None, "C1"));
    }

    #[test]
    fn a_stored_document_is_passed_on_only_when_it_is_the_one_asked_for() {
        let view = json!({"certificado_id": "C1", "sancion_parsed": false,
            "parse_refusal": "unread", "sancion": null});
        assert_eq!(
            serde_json::to_value(held(view.clone(), "C1").unwrap()).unwrap(),
            json!({"state": "held", "view": view})
        );
        assert!(held(view, "C2").is_err());
        assert_eq!(
            serde_json::to_value(DocumentView::NotCaptured).unwrap(),
            json!({"state": "not_captured"})
        );
    }
}
