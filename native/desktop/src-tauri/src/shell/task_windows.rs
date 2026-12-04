//! Task windows: the native windows the shell's dialogs open.
//!
//! A dialog in the main document opens `about:blank#<name>` with
//! `window.open`, and the main document renders the dialog into the new
//! document. The new window runs no script of its own and is never handed the
//! shell token, so it adds no IPC authority: every call is still made by the
//! main document. The host only creates the window, owned by the window it was
//! opened over so it stays above it, keeps that owner disabled while it is
//! open, and refuses every other new window or navigation.
use std::sync::{Arc, Mutex};
use tauri::{
    AppHandle, Manager, Runtime, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent,
    webview::{NewWindowFeatures, NewWindowResponse},
};

/// Every task window's label starts with this; the rest is its name.
pub const PREFIX: &str = "task-";
const NAME_LIMIT: usize = 48;
const MAIN: &str = "main";

/// Whether `label` names a task window rather than the shell's own windows.
pub fn is_task_window(label: &str) -> bool {
    label.starts_with(PREFIX)
}

fn blank(url: &Url) -> bool {
    url.scheme() == "about"
        && url.path() == "blank"
        && url.query().is_none()
        && url.username().is_empty()
}

/// The name a request for a task window carries: `about:blank#<name>`, the
/// name of lowercase letters, digits and hyphens. Any other request is none.
pub fn requested_name(url: &Url) -> Option<&str> {
    let name = url.fragment().filter(|_| blank(url))?;
    let well_formed = !name.is_empty()
        && name.len() <= NAME_LIMIT
        && name
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-');
    well_formed.then_some(name)
}

/// Whether a task window may load `url`: only its own blank document.
pub fn navigation_allowed(url: &Url) -> bool {
    blank(url)
}

/// The task windows open now, oldest first. The newest is the owner of the
/// next one, so a window opened from a task window stays above it.
#[derive(Default)]
pub struct TaskWindows(Mutex<Vec<String>>);

impl TaskWindows {
    fn open(&self) -> std::sync::MutexGuard<'_, Vec<String>> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// The label of the window the next task window belongs to.
    pub fn owner(&self) -> String {
        self.open()
            .last()
            .cloned()
            .unwrap_or_else(|| MAIN.to_owned())
    }

    fn enter(&self, label: &str) {
        self.open().push(label.to_owned());
    }

    fn leave(&self, label: &str) {
        self.open().retain(|open| open != label);
    }
}

/// Answers the main document's `window.open`: a task window owned by the
/// topmost open window, or a refusal.
pub fn open<R: Runtime>(
    app: &AppHandle<R>,
    url: Url,
    features: NewWindowFeatures,
) -> NewWindowResponse<R> {
    let Some(windows) = app.try_state::<Arc<TaskWindows>>() else {
        return NewWindowResponse::Deny;
    };
    let windows = windows.inner().clone();
    let Some(label) = requested_name(&url).map(|name| format!("{PREFIX}{name}")) else {
        return NewWindowResponse::Deny;
    };
    // One window of a name at a time: the dialog stays in its window instead.
    if app.get_webview_window(&label).is_some() {
        return NewWindowResponse::Deny;
    }
    let Some(owner) = app.get_webview_window(&windows.owner()) else {
        return NewWindowResponse::Deny;
    };
    match build(app, &label, features, &owner) {
        Ok(window) => {
            windows.enter(&label);
            // A modal task: the owner takes no input until the window goes.
            let _ = owner.set_enabled(false);
            let leaving = label.clone();
            window.on_window_event(move |event| {
                if matches!(event, WindowEvent::Destroyed) {
                    windows.leave(&leaving);
                    let _ = owner.set_enabled(true);
                    let _ = owner.set_focus();
                }
            });
            NewWindowResponse::Create { window }
        }
        Err(_) => NewWindowResponse::Deny,
    }
}

fn build<R: Runtime>(
    app: &AppHandle<R>,
    label: &str,
    features: NewWindowFeatures,
    owner: &WebviewWindow<R>,
) -> tauri::Result<WebviewWindow<R>> {
    // Tauri skips initial navigation for this exact URL. WebView2 requires
    // an unnavigated target and applies the requested fragment itself.
    let blank = "about:blank".parse().expect("valid blank URL");
    WebviewWindowBuilder::new(app, label, WebviewUrl::External(blank))
        .window_features(features)
        .title(owner.title().unwrap_or_default())
        .devtools(false)
        .decorations(true)
        .closable(true)
        .resizable(true)
        .minimizable(false)
        .focused(true)
        .min_inner_size(320.0, 200.0)
        .on_navigation(navigation_allowed)
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .on_document_title_changed(|window, title| {
            let _ = window.set_title(&title);
        })
        .parent(owner)?
        .build()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parsed(raw: &str) -> Url {
        raw.parse().unwrap()
    }

    #[test]
    fn only_a_named_blank_document_is_a_task_window() {
        assert_eq!(
            requested_name(&parsed("about:blank#ledger-review")),
            Some("ledger-review")
        );
        assert_eq!(requested_name(&parsed("about:blank#a1")), Some("a1"));
        for raw in [
            "about:blank",
            "about:blank#",
            "about:blank#Ledger",
            "about:blank#ledger_review",
            "about:blank#ledger%20review",
            "about:blank?x=1#ledger",
            "about:srcdoc#ledger",
            "http://tauri.localhost/#ledger",
            "https://example.com/#ledger",
            "data:text/html,x#ledger",
        ] {
            assert_eq!(requested_name(&parsed(raw)), None, "{raw}");
        }
        let long = format!("about:blank#{}", "a".repeat(NAME_LIMIT + 1));
        assert_eq!(requested_name(&parsed(&long)), None);
        let limit = format!("about:blank#{}", "a".repeat(NAME_LIMIT));
        assert!(requested_name(&parsed(&limit)).is_some());
    }

    #[test]
    fn a_task_window_stays_on_its_blank_document() {
        assert!(navigation_allowed(&parsed("about:blank")));
        assert!(navigation_allowed(&parsed("about:blank#ledger")));
        for raw in [
            "http://tauri.localhost/index.html",
            "tauri://localhost/",
            "https://sede.agenciatributaria.gob.es/",
            "about:blank?next=1",
            "javascript:alert(1)",
        ] {
            assert!(!navigation_allowed(&parsed(raw)), "{raw}");
        }
    }

    #[test]
    fn the_newest_open_window_owns_the_next() {
        let windows = TaskWindows::default();
        assert_eq!(windows.owner(), "main");
        windows.enter("task-ledger-review");
        assert_eq!(windows.owner(), "task-ledger-review");
        windows.enter("task-ledger-split");
        assert_eq!(windows.owner(), "task-ledger-split");
        windows.leave("task-ledger-split");
        assert_eq!(windows.owner(), "task-ledger-review");
        windows.leave("task-ledger-review");
        assert_eq!(windows.owner(), "main");
    }

    #[test]
    fn task_labels_never_name_the_shell_windows() {
        assert!(is_task_window("task-about"));
        assert!(!is_task_window("main"));
        assert!(!is_task_window("startup"));
    }
}
