//! Task windows: the native windows the shell's dialogs open.
//!
//! A dialog in the main document opens `about:blank#<name>` with
//! `window.open`, and the main document renders the dialog into the new
//! document. The new window runs no script of its own and is never handed the
//! shell token, so it adds no IPC authority: every call is still made by the
//! main document. The host only creates the window, owned by the window it was
//! opened over so it stays above it, keeps that owner disabled while a
//! blocking window is open, and refuses every other new window or navigation.
//!
//! The request names the window and, after `;`, what it asks for:
//! `owner=<name>` when it is opened over another task window rather than the
//! main window, and `free` for a window that leaves its owner working, as
//! Settings does.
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

fn well_formed(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= NAME_LIMIT
        && name
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-')
}

/// What a request for a task window asks for.
#[derive(Debug, PartialEq, Eq)]
pub struct Request<'a> {
    /// The window's name.
    pub name: &'a str,
    /// The task window it is opened over; none for the main window.
    pub owner: Option<&'a str>,
    /// Whether its owner takes no input while it is open.
    pub blocking: bool,
}

/// The request a task window's URL carries:
/// `about:blank#<name>[;owner=<name>][;free]`, each name of lowercase
/// letters, digits and hyphens. Any other request is none.
pub fn requested(url: &Url) -> Option<Request<'_>> {
    let fragment = url.fragment().filter(|_| blank(url))?;
    let mut parts = fragment.split(';');
    let name = parts.next().filter(|name| well_formed(name))?;
    let mut request = Request {
        name,
        owner: None,
        blocking: true,
    };
    for part in parts {
        match part.split_once('=') {
            None if part == "free" && request.blocking => request.blocking = false,
            Some(("owner", owner)) if request.owner.is_none() && well_formed(owner) => {
                request.owner = Some(owner);
            }
            _ => return None,
        }
    }
    Some(request)
}

/// Whether a task window may load `url`: only its own blank document.
pub fn navigation_allowed(url: &Url) -> bool {
    blank(url)
}

/// Each task is owned by an earlier task, or by the main window; a blocking
/// task holds its owner. Keep destroyed ancestors until their descendants are
/// gone so teardown cannot resume an owner under a modal that still exists.
#[derive(Default)]
struct Chain {
    tasks: Vec<Task>,
    opening: bool,
    main_closed: bool,
}

struct Task {
    label: String,
    owner: String,
    blocking: bool,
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
    /// Owners no blocking task holds any more, each with whether it takes
    /// the focus back.
    Resume(Vec<(String, bool)>),
}

impl Chain {
    fn open(&self, label: &str) -> bool {
        if label == MAIN {
            !self.main_closed
        } else {
            self.tasks
                .iter()
                .any(|task| task.label == label && task.status == Status::Open)
        }
    }

    /// Whether `label` is open and takes input: no blocking task holds it.
    fn can_own(&self, label: &str) -> bool {
        self.open(label)
            && !self
                .tasks
                .iter()
                .any(|task| task.blocking && task.owner == label)
    }

    fn reserve(&mut self, label: &str, owner: &str) -> bool {
        if self.opening
            || self
                .tasks
                .iter()
                .any(|task| task.label == label || task.status != Status::Open)
            || !self.can_own(owner)
        {
            return false;
        }
        self.opening = true;
        true
    }

    fn enter(&mut self, label: String, owner: String, blocking: bool) {
        self.tasks.push(Task {
            label,
            owner,
            blocking,
            status: Status::Open,
            restore_focus: false,
        });
    }

    fn closing(&mut self, label: &str, focused: bool) {
        if let Some(task) = self
            .tasks
            .iter_mut()
            .find(|task| task.label == label && task.status == Status::Open)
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

    /// Whether each task is destroyed or descends from one that is. An owner
    /// always comes before what it owns.
    fn abandoned(&self) -> Vec<bool> {
        let mut abandoned: Vec<bool> = Vec::with_capacity(self.tasks.len());
        for task in &self.tasks {
            let gone = self.main_closed
                || task.status == Status::Destroyed
                || self
                    .tasks
                    .iter()
                    .zip(&abandoned)
                    .any(|(owner, gone)| *gone && owner.label == task.owner);
            abandoned.push(gone);
        }
        abandoned
    }

    fn any_abandoned(&self) -> bool {
        self.abandoned().contains(&true)
    }

    fn teardown(&mut self) -> Option<Teardown> {
        if self.opening {
            return None;
        }
        let abandoned = self.abandoned();
        if !abandoned.contains(&true) {
            return None;
        }
        let mut destroy = Vec::new();
        for (task, _) in self
            .tasks
            .iter_mut()
            .zip(&abandoned)
            .rev()
            .filter(|(_, gone)| **gone)
        {
            if task.status == Status::Open {
                task.status = Status::Closing;
                destroy.push(task.label.clone());
            }
        }
        if !destroy.is_empty() {
            return Some(Teardown::Destroy(destroy));
        }
        if self
            .tasks
            .iter()
            .zip(&abandoned)
            .any(|(task, gone)| *gone && task.status == Status::Closing)
        {
            return None;
        }
        let mut gone = abandoned.into_iter();
        let mut removed = Vec::new();
        self.tasks.retain_mut(|task| {
            let leaves = gone.next().unwrap_or(false);
            if leaves {
                removed.push((task.owner.clone(), task.blocking, task.restore_focus));
            }
            !leaves
        });
        let mut resume: Vec<(String, bool)> = Vec::new();
        for (owner, blocking, _) in &removed {
            if *blocking && self.can_own(owner) && !resume.iter().any(|(label, _)| label == owner) {
                let focus = removed
                    .iter()
                    .any(|(other, _, focus)| *focus && other == owner);
                resume.push((owner.clone(), focus));
            }
        }
        (!resume.is_empty()).then_some(Teardown::Resume(resume))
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
                Some(Teardown::Resume(owners)) => {
                    for (label, focus) in owners {
                        if let Some(owner) = host.get_webview_window(&label)
                            && let Err(error) = windows.resume(&owner, focus)
                        {
                            windows.diagnostics.failure(error);
                        }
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
        let current = self.chain().can_own(owner.label());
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
/// window it names, or by the main window, or a refusal.
pub fn open<R: Runtime>(
    app: &AppHandle<R>,
    url: Url,
    features: NewWindowFeatures,
) -> NewWindowResponse<R> {
    let Some(windows) = app.try_state::<Arc<TaskWindows>>() else {
        return NewWindowResponse::Deny;
    };
    let windows = windows.inner().clone();
    let Some(request) = requested(&url) else {
        return NewWindowResponse::Deny;
    };
    let label = format!("{PREFIX}{}", request.name);
    let owner_label = request
        .owner
        .map_or_else(|| MAIN.to_owned(), |owner| format!("{PREFIX}{owner}"));
    // One window of a name at a time: the dialog stays in its window instead.
    if app.get_webview_window(&label).is_some() {
        return NewWindowResponse::Deny;
    }
    if !windows.chain().reserve(&label, &owner_label) {
        return NewWindowResponse::Deny;
    }
    let created = create(
        app,
        &windows,
        label,
        request.blocking,
        features,
        &owner_label,
    );
    let abandoned = {
        let mut chain = windows.chain();
        chain.opening = false;
        chain.any_abandoned()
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
    blocking: bool,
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
    if !windows.chain().can_own(owner_label) || !owner.is_enabled().unwrap_or(false) {
        windows.destroy(&window);
        return Ok(None);
    }
    windows
        .chain()
        .enter(label.clone(), owner_label.to_owned(), blocking);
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
        if blocking {
            set_enabled(&owner, false)
        } else {
            Ok(())
        }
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
        let named = |raw: &str| requested(&parsed(raw)).map(|request| request.name.to_owned());
        assert_eq!(
            named("about:blank#ledger-review").as_deref(),
            Some("ledger-review")
        );
        assert_eq!(named("about:blank#a1").as_deref(), Some("a1"));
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
            "about:blank#ledger;",
            "about:blank#ledger;open",
            "about:blank#ledger;owner=",
            "about:blank#ledger;owner=Main",
            "about:blank#ledger;free;free",
            "about:blank#ledger;owner=a;owner=b",
        ] {
            assert_eq!(named(raw), None, "{raw}");
        }
        let long = format!("about:blank#{}", "a".repeat(NAME_LIMIT + 1));
        assert_eq!(named(&long), None);
        let limit = format!("about:blank#{}", "a".repeat(NAME_LIMIT));
        assert!(named(&limit).is_some());
    }

    #[test]
    fn a_request_names_its_owner_and_whether_it_blocks() {
        assert_eq!(
            requested(&parsed("about:blank#settings;free")),
            Some(Request {
                name: "settings",
                owner: None,
                blocking: false,
            })
        );
        assert_eq!(
            requested(&parsed("about:blank#provider-sign-in;owner=settings")),
            Some(Request {
                name: "provider-sign-in",
                owner: Some("settings"),
                blocking: true,
            })
        );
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

    fn entered(chain: &mut Chain, label: &str, owner: &str, blocking: bool) {
        assert!(chain.reserve(label, owner), "{label} over {owner}");
        chain.enter(label.to_owned(), owner.to_owned(), blocking);
        chain.opening = false;
    }

    #[test]
    fn a_blocking_window_holds_its_owner_until_it_is_gone() {
        let mut chain = Chain::default();
        assert!(chain.reserve("task-review", MAIN));
        assert!(!chain.reserve("task-split", MAIN), "creation is in flight");
        chain.enter("task-review".to_owned(), MAIN.to_owned(), true);
        chain.opening = false;
        assert!(
            !chain.reserve("task-review", "task-review"),
            "duplicate label"
        );
        assert!(!chain.reserve("task-split", MAIN), "main is held");
        entered(&mut chain, "task-split", "task-review", true);
        chain.closing("task-split", true);
        assert!(chain.destroyed("task-split"));
        assert!(
            !chain.reserve("task-other", "task-review"),
            "teardown is pending"
        );
        assert_eq!(
            chain.teardown(),
            Some(Teardown::Resume(vec![("task-review".into(), true)]))
        );
        assert!(chain.reserve("task-split", "task-review"));
    }

    #[test]
    fn a_free_window_leaves_its_owner_working() {
        let mut chain = Chain::default();
        entered(&mut chain, "task-settings", MAIN, false);
        assert!(chain.can_own(MAIN), "settings leaves main working");
        // A dialog of the main window and one of Settings each hold only
        // their own owner.
        entered(&mut chain, "task-review", MAIN, true);
        assert!(!chain.can_own(MAIN));
        entered(&mut chain, "task-provider-sign-in", "task-settings", true);
        assert!(!chain.can_own("task-settings"));
        assert!(chain.destroyed("task-review"));
        assert_eq!(
            chain.teardown(),
            Some(Teardown::Resume(vec![(MAIN.into(), false)]))
        );
        assert!(chain.can_own(MAIN));
        assert!(!chain.can_own("task-settings"));
        // Closing Settings takes its own dialog with it, and nothing it
        // never held is resumed.
        assert!(chain.destroyed("task-settings"));
        assert_eq!(
            chain.teardown(),
            Some(Teardown::Destroy(vec!["task-provider-sign-in".into()]))
        );
        assert!(chain.destroyed("task-provider-sign-in"));
        assert_eq!(chain.teardown(), None);
        assert!(chain.tasks.is_empty());
        assert!(chain.can_own(MAIN));
    }

    #[test]
    fn a_destroyed_owner_keeps_its_ancestor_blocked_until_descendants_are_gone() {
        let mut chain = Chain::default();
        chain.enter("task-review".to_owned(), MAIN.to_owned(), true);
        chain.enter("task-split".to_owned(), "task-review".to_owned(), true);
        chain.enter("task-account".to_owned(), "task-split".to_owned(), true);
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
        assert!(!chain.can_own(MAIN));
        assert!(chain.destroyed("task-split"));
        assert_eq!(
            chain.teardown(),
            Some(Teardown::Resume(vec![(MAIN.into(), false)]))
        );
        assert!(chain.can_own(MAIN));
    }

    #[test]
    fn destruction_during_creation_is_settled_after_creation_and_never_resumes_main() {
        let mut chain = Chain::default();
        chain.enter("task-review".to_owned(), MAIN.to_owned(), true);
        assert!(chain.reserve("task-split", "task-review"));
        assert!(!chain.destroyed(MAIN));
        assert!(!chain.can_own(MAIN));
        assert_eq!(chain.teardown(), None);
        chain.opening = false;
        assert_eq!(
            chain.teardown(),
            Some(Teardown::Destroy(vec!["task-review".into()]))
        );
        assert!(chain.destroyed("task-review"));
        assert_eq!(chain.teardown(), None);
        assert!(chain.tasks.is_empty());
        assert!(!chain.can_own(MAIN));
    }

    #[test]
    fn task_labels_never_name_the_shell_windows() {
        assert!(is_task_window("task-about"));
        assert!(!is_task_window("main"));
        assert!(!is_task_window("startup"));
    }
}
