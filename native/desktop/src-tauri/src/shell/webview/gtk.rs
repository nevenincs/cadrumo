//! WebKitGTK's side of the shell's webview restrictions and recovery, on Linux.
//!
//! WebKitGTK binds no reload, print, find or zoom keys of its own, and keeps
//! no form history or saved passwords; the browser features it does offer are
//! its default context menu and the web inspector, which the inspector's keys
//! open only while developer extras are enabled. Its page runs in one web
//! process per view; when that process ends the view shows nothing until the
//! page is loaded again, so its end is the main-frame renderer's end.
use super::{Recovery, require, respond, verdict, webview_identity};
use cadrumo_application::diagnostics::{
    Diagnostics,
    webview::{
        FailureReason, MonitorOperation, ProcessKind, ReadFailures, WebviewFailure, WebviewIdentity,
    },
};
use std::{cell::RefCell, io, sync::Arc};
use tauri::{Manager, Runtime, Webview};
use webkit2gtk::{SettingsExt, WebProcessTerminationReason, WebViewExt};

/// Turns off the default context menu and the web inspector, then reads the
/// inspector setting back.
pub fn restrict<R: Runtime>(webview: &Webview<R>, diagnostics: Arc<Diagnostics>) {
    require(webview, diagnostics, |platform| {
        let view = platform.inner();
        // Handling the signal shows no menu; the shell draws its own.
        view.connect_context_menu(|_, _, _, _| true);
        verdict(
            WebViewExt::settings(&view)
                .ok_or_else(|| io::Error::other("the webview has no settings"))
                .and_then(|settings| {
                    settings.set_enable_developer_extras(false);
                    if settings.enables_developer_extras() {
                        return Err(io::Error::other("developer extras stayed enabled"));
                    }
                    Ok(())
                }),
        )
    });
}

/// Observes the end of the webview's web process, independently of
/// browser-feature admission.
pub fn observe<R: Runtime>(webview: &Webview<R>, diagnostics: Arc<Diagnostics>) {
    let identity = webview_identity(webview.label());
    let reporter = diagnostics.clone();
    // The handler looks the webview up by label when it acts, so it holds no
    // reference to the webview.
    let app = webview.app_handle().clone();
    let label = webview.label().to_owned();
    let dispatched = webview.with_webview(move |platform| {
        // Signals run on the main thread, one at a time.
        let recovery = RefCell::new(Recovery::default());
        platform
            .inner()
            .connect_web_process_terminated(move |_, reason| {
                respond(
                    &app,
                    &label,
                    &mut recovery.borrow_mut(),
                    process_fact(identity, reason),
                    &reporter,
                );
            });
    });
    if dispatched.is_err() {
        diagnostics.webview_failure(WebviewFailure::MonitorUnavailable {
            webview: identity,
            operation: MonitorOperation::Dispatch,
            hresult: None,
        });
    }
}

/// The failure WebKitGTK reports: which process ended is always the page's,
/// and the reason is all it says. WebView2's numeric codes do not apply.
fn process_fact(identity: WebviewIdentity, reason: WebProcessTerminationReason) -> WebviewFailure {
    WebviewFailure::ProcessFailed {
        webview: identity,
        kind: Some(ProcessKind::RenderProcessExited),
        kind_code: None,
        reason: Some(match reason {
            WebProcessTerminationReason::Crashed => FailureReason::Crashed,
            WebProcessTerminationReason::ExceededMemoryLimit => FailureReason::OutOfMemory,
            WebProcessTerminationReason::TerminatedByApi => FailureReason::Terminated,
            _ => FailureReason::Unrecognized,
        }),
        reason_code: None,
        exit_code: None,
        read_failures: ReadFailures::default(),
        recovery: None,
    }
}

#[cfg(test)]
mod tests {
    use super::super::{Notice, Notices, tests::handle};
    use super::*;
    use std::time::Instant;

    #[test]
    fn an_ended_web_process_reloads_the_main_page_once_and_then_reports_it() {
        let notices = Notices::default();
        let mut recovery = Recovery::default();
        let now = Instant::now();
        let crashed = process_fact(WebviewIdentity::Main, WebProcessTerminationReason::Crashed);
        let (record, notice) = handle(&mut recovery, &notices, crashed, Ok(()), now);
        assert_eq!(record["kind"], "render_process_exited");
        assert_eq!(record["reason"], "crashed");
        assert_eq!(record["recovery"], "reloaded");
        assert!(record["kindCode"].is_null() && record["exitCode"].is_null());
        assert_eq!(notice, Some(Notice::Reloaded));
        let ran_out = process_fact(
            WebviewIdentity::Main,
            WebProcessTerminationReason::ExceededMemoryLimit,
        );
        let (record, notice) = handle(&mut recovery, &notices, ran_out, Ok(()), now);
        assert_eq!(record["reason"], "out_of_memory");
        assert_eq!(record["recovery"], "reloaded_to_report_failure");
        assert_eq!(notice, Some(Notice::Failed));
    }

    #[test]
    fn a_refused_reload_leaves_the_restart_notice_and_other_windows_are_left_alone() {
        let notices = Notices::default();
        let mut recovery = Recovery::default();
        let ended = process_fact(
            WebviewIdentity::Main,
            WebProcessTerminationReason::TerminatedByApi,
        );
        let (record, notice) = handle(
            &mut recovery,
            &notices,
            ended,
            Err(io::Error::other("refused")),
            Instant::now(),
        );
        assert_eq!(record["reason"], "terminated");
        assert_eq!(record["recovery"], "reload_failed");
        assert_eq!(notice, Some(Notice::Failed));
        let startup = process_fact(
            WebviewIdentity::Startup,
            WebProcessTerminationReason::Crashed,
        );
        let (record, notice) = handle(&mut recovery, &notices, startup, Ok(()), Instant::now());
        assert!(record.get("recovery").is_none(), "{record}");
        assert_eq!(notice, None);
    }
}
