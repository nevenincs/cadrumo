//! Restrict browser features and observe failures of each shell WebView.
//! The shell's keymap and its own drawn menus own browser accelerator keys and
//! context menus; process-failure callbacks carry only numeric telemetry.
//!
//! The COM calls live in the platform crate; this module reports their
//! outcome and refuses a webview it could not restrict. Missing failure
//! telemetry is reported without terminating or reloading the shell. A main
//! window whose page process ended is reloaded once; see [`Recovery`].
use cadrumo_application::{
    diagnostics::{
        Diagnostics, ExitPath,
        webview::{
            MonitorOperation, ProcessKind, ReadFailures, RecoveryStep, WebviewFailure,
            WebviewIdentity,
        },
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

/// Turns off browser accelerator keys and default context menus.
pub fn restrict<R: Runtime>(webview: &Webview<R>, diagnostics: Arc<Diagnostics>) {
    require(webview, diagnostics, |platform| {
        verdict(cadrumo_platform::desktop::disable_browser_features(
            &platform.controller(),
        ))
    });
}

/// Observe process failures independently of browser-feature admission. Missing
/// telemetry is recorded but does not end or reload an otherwise usable shell.
pub fn observe<R: Runtime>(webview: &Webview<R>, diagnostics: Arc<Diagnostics>) {
    use cadrumo_platform::desktop::webview_process::{self, MonitorOperation as PlatformOperation};
    let identity = webview_identity(webview.label());
    let reporter = diagnostics.clone();
    // The handler looks the webview up by label when it acts, so it holds no
    // reference to the webview or its controller.
    let app = webview.app_handle().clone();
    let label = webview.label().to_owned();
    let dispatched = webview.with_webview(move |platform| {
        let sink = reporter.clone();
        let mut recovery = Recovery::default();
        let result = webview_process::monitor(&platform.controller(), move |failure| {
            let fact = process_fact(identity, failure);
            let WebviewFailure::ProcessFailed { kind, .. } = fact else {
                sink.webview_failure(fact);
                return;
            };
            let action = recovery.decide(identity, kind, Instant::now());
            let notices = app.try_state::<Notices>();
            let step = recover(action, notices.as_deref(), || {
                app.get_webview_window(&label)
                    .ok_or_else(|| io::Error::other("the webview is gone"))
                    .and_then(|view| view.reload().map_err(io::Error::other))
            });
            // One record says what failed and what the shell did about it.
            sink.webview_failure(step.map_or(fact, |step| fact.with_recovery(step)));
        });
        if let Err(failure) = result {
            let operation = match failure.operation {
                PlatformOperation::CoreWebview => MonitorOperation::CoreWebview,
                PlatformOperation::Register => MonitorOperation::Register,
            };
            reporter.webview_failure(WebviewFailure::MonitorUnavailable {
                webview: identity,
                operation,
                hresult: Some(failure.hresult),
            });
        }
    });
    if dispatched.is_err() {
        diagnostics.webview_failure(WebviewFailure::MonitorUnavailable {
            webview: identity,
            operation: MonitorOperation::Dispatch,
            hresult: None,
        });
    }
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

/// What the shell does after one WebView2 process failure.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Action {
    /// WebView2 recreates the process itself, or the failure leaves the page usable.
    None,
    /// The main page's process ended: load the page again and say it recovered.
    Reload,
    /// It ended again soon after a reload: record a typed failure and load the
    /// page once more only so it can tell the person to restart Cadrumo.
    ReportFailure,
    /// Nothing can bring the page back: record a typed failure.
    Fail,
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

/// Decides how the main window recovers from a WebView2 process failure.
///
/// WebView2 recreates a failed GPU, utility, sandbox-helper or plugin process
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

fn process_fact(
    identity: WebviewIdentity,
    failure: cadrumo_platform::desktop::webview_process::ProcessFailure,
) -> WebviewFailure {
    let reads = failure.read_failures;
    WebviewFailure::process(
        identity,
        failure.kind,
        failure.reason,
        failure.exit_code,
        ReadFailures {
            arguments_hresult: reads.arguments_hresult,
            kind_hresult: reads.kind_hresult,
            details_hresult: reads.details_hresult,
            reason_hresult: reads.reason_hresult,
            exit_code_hresult: reads.exit_code_hresult,
        },
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn window_attribution_is_closed_and_survives_process_projection() {
        use cadrumo_platform::desktop::webview_process::{ProcessFailure, ReadFailures as Reads};
        for (label, expected) in [
            ("startup", "startup"),
            ("main", "main"),
            ("private-url-profile-canary", "other"),
        ] {
            let fact = process_fact(
                webview_identity(label),
                ProcessFailure {
                    kind: Some(0),
                    reason: Some(0),
                    exit_code: Some(-2_147_483_645),
                    read_failures: Reads::default(),
                },
            );
            let encoded = serde_json::to_value(fact).unwrap();
            assert_eq!(encoded["webview"], expected);
            assert_eq!(encoded["kind"], "browser_process_exited");
            assert_eq!(encoded["exitCode"], -2_147_483_645_i32);
            assert!(!encoded.to_string().contains("canary"));
        }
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

    /// What one WebView2 event, by its raw kind and reason codes, leaves in
    /// the record and for the next page.
    fn handle(
        recovery: &mut Recovery,
        notices: &Notices,
        kind: i32,
        reason: i32,
        reload: io::Result<()>,
        now: Instant,
    ) -> (serde_json::Value, Option<Notice>) {
        use cadrumo_platform::desktop::webview_process::{ProcessFailure, ReadFailures as Reads};
        let fact = process_fact(
            WebviewIdentity::Main,
            ProcessFailure {
                kind: Some(kind),
                reason: Some(reason),
                exit_code: Some(1),
                read_failures: Reads::default(),
            },
        );
        let WebviewFailure::ProcessFailed { kind, .. } = fact else {
            unreachable!("a process failure stays one");
        };
        let step = recover(
            recovery.decide(fact_webview(fact), kind, now),
            Some(notices),
            || reload,
        );
        let recorded = step.map_or(fact, |step| fact.with_recovery(step));
        (serde_json::to_value(recorded).unwrap(), notices.take())
    }

    fn fact_webview(fact: WebviewFailure) -> WebviewIdentity {
        match fact {
            WebviewFailure::ProcessFailed { webview, .. }
            | WebviewFailure::MonitorUnavailable { webview, .. } => webview,
        }
    }

    #[test]
    fn a_killed_page_process_is_reloaded_and_the_record_says_so() {
        // WebView2 reports a killed main-frame renderer as kind 1
        // (RENDER_PROCESS_EXITED) with reason 2 (TERMINATED).
        let notices = Notices::default();
        let mut recovery = Recovery::default();
        let start = Instant::now();
        let (record, notice) = handle(&mut recovery, &notices, 1, 2, Ok(()), start);
        assert_eq!(record["kind"], "render_process_exited");
        assert_eq!(record["reason"], "terminated");
        assert_eq!(record["recovery"], "reloaded");
        assert_eq!(notice, Some(Notice::Reloaded));

        // A second renderer killed at once is a repeat inside the bound.
        let (record, notice) = handle(&mut recovery, &notices, 1, 2, Ok(()), start);
        assert_eq!(record["recovery"], "reloaded_to_report_failure");
        assert_eq!(notice, Some(Notice::Failed));
    }

    #[test]
    fn a_refused_reload_is_recorded_and_leaves_the_restart_notice() {
        let notices = Notices::default();
        let mut recovery = Recovery::default();
        let (record, notice) = handle(
            &mut recovery,
            &notices,
            2,
            1,
            Err(io::Error::other("refused")),
            Instant::now(),
        );
        assert_eq!(record["kind"], "render_process_unresponsive");
        assert_eq!(record["recovery"], "reload_failed");
        assert_eq!(notice, Some(Notice::Failed));
    }

    #[test]
    fn other_kinds_record_what_was_done_without_a_notice() {
        let notices = Notices::default();
        let mut recovery = Recovery::default();
        let now = Instant::now();
        // GPU (6), utility (4) and frame renderer (3) are recreated by WebView2.
        for kind in [6, 4, 3] {
            let (record, notice) = handle(&mut recovery, &notices, kind, 3, Ok(()), now);
            assert!(record.get("recovery").is_none(), "{record}");
            assert_eq!(notice, None);
        }
        // An ended browser process (0) cannot be reloaded.
        let (record, notice) = handle(&mut recovery, &notices, 0, 3, Ok(()), now);
        assert_eq!(record["kind"], "browser_process_exited");
        assert_eq!(record["recovery"], "not_reloaded");
        assert_eq!(notice, None);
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

    #[test]
    fn process_observations_preserve_partial_metadata_without_claiming_a_child_exit() {
        use cadrumo_platform::desktop::webview_process::{ProcessFailure, ReadFailures as Reads};
        let fact = process_fact(
            WebviewIdentity::Main,
            ProcessFailure {
                kind: Some(2),
                reason: None,
                exit_code: Some(259),
                read_failures: Reads {
                    reason_hresult: Some(-2_147_467_259),
                    ..Reads::default()
                },
            },
        );
        let diagnostics = Diagnostics::default();
        diagnostics.webview_failure(fact);
        let snapshot = diagnostics.snapshot(u64::MAX);
        assert!(snapshot.processes.is_empty() && snapshot.output.is_empty());
        let event = &snapshot.events[0];
        assert!(event.process.is_none() && event.status.is_none());
        assert_eq!(event.webview_failure, Some(fact));
        let serialized = serde_json::to_value(event).unwrap();
        assert_eq!(
            serialized["webviewFailure"]["kind"],
            "render_process_unresponsive"
        );
        assert_eq!(serialized["webviewFailure"]["exitCode"], 259);
        assert_eq!(
            serialized["webviewFailure"]["readFailures"]["reasonHresult"],
            -2_147_467_259_i32
        );
    }
}
