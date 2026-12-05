//! Task windows: the native windows the shell's dialogs open.
//!
//! A dialog in the main document opens `about:blank#<name>` with
//! `window.open`, and the main document renders the dialog into the new
//! document. The new window runs no script of its own and is never handed the
//! shell token, so it adds no IPC authority: every call is still made by the
//! main document. The host only creates the window, owned by the window it was
//! opened over so it stays above it, keeps that owner disabled while it is
//! open, and refuses every other new window or navigation.
use cadrumo_application::{
    diagnostics::Diagnostics,
    error::application::{ApplicationError, ErrorCode, Operation, Result},
};
use std::sync::{Arc, Mutex};
use tauri::{
    AppHandle, Manager, Runtime, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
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

/// Each task is owned by the preceding task, or by the main window.
/// Keep destroyed ancestors until their descendants are gone so teardown
/// cannot resume an owner under a modal that still exists.
#[derive(Default)]
struct Chain {
    tasks: Vec<Task>,
    opening: bool,
    main_closed: bool,
}

struct Task {
    label: String,
    status: Status,
    restore_focus: bool,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Status {
    Open,
    Closing,
    Destroyed,
}

#[derive(Debug, PartialEq, Eq)]
enum Teardown {
    Destroy(Vec<String>),
    Resume { label: String, focus: bool },
}

impl Chain {
    fn owner(&self) -> Option<&str> {
        if self.main_closed || self.tasks.iter().any(|task| task.status != Status::Open) {
            return None;
        }
        Some(self.tasks.last().map_or(MAIN, |task| task.label.as_str()))
    }

    fn reserve(&mut self, label: &str) -> Option<String> {
        if self.opening || self.tasks.iter().any(|task| task.label == label) {
            return None;
        }
        let owner = self.owner()?.to_owned();
        self.opening = true;
        Some(owner)
    }

    fn enter(&mut self, label: String) {
        self.tasks.push(Task {
            label,
            status: Status::Open,
            restore_focus: false,
        });
    }

    fn closing(&mut self, label: &str, focused: bool) {
        if let Some(task) = self.tasks.last_mut()
            && task.label == label
            && task.status == Status::Open
        {
            task.restore_focus = focused;
        }
    }

    fn destroyed(&mut self, label: &str) -> bool {
        if label == MAIN {
            self.main_closed = true;
        } else if let Some(task) = self.tasks.iter_mut().find(|task| task.label == label) {
            task.status = Status::Destroyed;
        } else {
            return false;
        }
        !self.opening && !self.tasks.is_empty()
    }

    fn first_abandoned(&self) -> Option<usize> {
        if self.main_closed {
            Some(0)
        } else {
            self.tasks
                .iter()
                .position(|task| task.status == Status::Destroyed)
        }
    }

    fn teardown(&mut self) -> Option<Teardown> {
        if self.opening {
            return None;
        }
        let first = self.first_abandoned()?;
        let abandoned = &mut self.tasks[first..];
        let mut destroy = Vec::new();
        for task in abandoned.iter_mut().rev() {
            if task.status == Status::Open {
                task.status = Status::Closing;
                destroy.push(task.label.clone());
            }
        }
        if !destroy.is_empty() {
            return Some(Teardown::Destroy(destroy));
        }
        if abandoned.iter().any(|task| task.status == Status::Closing) {
            return None;
        }
        let focus = abandoned.iter().any(|task| task.restore_focus);
        self.tasks.truncate(first);
        self.owner().map(|owner| Teardown::Resume {
            label: owner.to_owned(),
            focus,
        })
    }
}

pub(super) struct TaskWindows {
    chain: Mutex<Chain>,
    diagnostics: Arc<Diagnostics>,
}

impl TaskWindows {
    pub(super) fn new(diagnostics: Arc<Diagnostics>) -> Self {
        Self {
            chain: Mutex::new(Chain::default()),
            diagnostics,
        }
    }

    fn chain(&self) -> std::sync::MutexGuard<'_, Chain> {
        self.chain.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn schedule_teardown<R: Runtime>(self: &Arc<Self>, app: &AppHandle<R>) {
        let windows = self.clone();
        let host = app.clone();
        super::defer_window_work(app, self.diagnostics.clone(), move || {
            let teardown = windows.chain().teardown();
            match teardown {
                Some(Teardown::Destroy(labels)) => {
                    let mut settled = false;
                    for label in labels {
                        if host
                            .get_webview_window(&label)
                            .is_none_or(|window| !windows.destroy(&window) && windows.hide(&window))
                        {
                            settled |= windows.chain().destroyed(&label);
                        }
                    }
                    if settled {
                        windows.schedule_teardown(&host);
                    }
                }
                Some(Teardown::Resume { label, focus }) => {
                    if let Some(owner) = host.get_webview_window(&label)
                        && let Err(error) = windows.resume(&owner, focus)
                    {
                        windows.diagnostics.failure(error);
                    }
                }
                None => {}
            }
        });
    }

    fn destroy<R: Runtime>(&self, window: &WebviewWindow<R>) -> bool {
        if let Err(error) = window.destroy() {
            self.diagnostics
                .failure(failed("task_window_destroy").caused_by(error));
            return false;
        }
        true
    }

    /// A failed creation or destroy may leave a window registered. Once it
    /// is hidden or gone it can no longer take input from the resumed owner.
    fn hide<R: Runtime>(&self, window: &WebviewWindow<R>) -> bool {
        if window.is_visible().unwrap_or(false)
            && let Err(error) = window.hide()
        {
            self.diagnostics
                .failure(failed("task_window_hide").caused_by(error));
        }
        !window.is_visible().unwrap_or(false)
    }

    fn resume<R: Runtime>(&self, owner: &WebviewWindow<R>, focus: bool) -> Result<()> {
        set_enabled(owner, true)?;
        let current = self.chain().owner() == Some(owner.label());
        if focus
            && current
            && owner.is_visible().unwrap_or(false)
            && !owner.is_minimized().unwrap_or(true)
        {
            owner
                .set_focus()
                .map_err(|error| failed("task_window_focus_owner").caused_by(error))?;
        }
        Ok(())
    }
}

fn failed(reason: &'static str) -> ApplicationError {
    ApplicationError::new(ErrorCode::WebviewFailed, Operation::Webview).with_reason(reason)
}

fn set_enabled<R: Runtime>(window: &WebviewWindow<R>, enabled: bool) -> Result<()> {
    let failed = || failed("task_window_set_owner_enabled");
    window
        .set_enabled(enabled)
        .map_err(|error| failed().caused_by(error))?;
    let actual = window
        .is_enabled()
        .map_err(|error| failed().caused_by(error))?;
    if actual == enabled {
        Ok(())
    } else {
        Err(failed())
    }
}

pub(super) fn destroyed<R: Runtime>(app: &AppHandle<R>, label: &str) {
    if let Some(windows) = app.try_state::<Arc<TaskWindows>>()
        && windows.chain().destroyed(label)
    {
        windows.inner().schedule_teardown(app);
    }
}

pub(super) fn closing<R: Runtime>(app: &AppHandle<R>, label: &str) {
    if let Some(windows) = app.try_state::<Arc<TaskWindows>>()
        && let Some(window) = app.get_webview_window(label)
    {
        // Check before destruction transfers foreground away from the task.
        let focused = window.is_focused().unwrap_or(false);
        windows.chain().closing(label, focused);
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
    let Some(owner_label) = windows.chain().reserve(&label) else {
        return NewWindowResponse::Deny;
    };
    let created = create(app, &windows, label, features, &owner_label);
    let abandoned = {
        let mut chain = windows.chain();
        chain.opening = false;
        chain.first_abandoned().is_some()
    };
    if abandoned {
        windows.schedule_teardown(app);
    }
    match created {
        Ok(Some(window)) => NewWindowResponse::Create { window },
        Ok(None) => NewWindowResponse::Deny,
        Err(error) => {
            windows.diagnostics.failure(error);
            NewWindowResponse::Deny
        }
    }
}

fn create<R: Runtime>(
    app: &AppHandle<R>,
    windows: &TaskWindows,
    label: String,
    features: NewWindowFeatures,
    owner_label: &str,
) -> Result<Option<WebviewWindow<R>>> {
    let Some(owner) = app.get_webview_window(owner_label) else {
        return Ok(None);
    };
    if !owner.is_enabled().unwrap_or(false) {
        return Ok(None);
    }
    let window = build(app, &label, features, &owner)
        .map_err(|error| failed("task_window_build").caused_by(error))?;
    // Building the WebView can pump native events. Recheck that its owner
    // survived creation and is still available for us to disable.
    if windows.chain().owner() != Some(owner_label) || !owner.is_enabled().unwrap_or(false) {
        windows.destroy(&window);
        return Ok(None);
    }
    windows.chain().enter(label.clone());
    let presented = (|| {
        let show_failed = || failed("task_window_show");
        window
            .show()
            .map_err(|error| show_failed().caused_by(error))?;
        if !window
            .is_visible()
            .map_err(|error| show_failed().caused_by(error))?
        {
            return Err(show_failed());
        }
        // Disabling a foreground owner can transfer activation to another
        // application. Give the visible popup focus before blocking its owner.
        if let Err(error) = window.set_focus() {
            windows
                .diagnostics
                .failure(failed("task_window_focus").caused_by(error));
        }
        set_enabled(&owner, false)
    })();
    if let Err(error) = presented {
        if windows.hide(&window) {
            windows.chain().destroyed(&label);
        }
        windows.destroy(&window);
        return Err(error);
    }
    Ok(Some(window))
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
        .visible(false)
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
        let mut chain = Chain::default();
        assert_eq!(chain.reserve("task-review").as_deref(), Some(MAIN));
        assert_eq!(chain.reserve("task-split"), None, "creation is in flight");
        chain.enter("task-review".to_owned());
        chain.opening = false;
        assert_eq!(chain.reserve("task-review"), None, "duplicate label");
        assert_eq!(chain.reserve("task-split").as_deref(), Some("task-review"));
        chain.enter("task-split".to_owned());
        chain.opening = false;
        chain.closing("task-split", true);
        assert!(chain.destroyed("task-split"));
        assert_eq!(chain.reserve("task-split"), None, "teardown is pending");
        assert_eq!(
            chain.teardown(),
            Some(Teardown::Resume {
                label: "task-review".into(),
                focus: true,
            })
        );
        assert_eq!(chain.reserve("task-split").as_deref(), Some("task-review"));
    }

    #[test]
    fn a_destroyed_owner_keeps_its_ancestor_blocked_until_descendants_are_gone() {
        let mut chain = Chain::default();
        chain.enter("task-review".to_owned());
        chain.enter("task-split".to_owned());
        chain.enter("task-account".to_owned());
        assert!(chain.destroyed("task-review"));
        assert_eq!(
            chain.teardown(),
            Some(Teardown::Destroy(vec![
                "task-account".into(),
                "task-split".into()
            ]))
        );
        assert!(chain.destroyed("task-account"));
        assert_eq!(chain.teardown(), None);
        assert_eq!(chain.owner(), None);
        assert!(chain.destroyed("task-split"));
        assert_eq!(
            chain.teardown(),
            Some(Teardown::Resume {
                label: MAIN.into(),
                focus: false,
            })
        );
        assert_eq!(chain.owner(), Some(MAIN));
    }

    #[test]
    fn destruction_during_creation_is_settled_after_creation_and_never_resumes_main() {
        let mut chain = Chain::default();
        chain.enter("task-review".to_owned());
        assert_eq!(chain.reserve("task-split").as_deref(), Some("task-review"));
        assert!(!chain.destroyed(MAIN));
        assert_eq!(chain.owner(), None);
        assert_eq!(chain.teardown(), None);
        chain.opening = false;
        assert_eq!(
            chain.teardown(),
            Some(Teardown::Destroy(vec!["task-review".into()]))
        );
        assert!(chain.destroyed("task-review"));
        assert_eq!(chain.teardown(), None);
        assert!(chain.tasks.is_empty());
        assert_eq!(chain.owner(), None);
    }

    #[test]
    fn task_labels_never_name_the_shell_windows() {
        assert!(is_task_window("task-about"));
        assert!(!is_task_window("main"));
        assert!(!is_task_window("startup"));
    }
}
