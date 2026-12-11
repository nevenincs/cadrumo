//! Restrict browser features and observe the page-process failures of each
//! shell webview, on each platform through its own webview: WebView2 on
//! Windows ([`webview2`]) and WebKitGTK on Linux ([`gtk`]). The shell's keymap
//! and its own drawn menus own browser accelerator keys and context menus.
//!
//! This module reports a platform's outcome and refuses a webview it could
//! not restrict. Missing failure telemetry is reported without terminating or
//! reloading the shell. A main window whose page process ended is reloaded
//! once; see [`Recovery`]. Its next page asks why through `webview_recovery`.
#[cfg(target_os = "linux")]
pub mod gtk;
#[cfg(windows)]
pub mod webview2;

use cadrumo_application::{
    diagnostics::{
        Diagnostics, ExitPath,
        webview::{ProcessKind, RecoveryStep, WebviewFailure, WebviewIdentity},
    },
    error::application::{ApplicationError, ErrorCode, Operation, Result},
};
use serde::Serialize;
use std::{
    io,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use tauri::{AppHandle, Manager, Runtime, State, Webview};

/// Maps a platform outcome to the host's typed failure: a runtime without
/// the needed settings interface is an unsupported platform, anything else a
/// webview failure.
pub fn verdict(outcome: io::Result<()>) -> Result<()> {
    outcome.map_err(|error| {
        let code = if error.kind() == io::ErrorKind::Unsupported {
            ErrorCode::UnsupportedPlatform
        } else {
            ErrorCode::WebviewFailed
        };
        ApplicationError::new(code, Operation::Webview).caused_by(error)
    })
}

/// Records the failure and ends the application: a webview that could not be
/// configured as required is not shown to the user.
pub fn refuse<R: Runtime>(app: &AppHandle<R>, diagnostics: &Diagnostics, error: ApplicationError) {
    diagnostics.failure(error);
    diagnostics.exit_by(ExitPath::WindowFailed);
    app.exit(1);
}

/// Runs `check` against the webview's controller on the main thread,
/// refusing on any failure, including a failure to reach the webview.
pub fn require<R: Runtime>(
    webview: &Webview<R>,
    diagnostics: Arc<Diagnostics>,
    check: impl FnOnce(&tauri::webview::PlatformWebview) -> Result<()> + Send + 'static,
) {
    let app = webview.app_handle().clone();
    let reporter = diagnostics.clone();
    let dispatched = webview.with_webview(move |platform| {
        if let Err(error) = check(&platform) {
            refuse(&app, &reporter, error);
        }
    });
    if let Err(error) = dispatched {
        refuse(
            webview.app_handle(),
            &diagnostics,
            ApplicationError::new(ErrorCode::WebviewFailed, Operation::Webview).caused_by(error),
        );
    }
}

/// Answers one observed failure of the webview `label`: the recorded failure
/// says what failed and what the shell did about it.
fn respond<R: Runtime>(
    app: &AppHandle<R>,
    label: &str,
    recovery: &mut Recovery,
    fact: WebviewFailure,
    diagnostics: &Diagnostics,
) {
    let notices = app.try_state::<Notices>();
    let recorded = answer(
        recovery,
        fact,
        notices.as_deref(),
        || {
            app.get_webview_window(label)
                .ok_or_else(|| io::Error::other("the webview is gone"))
                .and_then(|view| view.reload().map_err(io::Error::other))
        },
        Instant::now(),
    );
    diagnostics.webview_failure(recorded);
}

/// Decides about a process failure observed at `now`, carries the decision
/// out, and returns the failure with what was done. Any other observation is
/// returned as it is.
fn answer(
    recovery: &mut Recovery,
    fact: WebviewFailure,
    notices: Option<&Notices>,
    reload: impl FnOnce() -> io::Result<()>,
    now: Instant,
) -> WebviewFailure {
    let WebviewFailure::ProcessFailed { webview, kind, .. } = fact else {
        return fact;
    };
    let step = recover(recovery.decide(webview, kind, now), notices, reload);
    step.map_or(fact, |step| fact.with_recovery(step))
}

/// Carries out `action`: leaves the notice the next page of the main window
/// shows, then asks for that page. A refused reload leaves the restart notice
/// for any page that loads later. `None` when the failure needed nothing.
fn recover(
    action: Action,
    notices: Option<&Notices>,
    reload: impl FnOnce() -> io::Result<()>,
) -> Option<RecoveryStep> {
    let (notice, step) = match action {
        Action::None => return None,
        Action::Fail => return Some(RecoveryStep::NotReloaded),
        Action::Reload => (Notice::Reloaded, RecoveryStep::Reloaded),
        Action::ReportFailure => (Notice::Failed, RecoveryStep::ReloadedToReportFailure),
    };
    // Posted before the reload, so the new page finds it when it asks.
    if let Some(notices) = notices {
        notices.post(notice);
    }
    if reload().is_ok() {
        return Some(step);
    }
    if let Some(notices) = notices {
        notices.post(Notice::Failed);
    }
    Some(RecoveryStep::ReloadFailed)
}

/// A second page-process failure this soon after a reload is not reloaded again.
const REPEATED_FAILURE_BOUND: Duration = Duration::from_secs(120);

/// What the shell does after one process failure of a webview.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Action {
    /// The webview recreates the process itself, or the failure leaves the page usable.
    None,
    /// The main page's process ended: load the page again and say it recovered.
    Reload,
    /// It ended again soon after a reload: record a typed failure and load the
    /// page once more only so it can tell the person to restart Cadrumo.
    ReportFailure,
    /// Nothing can bring the page back: record a typed failure.
    Fail,
}

/// Decides how the main window recovers from a process failure of its webview.
///
/// The page process is WebView2's main-frame renderer on Windows and the
/// WebKit web process on Linux. WebView2 recreates a failed GPU, utility, sandbox-helper or plugin process
/// on its own, and a failed frame-only renderer leaves the top-level page
/// running, so those need nothing. A main-frame renderer that ended or stopped
/// answering leaves an error page until the page is loaded again: the first
/// such failure reloads it. One within [`REPEATED_FAILURE_BOUND`] of that
/// reload is a failure a reload does not cure: the page is loaded once more
/// only to report it, and any later failure is recorded without a reload. An
/// ended browser process closes the webview for good, so nothing can reload
/// it. Only the main window is recovered; the startup window lives for the
/// launch alone.
#[derive(Debug, Default)]
struct Recovery {
    last_reload: Option<Instant>,
    failure_reported: bool,
}

impl Recovery {
    fn decide(
        &mut self,
        webview: WebviewIdentity,
        kind: Option<ProcessKind>,
        now: Instant,
    ) -> Action {
        if webview != WebviewIdentity::Main {
            return Action::None;
        }
        match kind {
            Some(ProcessKind::RenderProcessExited | ProcessKind::RenderProcessUnresponsive) => {
                if self.failure_reported {
                    return Action::Fail;
                }
                if self.last_reload.is_some_and(|last| {
                    now.saturating_duration_since(last) < REPEATED_FAILURE_BOUND
                }) {
                    self.failure_reported = true;
                    return Action::ReportFailure;
                }
                self.last_reload = Some(now);
                Action::Reload
            }
            Some(ProcessKind::BrowserProcessExited) => Action::Fail,
            _ => Action::None,
        }
    }
}

fn webview_identity(label: &str) -> WebviewIdentity {
    match label {
        "startup" => WebviewIdentity::Startup,
        "main" => WebviewIdentity::Main,
        _ => WebviewIdentity::Other,
    }
}

/// Why the host reloaded the main window: its page process ended and the page
/// was loaded again, or it ended again soon after such a reload and only a
/// restart of Cadrumo brings it back.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "WebviewRecovery")
)]
#[serde(rename_all = "snake_case")]
pub enum Notice {
    /// The page's process ended and the page was loaded again.
    Reloaded,
    /// It ended again soon after a reload; a restart is the way out.
    Failed,
}

/// The notice the next page of the main window takes, at most one.
#[derive(Debug, Default)]
pub struct Notices(Mutex<Option<Notice>>);

impl Notices {
    /// Leaves `notice` for the next page, replacing any it has not taken.
    fn post(&self, notice: Notice) {
        *self
            .0
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner()) = Some(notice);
    }

    fn take(&self) -> Option<Notice> {
        self.0
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .take()
    }
}

/// Why the host last reloaded the main window, once: the page says it.
#[tauri::command]
async fn webview_recovery(notices: State<'_, Notices>) -> Result<Option<Notice>> {
    Ok(notices.take())
}

pub fn commands<R: Runtime>() -> crate::app::Commands<R> {
    crate::app::commands![webview_recovery]
}

#[cfg(test)]
mod tests {
    use super::*;

    /// What one observed failure leaves in the record and for the next page.
    pub(super) fn handle(
        recovery: &mut Recovery,
        notices: &Notices,
        fact: WebviewFailure,
        reload: io::Result<()>,
        now: Instant,
    ) -> (serde_json::Value, Option<Notice>) {
        let recorded = answer(recovery, fact, Some(notices), || reload, now);
        (serde_json::to_value(recorded).unwrap(), notices.take())
    }

    #[test]
    fn a_gpu_or_helper_process_failure_needs_no_recovery() {
        let mut recovery = Recovery::default();
        let now = Instant::now();
        for kind in [
            ProcessKind::GpuProcessExited,
            ProcessKind::UtilityProcessExited,
            ProcessKind::SandboxHelperProcessExited,
            ProcessKind::FrameRenderProcessExited,
            ProcessKind::PpapiPluginProcessExited,
            ProcessKind::PpapiBrokerProcessExited,
            ProcessKind::UnknownProcessExited,
            ProcessKind::Unrecognized,
        ] {
            assert_eq!(
                recovery.decide(WebviewIdentity::Main, Some(kind), now),
                Action::None
            );
        }
        assert_eq!(
            recovery.decide(WebviewIdentity::Main, None, now),
            Action::None
        );
        // None of them spent the one reload.
        assert_eq!(
            recovery.decide(
                WebviewIdentity::Main,
                Some(ProcessKind::RenderProcessExited),
                now
            ),
            Action::Reload
        );
    }

    #[test]
    fn the_main_page_reloads_once_and_a_repeat_within_the_bound_fails() {
        let mut recovery = Recovery::default();
        let start = Instant::now();
        assert_eq!(
            recovery.decide(
                WebviewIdentity::Main,
                Some(ProcessKind::RenderProcessExited),
                start
            ),
            Action::Reload
        );
        // A failure at the bound from the last reload is reloaded again.
        let later = start + REPEATED_FAILURE_BOUND;
        assert_eq!(
            recovery.decide(
                WebviewIdentity::Main,
                Some(ProcessKind::RenderProcessExited),
                later
            ),
            Action::Reload
        );
        let soon = later + REPEATED_FAILURE_BOUND - Duration::from_secs(1);
        assert_eq!(
            recovery.decide(
                WebviewIdentity::Main,
                Some(ProcessKind::RenderProcessUnresponsive),
                soon
            ),
            Action::ReportFailure
        );
        // Once reported, a page that keeps failing is never reloaded again.
        let much_later = soon + REPEATED_FAILURE_BOUND * 10;
        assert_eq!(
            recovery.decide(
                WebviewIdentity::Main,
                Some(ProcessKind::RenderProcessExited),
                much_later
            ),
            Action::Fail
        );
    }

    #[test]
    fn the_notice_is_taken_once() {
        let notices = Notices::default();
        assert_eq!(notices.take(), None);
        notices.post(Notice::Reloaded);
        notices.post(Notice::Failed);
        assert_eq!(notices.take(), Some(Notice::Failed));
        assert_eq!(notices.take(), None);
        assert_eq!(
            serde_json::to_value(Notice::Reloaded).unwrap(),
            serde_json::json!("reloaded")
        );
    }

    #[test]
    fn an_ended_browser_process_fails_and_other_windows_are_left_alone() {
        let mut recovery = Recovery::default();
        let now = Instant::now();
        assert_eq!(
            recovery.decide(
                WebviewIdentity::Main,
                Some(ProcessKind::BrowserProcessExited),
                now
            ),
            Action::Fail
        );
        for webview in [WebviewIdentity::Startup, WebviewIdentity::Other] {
            for kind in [
                ProcessKind::BrowserProcessExited,
                ProcessKind::RenderProcessExited,
            ] {
                assert_eq!(recovery.decide(webview, Some(kind), now), Action::None);
            }
        }
    }

    #[test]
    fn a_missing_settings_interface_is_an_unsupported_platform() {
        verdict(Ok(())).unwrap();
        let missing =
            verdict(Err(io::Error::new(io::ErrorKind::Unsupported, "no cast"))).unwrap_err();
        assert_eq!(missing.code, ErrorCode::UnsupportedPlatform);
        assert_eq!(missing.operation, Operation::Webview);
        let failed = verdict(Err(io::Error::other("E_FAIL"))).unwrap_err();
        assert_eq!(failed.code, ErrorCode::WebviewFailed);
        assert_eq!(failed.operation, Operation::Webview);
        assert!(std::error::Error::source(&failed).is_some());
    }

    /// The schema the window's generated recovery notice type is written from.
    const SCHEMA_FILE: &str = include_str!("webview.schema.json");

    #[test]
    fn the_webview_schema_file_is_current() {
        use crate::shell::host_schema::{HostSchema, assert_current};
        let mut schema = HostSchema::new();
        schema.root::<Notice>();
        assert_current(
            SCHEMA_FILE,
            &schema.document(),
            "CADRUMO_WEBVIEW_SCHEMA_OUT",
            "src/shell/webview.schema.json",
        );
    }
}
