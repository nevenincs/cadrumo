//! WebView2's side of the shell's webview restrictions and recovery, on
//! Windows. The COM calls live in the platform crate; process-failure
//! callbacks carry only numeric telemetry.
use super::{Recovery, require, respond, verdict, webview_identity};
use cadrumo_application::diagnostics::{
    Diagnostics,
    webview::{MonitorOperation, ReadFailures, WebviewFailure, WebviewIdentity},
};
use std::sync::Arc;
use tauri::{Manager, Runtime, Webview};

/// Turns off browser accelerator keys, default context menus, form autofill
/// and password saving.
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
            respond(
                &app,
                &label,
                &mut recovery,
                process_fact(identity, failure),
                &sink,
            );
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
    use super::super::{Notice, Notices, tests::handle};
    use super::*;
    use std::{io, time::Instant};

    /// The failure WebView2 reports by its raw kind and reason codes.
    fn failure(kind: i32, reason: i32) -> WebviewFailure {
        use cadrumo_platform::desktop::webview_process::{ProcessFailure, ReadFailures as Reads};
        process_fact(
            WebviewIdentity::Main,
            ProcessFailure {
                kind: Some(kind),
                reason: Some(reason),
                exit_code: Some(1),
                read_failures: Reads::default(),
            },
        )
    }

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
    fn a_killed_page_process_is_reloaded_and_the_record_says_so() {
        // WebView2 reports a killed main-frame renderer as kind 1
        // (RENDER_PROCESS_EXITED) with reason 2 (TERMINATED).
        let notices = Notices::default();
        let mut recovery = Recovery::default();
        let start = Instant::now();
        let (record, notice) = handle(&mut recovery, &notices, failure(1, 2), Ok(()), start);
        assert_eq!(record["kind"], "render_process_exited");
        assert_eq!(record["reason"], "terminated");
        assert_eq!(record["recovery"], "reloaded");
        assert_eq!(notice, Some(Notice::Reloaded));

        // A second renderer killed at once is a repeat inside the bound.
        let (record, notice) = handle(&mut recovery, &notices, failure(1, 2), Ok(()), start);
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
            failure(2, 1),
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
            let (record, notice) = handle(&mut recovery, &notices, failure(kind, 3), Ok(()), now);
            assert!(record.get("recovery").is_none(), "{record}");
            assert_eq!(notice, None);
        }
        // An ended browser process (0) cannot be reloaded.
        let (record, notice) = handle(&mut recovery, &notices, failure(0, 3), Ok(()), now);
        assert_eq!(record["kind"], "browser_process_exited");
        assert_eq!(record["recovery"], "not_reloaded");
        assert_eq!(notice, None);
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
