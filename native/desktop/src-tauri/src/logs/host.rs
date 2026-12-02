//! Desktop-host records: the host's diagnostics events, and nothing else.
//!
//! Only `Diagnostics` events are read. Captured process output, which can hold
//! terminal bytes, is never requested from the snapshot.
use super::{
    format::Level,
    record::{Entry, LogSourceState, ProcessRef, SourceKind},
};
use cadrumo_application::diagnostics::{DiagnosticSource, Diagnostics, Event};
use cadrumo_application::error::application::{ErrorCode, Operation};
use serde::Serialize;
use serde_json::Value;
use std::collections::BTreeMap;

pub const SOURCE: &str = "host";
const LOGGER: &str = "desktop";

/// Tracks which diagnostics events were already turned into records.
///
/// Sequence numbers identify events even when their content and timestamps
/// are identical and the diagnostics ring has wrapped.
#[derive(Default)]
pub struct HostEvents {
    after: u64,
    pub dropped: u64,
    write_failure: Option<(ErrorCode, Operation, Option<i32>)>,
}

impl HostEvents {
    pub fn poll(&mut self, diagnostics: &Diagnostics) -> Vec<Entry> {
        // A cursor past every output chunk keeps captured output out.
        let snapshot = diagnostics.snapshot(u64::MAX);
        let events = snapshot.events;
        let mut fresh: Vec<Entry> = events
            .iter()
            .filter(|event| event.sequence > self.after)
            .map(entry)
            .collect();
        if let Some(first) = events.iter().find(|event| event.sequence > self.after) {
            let omitted = first.sequence.saturating_sub(self.after + 1);
            if omitted != 0 {
                self.dropped += omitted;
                let mut gap = entry(first);
                gap.level = Some(Level::Warning);
                gap.message = format!("host_log_gap: {omitted} records are no longer retained");
                gap.process = Some(ProcessRef {
                    role: LOGGER.into(),
                    pid: first.host_pid,
                });
                gap.context = BTreeMap::from([("dropped_records".into(), Value::from(omitted))]);
                fresh.insert(0, gap);
            }
        }
        if let Some(last) = events.last() {
            self.after = last.sequence;
        }
        let failure = snapshot
            .log_failure
            .as_ref()
            .map(|error| (error.code, error.operation, error.os_code));
        if failure != self.write_failure {
            if let (Some(error), Some(last)) = (snapshot.log_failure, events.last()) {
                let mut notice = last.clone();
                notice.kind = cadrumo_application::diagnostics::EventKind::Failure;
                notice.failure = Some(error);
                notice.status = None;
                notice.role = None;
                notice.process = None;
                notice.terminal_session = None;
                notice.stage = None;
                notice.lifecycle = None;
                notice.service = None;
                notice.helper_timing = None;
                notice.helper_result = None;
                notice.webview_failure = None;
                notice.outcome = None;
                notice.host_exit_code = None;
                notice.exit_path = None;
                notice.panic = None;
                notice.desktop_diagnostic = None;
                fresh.push(entry(&notice));
            }
            self.write_failure = failure;
        }
        fresh
    }
}

pub fn source(diagnostics: &Diagnostics) -> LogSourceState {
    let snapshot = diagnostics.snapshot(u64::MAX);
    LogSourceState {
        kind: if snapshot.log_failure.is_some() {
            SourceKind::Unreadable
        } else {
            SourceKind::Available
        },
        detail: snapshot.paths.map_or_else(
            || "desktop diagnostics (memory)".into(),
            |paths| paths.current.display().to_string(),
        ),
        failure: snapshot.log_failure,
        rejected: 0,
    }
}

fn token(value: impl Serialize) -> String {
    serde_json::to_value(value)
        .ok()
        .and_then(|value| value.as_str().map(str::to_owned))
        .unwrap_or_default()
}

pub(super) fn entry(event: &Event) -> Entry {
    let (source, logger) = match event.source {
        DiagnosticSource::Desktop => (SOURCE, LOGGER),
        DiagnosticSource::Manager => ("manager", "manager"),
        DiagnosticSource::Installer => ("installer", "installer"),
    };
    let process = event.status.as_ref().map_or_else(
        || ProcessRef {
            role: logger.to_owned(),
            pid: event.host_pid,
        },
        |status| ProcessRef {
            role: token(status.role),
            pid: status.pid,
        },
    );
    let mut context = BTreeMap::from([
        ("event_id".to_owned(), Value::from(event.sequence)),
        ("host_pid".to_owned(), Value::from(event.host_pid)),
        ("process_id".to_owned(), Value::from(process.pid)),
        ("process_role".to_owned(), Value::from(process.role.clone())),
    ]);
    if let Some(session) = event.terminal_session {
        context.insert("terminal_session".into(), Value::from(session));
    }
    if let Some(stage) = event.stage {
        context.insert("stage".into(), Value::from(token(stage)));
    }
    if let Some(outcome) = event.outcome {
        context.insert("outcome".into(), Value::from(token(outcome)));
    }
    if let Some(code) = event.host_exit_code {
        context.insert("exit_code".into(), Value::from(code));
    }
    if let Some(path) = event.exit_path {
        context.insert("exit_path".into(), Value::from(token(path)));
    }
    if let Some(role) = event.role
        && event.status.is_none()
    {
        context.insert("requested_role".into(), Value::from(token(role)));
    }
    if let Some(status) = &event.status {
        context.insert("process_ref".into(), Value::from(status.id));
        context.insert("phase".into(), Value::from(token(status.phase)));
        if let Some(code) = status.exit_code {
            context.insert("exit_code".into(), Value::from(code));
        }
    }
    if let Some(failure) = &event.failure {
        context.insert("reason_code".into(), Value::from(token(failure.code)));
        context.insert("operation".into(), Value::from(token(failure.operation)));
        if let Some(kind) = &failure.io_kind {
            context.insert("io_kind".into(), Value::from(format!("{kind:?}")));
        }
        if let Some(code) = failure.os_code {
            context.insert("os_code".into(), Value::from(code));
        }
        failure_chain_context(failure, &mut context);
    }
    if let Some(fact) = event.lifecycle {
        super::manager::lifecycle_context(fact, &mut context);
    }
    if let Some(fact) = event.webview_failure {
        webview_context(fact, &mut context);
    }
    if let Some(fact) = &event.panic {
        // Location and thread only: the hook never retains the panic message.
        if let Some(file) = &fact.file {
            context.insert("panic_file".into(), Value::from(file.clone()));
        }
        for (name, value) in [("panic_line", fact.line), ("panic_column", fact.column)] {
            if let Some(value) = value {
                context.insert(name.into(), Value::from(value));
            }
        }
        context.insert("panic_thread".into(), Value::from(fact.thread.clone()));
        context.insert("panic_thread_id".into(), Value::from(fact.thread_id));
        context.insert("panic_category".into(), Value::from(token(fact.category)));
    }
    if let Some(fact) = event.helper_timing {
        context.insert("helper_kind".into(), Value::from(token(fact.helper_kind)));
        context.insert("outcome".into(), Value::from(token(fact.outcome)));
        context.insert(
            "admission_wait_ms".into(),
            Value::from(fact.admission_wait_ms),
        );
        context.insert("total_ms".into(), Value::from(fact.total_ms));
        for (name, elapsed) in [
            ("spawn_ms", fact.spawn_ms),
            ("execution_ms", fact.execution_ms),
            ("cleanup_ms", fact.cleanup_ms),
            ("output_join_ms", fact.output_join_ms),
        ] {
            context.insert(name.into(), elapsed.map_or(Value::Null, Value::from));
        }
    }
    if let Some(fact) = &event.helper_result {
        if let Some(trace) = &fact.trace_id {
            context.insert("trace_id".into(), Value::from(trace.clone()));
        }
        context.insert("command".into(), Value::from(fact.command));
        context.insert("executable".into(), Value::from(token(fact.executable)));
        context.insert(
            "envelope_decode".into(),
            Value::from(token(fact.envelope_decode)),
        );
        context.insert("stdout_bytes".into(), Value::from(fact.stdout_bytes));
        context.insert("stderr_bytes".into(), Value::from(fact.stderr_bytes));
        for (name, value) in [
            ("code", &fact.code),
            ("reason", &fact.reason),
            ("exception_type", &fact.exception_type),
            ("raised_at", &fact.raised_at),
            ("native_subject", &fact.native_subject),
        ] {
            if let Some(value) = value {
                context.insert(name.into(), Value::from(value.clone()));
            }
        }
    }
    if let Some(fact) = event.service {
        let encoded = serde_json::to_value(fact).expect("closed service fact serializes");
        for (key, value) in encoded.as_object().expect("service fact is an object") {
            let name = match key.as_str() {
                "gatewayPort" => "gateway_port",
                "delayMs" => "delay_ms",
                "commandMs" => "command_ms",
                "personMs" => "person_ms",
                "spawnMs" => "spawn_ms",
                "queueMs" => "queue_ms",
                "creationLockMs" => "creation_lock_ms",
                "createMs" => "create_ms",
                "containMs" => "contain_ms",
                "elapsedMs" => "elapsed_ms",
                "observeMs" => "observe_ms",
                "outcomeMs" => "outcome_ms",
                "packageAbi" => "package_abi",
                "logLevel" => "log_level",
                "logLevelOverridden" => "log_level_overridden",
                name => name,
            };
            context.insert(format!("service_{name}"), value.clone());
        }
        if let cadrumo_application::diagnostics::service::ServiceFact::AgentReady {
            gateway_port,
            ..
        } = fact
        {
            context.insert("endpoint_transport".into(), Value::from("http"));
            context.insert("endpoint_host".into(), Value::from("127.0.0.1"));
            context.insert("endpoint_port".into(), Value::from(gateway_port));
        }
    }
    let mut message = token(event.kind);
    if let Some(fact) = event.webview_failure {
        message.push_str(&webview_message(fact));
    }
    if let Some(fact) = &event.panic {
        message.push_str(&format!(": {}", token(fact.category)));
        if let (Some(file), Some(line)) = (&fact.file, fact.line) {
            message.push_str(&format!(" at {file}:{line}"));
        }
        message.push_str(&format!(" on thread {}", fact.thread));
    }
    if let Some(fact) = event.service {
        let encoded = serde_json::to_value(fact).expect("closed service fact serializes");
        message = encoded["event"]
            .as_str()
            .unwrap_or("service_event")
            .to_owned();
        if let cadrumo_application::diagnostics::service::ServiceFact::AgentReady {
            gateway_port,
            ..
        } = fact
        {
            message.push_str(&format!(" at http://127.0.0.1:{gateway_port}"));
        }
        if let cadrumo_application::diagnostics::service::ServiceFact::AgentStartupTiming {
            command_ms,
            spawn_ms,
            queue_ms,
            creation_lock_ms,
            create_ms,
            contain_ms,
            person_ms,
            ..
        } = fact
        {
            message.push_str(&format!(
                ": command {command_ms} ms, process launch {spawn_ms} ms (queue {queue_ms} ms, creation lock {creation_lock_ms} ms, create {create_ms} ms, contain {contain_ms} ms), person session {person_ms} ms"
            ));
        }
        if let cadrumo_application::diagnostics::service::ServiceFact::AgentAdmissionTiming {
            admitted,
            elapsed_ms,
            ..
        } = fact
        {
            message.push_str(&if admitted {
                format!(": admitted in {elapsed_ms} ms")
            } else {
                format!(": refused after {elapsed_ms} ms")
            });
        }
        if let cadrumo_application::diagnostics::service::ServiceFact::SetupAdmissionRead {
            read,
            outcome,
            elapsed_ms,
        } = fact
        {
            message.push_str(&format!(
                ": {} read {} in {elapsed_ms} ms",
                token(read),
                token(outcome)
            ));
        }
        if let cadrumo_application::diagnostics::service::ServiceFact::OperationSettle {
            operation,
            end,
            wake,
            observes,
            cues,
            observe_ms,
            outcome_ms,
            elapsed_ms,
        } = fact
        {
            message.push_str(&format!(
                ": {} in {elapsed_ms} ms, {observes} observes ({cues} cued, last woken by {}) {observe_ms} ms, outcome read {outcome_ms} ms",
                token(end),
                token(wake)
            ));
            if let Some(operation) = operation {
                message.push_str(&format!(", operation {operation}"));
            }
        }
        if let cadrumo_application::diagnostics::service::ServiceFact::PersonRestore {
            cause,
            outcome,
        } = fact
        {
            message.push_str(&format!(": {} -> {}", token(cause), token(outcome)));
        }
        if let cadrumo_application::diagnostics::service::ServiceFact::OperationDetailUnread {
            cause,
            answer,
            ..
        } = fact
        {
            message.push_str(&format!(": {}", token(cause)));
            if let Some(answer) = answer {
                message.push_str(&format!(", runtime answered {}", token(answer)));
            }
        }
    }
    if let Some(fact) = event.lifecycle {
        let encoded = serde_json::to_value(fact).expect("closed lifecycle fact serializes");
        if let Some(name) = encoded["event"].as_str() {
            message.push_str(": ");
            message.push_str(name);
        }
        if let Some(pid) = context.get("runtime_pid").and_then(Value::as_u64) {
            message.push_str(&format!(" runtime pid {pid}"));
        }
    }
    if let Some(status) = &event.status {
        message.push_str(&format!(
            ": {} pid {}",
            serde_json::to_value(status.role)
                .ok()
                .and_then(|value| value.as_str().map(str::to_owned))
                .unwrap_or_default(),
            status.pid
        ));
        if let Some(code) = status.exit_code {
            message.push_str(&format!(", exit code {code}"));
        }
    }
    if let Some(failure) = &event.failure {
        message.push_str(&format!(
            ": {} during {}: {}",
            serde_json::to_value(failure.code)
                .ok()
                .and_then(|value| value.as_str().map(str::to_owned))
                .unwrap_or_default(),
            serde_json::to_value(failure.operation)
                .ok()
                .and_then(|value| value.as_str().map(str::to_owned))
                .unwrap_or_default(),
            failure.message
        ));
        if let Some(chain) = failure.chain_summary() {
            message.push_str(&format!(" [{chain}]"));
        }
    }
    if let Some(fact) = &event.desktop_diagnostic {
        message = format!("{}_{}", token(fact.origin), token(fact.event));
        context.insert("diagnostic_event".into(), Value::from(token(fact.event)));
        context.insert("diagnostic_origin".into(), Value::from(token(fact.origin)));
        if let Some(logger) = &fact.logger {
            context.insert("native_logger".into(), Value::from(logger.clone()));
            message.push_str(&format!(": {logger}"));
        }
        if fact.dropped != 0 {
            context.insert("dropped_reports".into(), Value::from(fact.dropped));
        }
        for (name, value) in [("line", fact.line), ("column", fact.column)] {
            if let Some(value) = value {
                context.insert(name.into(), Value::from(value));
            }
        }
        if let Some(command) = &fact.command {
            message.push_str(&format!(": {command}"));
            context.insert("command".into(), Value::from(command.clone()));
        }
        if let Some(code) = fact.code.as_ref() {
            message.push_str(&format!(": {}", token(code)));
            context.insert("reason_code".into(), Value::from(token(code)));
        }
        if let Some(reason) = &fact.reason {
            message.push_str(&format!(" ({})", reason.as_str()));
            context.insert("backend_code".into(), Value::from(reason.as_str()));
        }
        if let Some(summary) = &fact.summary {
            if let Some(template) = &summary.template {
                message.push_str(&format!(": {template}"));
                context.insert("template".into(), Value::from(template.clone()));
            }
            if let Some(module) = &summary.module {
                message.push_str(&format!(" at {module}"));
                context.insert("module".into(), Value::from(module.clone()));
                if let (Some(line), Some(column)) = (fact.line, fact.column) {
                    message.push_str(&format!(":{line}:{column}"));
                }
            }
        }
    }
    let level = super::severity::level(event);
    Entry {
        source,
        timestamp: utc(event.timestamp_ms),
        timestamp_ms: Some(event.timestamp_ms),
        level: Some(level),
        logger: Some(
            event
                .desktop_diagnostic
                .as_ref()
                .map_or(logger, |fact| fact.logger.as_deref().unwrap_or("frontend"))
                .to_owned(),
        ),
        message,
        detail: None,
        process: Some(process),
        context,
    }
}

/// The failure's check reason and each cause as payload-free context.
pub(super) fn failure_chain_context(
    failure: &cadrumo_application::error::application::ApplicationError,
    context: &mut BTreeMap<String, Value>,
) {
    if let Some(reason) = &failure.reason {
        context.insert("failure_reason".into(), Value::from(reason.to_string()));
    }
    if !failure.causes.is_empty() {
        let chain: Vec<String> = failure.causes.iter().map(|cause| cause.summary()).collect();
        context.insert("causes".into(), Value::from(chain.join(" <- ")));
    }
    let trace = failure.causes.iter().find_map(|cause| match cause {
        cadrumo_application::error::application::Cause::Child(refusal) => refusal.trace_id.clone(),
        _ => None,
    });
    if let Some(trace) = trace {
        context.insert("trace_id".into(), Value::from(trace));
    }
}

fn webview_context(
    fact: cadrumo_application::diagnostics::webview::WebviewFailure,
    context: &mut BTreeMap<String, Value>,
) {
    use cadrumo_application::diagnostics::webview::WebviewFailure;
    match fact {
        WebviewFailure::ProcessFailed {
            webview,
            kind,
            kind_code,
            reason,
            reason_code,
            exit_code,
            read_failures,
            recovery,
        } => {
            context.insert("webview_identity".into(), Value::from(token(webview)));
            context.insert("webview_event".into(), Value::from("process_failed"));
            if let Some(recovery) = recovery {
                context.insert("webview_recovery".into(), Value::from(token(recovery)));
            }
            if let Some(kind) = kind {
                context.insert("webview_process_kind".into(), Value::from(token(kind)));
            }
            if let Some(reason) = reason {
                context.insert("webview_reason".into(), Value::from(token(reason)));
            }
            for (name, code) in [
                ("webview_process_kind_code", kind_code),
                ("webview_reason_code", reason_code),
                ("webview_exit_code", exit_code),
                ("webview_arguments_hresult", read_failures.arguments_hresult),
                ("webview_kind_hresult", read_failures.kind_hresult),
                ("webview_details_hresult", read_failures.details_hresult),
                ("webview_reason_hresult", read_failures.reason_hresult),
                ("webview_exit_code_hresult", read_failures.exit_code_hresult),
            ] {
                if let Some(code) = code {
                    context.insert(name.into(), Value::from(code));
                }
            }
        }
        WebviewFailure::MonitorUnavailable {
            webview,
            operation,
            hresult,
        } => {
            context.insert("webview_identity".into(), Value::from(token(webview)));
            context.insert("webview_event".into(), Value::from("monitor_unavailable"));
            context.insert(
                "webview_monitor_operation".into(),
                Value::from(token(operation)),
            );
            if let Some(hresult) = hresult {
                context.insert("webview_hresult".into(), Value::from(hresult));
            }
        }
    }
}

fn webview_message(fact: cadrumo_application::diagnostics::webview::WebviewFailure) -> String {
    use cadrumo_application::diagnostics::webview::WebviewFailure;
    match fact {
        WebviewFailure::ProcessFailed {
            webview,
            kind,
            kind_code,
            reason,
            reason_code,
            exit_code,
            recovery,
            ..
        } => {
            let label = |name, code| match (name, code) {
                (Some(name), Some(code)) => format!("{name} ({code})"),
                _ => "unavailable".to_owned(),
            };
            let exit = exit_code.map_or_else(
                || "unavailable".to_owned(),
                |code| format!("{code} (0x{:08X})", code as u32),
            );
            let recovery =
                recovery.map_or_else(String::new, |step| format!(", recovery {}", token(step)));
            format!(
                ": webview {}, kind {}, reason {}, exit code {exit}{recovery}",
                token(webview),
                label(kind.map(token), kind_code),
                label(reason.map(token), reason_code),
            )
        }
        WebviewFailure::MonitorUnavailable {
            webview,
            operation,
            hresult,
        } => {
            let result = hresult.map_or_else(
                || "unavailable".to_owned(),
                |code| format!("{code} (0x{:08X})", code as u32),
            );
            format!(
                ": webview {}, monitor {}, HRESULT {result}",
                token(webview),
                token(operation)
            )
        }
    }
}

/// RFC 3339 UTC text with milliseconds for epoch milliseconds.
fn utc(epoch_ms: u64) -> String {
    let days = epoch_ms / 86_400_000;
    let rest = epoch_ms % 86_400_000;
    // Civil date from days since 1970-01-01 (Howard Hinnant's algorithm).
    let z = days as i64 + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}.{:03}Z",
        rest / 3_600_000,
        rest / 60_000 % 60,
        rest / 1_000 % 60,
        rest % 1_000
    )
}

#[cfg(test)]
mod tests {
    #[test]
    fn terminal_identity_reaches_the_view_but_not_a_log_failure_notice() {
        use super::HostEvents;
        use cadrumo_application::{
            diagnostics::Diagnostics,
            error::application::{ApplicationError, ErrorCode, Operation},
            process::status::ProcessRole,
        };
        let diagnostics = Diagnostics::default();
        let process = diagnostics.start(123, ProcessRole::Console);
        diagnostics.failure(ApplicationError::new(
            ErrorCode::LogUnavailable,
            Operation::Logging,
        ));
        diagnostics.failure_for_terminal(
            process,
            37,
            ApplicationError::new(ErrorCode::InvalidArguments, Operation::Terminal),
        );
        let records = HostEvents::default().poll(&diagnostics);
        let terminal = records
            .iter()
            .find(|record| {
                record
                    .context
                    .get("reason_code")
                    .is_some_and(|code| code == "invalid_arguments")
            })
            .unwrap();
        assert_eq!(terminal.context["terminal_session"], 37);
        let notice = records.last().unwrap();
        assert_eq!(notice.context["reason_code"], "log_unavailable");
        assert!(!notice.context.contains_key("terminal_session"));
    }

    #[test]
    fn frontend_severities_and_command_context_reach_the_normal_log_view() {
        use super::{HostEvents, Level};
        use cadrumo_application::diagnostics::{
            Diagnostics,
            desktop::{DesktopDiagnostic, DesktopEvent},
        };
        let diagnostics = Diagnostics::default();
        for level in [Level::Debug, Level::Info, Level::Warning, Level::Error] {
            diagnostics.desktop_diagnostic(DesktopDiagnostic {
                origin: cadrumo_application::diagnostics::desktop::DiagnosticOrigin::Frontend,
                logger: None,
                event: DesktopEvent::CommandRejected,
                level,
                command: Some("shell_window_action".into()),
                code: Some(
                    cadrumo_application::error::application::ErrorCode::WebviewFailed.into(),
                ),
                dropped: 2,
                line: Some(12),
                column: Some(7),
                reason: None,
                summary: None,
            });
        }
        let records = HostEvents::default().poll(&diagnostics);
        assert_eq!(
            records
                .iter()
                .map(|record| record.level.unwrap())
                .collect::<Vec<_>>(),
            [Level::Debug, Level::Info, Level::Warning, Level::Error]
        );
        for record in records {
            assert_eq!(record.context["command"], "shell_window_action");
            assert_eq!(record.context["reason_code"], "webview_failed");
            assert_eq!(record.context["dropped_reports"], 2);
            assert_eq!(record.context["line"], 12);
            assert!(record.message.contains("shell_window_action"));
        }
    }
    use super::*;
    use cadrumo_application::{
        diagnostics::EventKind,
        diagnostics::helper::{HelperKind, HelperOutcome, HelperTiming},
        error::application::{ApplicationError, ErrorCode, Operation},
        process::status::{ProcessPhase, ProcessRole, Stream},
    };

    #[cfg(windows)]
    #[test]
    fn helper_envelope_failure_reaches_persisted_logs_and_view_without_private_payloads() {
        use crate::shell::sign_in::process::Children;
        use cadrumo_application::diagnostics::{
            delivery_wait::delivered,
            helper::{HelperExecutable, HelperIdentity},
        };
        use std::sync::Arc;
        let identity = HelperIdentity {
            command: "config.login",
            executable: HelperExecutable::Cli,
        };
        let powershell = |script: &str| {
            let mut command = std::process::Command::new(
                std::path::Path::new(&std::env::var_os("SystemRoot").unwrap())
                    .join("System32/WindowsPowerShell/v1.0/powershell.exe"),
            );
            command.args([
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                script,
            ]);
            // A test's children never open a console on the person's screen.
            std::os::windows::process::CommandExt::creation_flags(&mut command, 0x0800_0000);
            command
        };
        use cadrumo_application::diagnostics::helper::HelperDecode;
        let directory = std::env::temp_dir().join(format!(
            "cadrumo-helper-diagnostics-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir(&directory).unwrap();
        let diagnostics = Arc::new(Diagnostics::default());
        diagnostics.configure(&directory, 64 * 1024, 1).unwrap();
        let children = Children::new(diagnostics.clone());
        let envelope = serde_json::json!({
            "schema_version":"2", "command":"config.login", "status":"error",
            "active_profile":"PRIVATE-PROFILE-CANARY",
            "error":{"code":"INTERNAL", "message":"PRIVATE-MESSAGE-CANARY",
                "trace_id":"0123456789abcdef0123456789abcdef",
                "context":{"reason":"unexpected_failure", "exception_type":"AttributeError",
                    "raised_at":"cadrumo_runtime.host.connection:submit:42",
                    "private":"PRIVATE-CONTEXT-CANARY"}}
        });
        let script = format!(
            "[Console]::Out.Write('PRIVATE-STDOUT-CANARY'); [Console]::Error.Write('{envelope}'); exit 1"
        );
        let output = children.run(identity, powershell(&script), None).unwrap();
        // The file is written by the diagnostics writer, not by the recording call.
        delivered(&diagnostics);
        let snapshot = diagnostics.snapshot(0);
        let event = snapshot
            .events
            .iter()
            .find(|event| event.helper_result.is_some())
            .unwrap();
        let fact = event.helper_result.as_ref().unwrap();
        assert_eq!(fact.envelope_decode, HelperDecode::Refused);
        assert_eq!(fact.code.as_deref(), Some("INTERNAL"));
        assert_eq!(fact.exception_type.as_deref(), Some("AttributeError"));
        assert_eq!(
            fact.raised_at.as_deref(),
            Some("cadrumo_runtime.host.connection:submit:42")
        );
        assert_eq!(
            fact.trace_id.as_deref(),
            Some("0123456789abcdef0123456789abcdef")
        );
        assert_eq!(fact.stdout_bytes, output.stdout.len() as u64);
        assert_eq!(fact.stderr_bytes, output.stderr.len() as u64);
        assert_eq!(event.process, Some(snapshot.processes[0].id));
        assert_eq!(
            event.status.as_ref().unwrap().pid,
            snapshot.processes[0].pid
        );
        assert_eq!(
            event.status.as_ref().unwrap().stderr_bytes,
            fact.stderr_bytes
        );
        assert!(snapshot.output.is_empty());
        let records = HostEvents::default().poll(&diagnostics);
        let record = records
            .iter()
            .find(|entry| entry.context.contains_key("envelope_decode"))
            .unwrap();
        assert_eq!(record.level, Some(Level::Error));
        assert_eq!(record.context["command"], "config.login");
        assert_eq!(record.context["executable"], "cli");
        assert_eq!(record.context["exception_type"], "AttributeError");
        assert_eq!(
            record.context["trace_id"],
            "0123456789abcdef0123456789abcdef"
        );
        assert_eq!(record.context["stderr_bytes"], fact.stderr_bytes);
        let persisted = std::fs::read_to_string(snapshot.paths.unwrap().current).unwrap();
        for text in [
            persisted,
            serde_json::to_string(&snapshot.events).unwrap(),
            format!("{records:?}"),
        ] {
            assert!(
                !text.contains("CANARY"),
                "private helper output reached diagnostics"
            );
            assert!(text.contains("AttributeError"));
        }
        let malformed = children
            .read(
                identity,
                powershell("[Console]::Error.Write('PRIVATE-MALFORMED-CANARY'); exit 1"),
            )
            .unwrap();
        let snapshot = diagnostics.snapshot(0);
        let fact = snapshot
            .events
            .iter()
            .rev()
            .find_map(|event| event.helper_result.as_ref())
            .unwrap();
        assert_eq!(fact.envelope_decode, HelperDecode::Malformed);
        assert_eq!(fact.stderr_bytes, malformed.stderr.len() as u64);
        assert!(fact.code.is_none() && fact.raised_at.is_none());
        let success = serde_json::json!({"schema_version":"2","command":"config.login","status":"success","result":{"private":"PRIVATE-RESULT-CANARY"}});
        children
            .read(
                identity,
                powershell(&format!("[Console]::Out.Write('{success}')")),
            )
            .unwrap();
        let records = HostEvents::default().poll(&diagnostics);
        assert_eq!(
            records
                .iter()
                .rev()
                .find(|record| record
                    .context
                    .get("envelope_decode")
                    .is_some_and(|v| v == "success"))
                .unwrap()
                .level,
            Some(Level::Debug)
        );
        assert!(!format!("{records:?}").contains("CANARY"));
        children.stop().unwrap();
        let process_count = diagnostics.snapshot(0).processes.len();
        let error = children
            .read(identity, powershell("throw 'PRIVATE-UNREACHED-CANARY'"))
            .err()
            .unwrap();
        assert_eq!(error.code, ErrorCode::SessionUnavailable);
        let snapshot = diagnostics.snapshot(0);
        assert_eq!(snapshot.processes.len(), process_count);
        let event = snapshot
            .events
            .iter()
            .rev()
            .find(|event| event.helper_result.is_some())
            .unwrap();
        assert!(event.process.is_none());
        assert_eq!(
            event.failure.as_ref().unwrap().code,
            ErrorCode::SessionUnavailable
        );
        assert_eq!(
            event.helper_result.as_ref().unwrap().command,
            "config.login"
        );
        let records = HostEvents::default().poll(&diagnostics);
        let record = records
            .iter()
            .rev()
            .find(|record| {
                record
                    .context
                    .get("command")
                    .is_some_and(|value| value == "config.login")
            })
            .unwrap();
        assert_eq!(record.context["reason_code"], "session_unavailable");
        assert_eq!(record.context["envelope_decode"], "unavailable");
        delivered(&diagnostics);
        let persisted =
            std::fs::read_to_string(diagnostics.snapshot(0).paths.unwrap().current).unwrap();
        assert!(!persisted.contains("CANARY"));
        std::fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn agent_startup_durations_are_visible_and_project_as_closed_scalars() {
        let diagnostics = Diagnostics::default();
        diagnostics.service(
            None,
            cadrumo_application::diagnostics::service::ServiceFact::AgentStartupTiming {
                generation: 2,
                command_ms: 4,
                spawn_ms: 350,
                queue_ms: 3,
                creation_lock_ms: 120,
                create_ms: 180,
                contain_ms: 45,
                person_ms: 2400,
            },
        );
        let entries = HostEvents::default().poll(&diagnostics);
        assert_eq!(entries.len(), 1);
        assert_eq!(
            entries[0].message,
            "agent_startup_timing: command 4 ms, process launch 350 ms (queue 3 ms, creation lock 120 ms, create 180 ms, contain 45 ms), person session 2400 ms"
        );
        assert_eq!(entries[0].context["service_command_ms"], 4);
        assert_eq!(entries[0].context["service_spawn_ms"], 350);
        assert_eq!(entries[0].context["service_queue_ms"], 3);
        assert_eq!(entries[0].context["service_creation_lock_ms"], 120);
        assert_eq!(entries[0].context["service_create_ms"], 180);
        assert_eq!(entries[0].context["service_contain_ms"], 45);
        assert_eq!(entries[0].context["service_person_ms"], 2400);
    }

    #[test]
    fn agent_admission_duration_is_visible_and_projects_as_closed_scalars() {
        let diagnostics = Diagnostics::default();
        for (admitted, elapsed_ms) in [(true, 1310), (false, 20_000)] {
            diagnostics.service(
                None,
                cadrumo_application::diagnostics::service::ServiceFact::AgentAdmissionTiming {
                    generation: 3,
                    admitted,
                    elapsed_ms,
                },
            );
        }
        let entries = HostEvents::default().poll(&diagnostics);
        assert_eq!(entries.len(), 2);
        assert_eq!(
            entries[0].message,
            "agent_admission_timing: admitted in 1310 ms"
        );
        assert_eq!(entries[0].level, Some(Level::Debug));
        assert_eq!(entries[1].level, Some(Level::Debug));
        assert_eq!(entries[0].context["service_admitted"], true);
        assert_eq!(entries[0].context["service_elapsed_ms"], 1310);
        assert_eq!(
            entries[1].message,
            "agent_admission_timing: refused after 20000 ms"
        );
        assert_eq!(entries[1].context["service_admitted"], false);
    }

    #[test]
    fn setup_admission_read_times_are_visible_and_project_as_closed_scalars() {
        use cadrumo_application::diagnostics::service::{
            AdmissionRead, AdmissionReadOutcome, ServiceFact,
        };
        let diagnostics = Diagnostics::default();
        diagnostics.service(
            None,
            ServiceFact::SetupAdmissionRead {
                read: AdmissionRead::LocalModels,
                outcome: AdmissionReadOutcome::Unanswered,
                elapsed_ms: 21_000,
            },
        );
        let entries = HostEvents::default().poll(&diagnostics);
        assert_eq!(entries.len(), 1);
        assert_eq!(
            entries[0].message,
            "setup_admission_read: local_models read unanswered in 21000 ms"
        );
        assert_eq!(entries[0].level, Some(Level::Debug));
        assert_eq!(entries[0].context["service_read"], "local_models");
        assert_eq!(entries[0].context["service_outcome"], "unanswered");
        assert_eq!(entries[0].context["service_elapsed_ms"], 21_000);
    }

    #[test]
    fn an_operation_settle_is_visible_with_its_wake_and_times_as_closed_scalars() {
        use cadrumo_application::diagnostics::service::{
            OperationRef, ServiceFact, SettleEnd, SettleWake,
        };
        let operation = "0123456789abcdef".repeat(4);
        let diagnostics = Diagnostics::default();
        diagnostics.service(
            None,
            ServiceFact::OperationSettle {
                operation: OperationRef::parse(&operation),
                end: SettleEnd::Settled,
                wake: SettleWake::Recheck,
                observes: 4,
                cues: 1,
                observe_ms: 120,
                outcome_ms: 35,
                elapsed_ms: 2_400,
            },
        );
        let entries = HostEvents::default().poll(&diagnostics);
        assert_eq!(entries.len(), 1);
        assert_eq!(
            entries[0].message,
            format!(
                "operation_settle: settled in 2400 ms, 4 observes (1 cued, last woken by recheck) 120 ms, outcome read 35 ms, operation {operation}"
            )
        );
        assert_eq!(entries[0].context["service_operation"], operation.as_str());
        assert_eq!(entries[0].level, Some(Level::Debug));
        assert_eq!(entries[0].context["service_end"], "settled");
        assert_eq!(entries[0].context["service_wake"], "recheck");
        assert_eq!(entries[0].context["service_observes"], 4);
        assert_eq!(entries[0].context["service_observe_ms"], 120);
        assert_eq!(entries[0].context["service_outcome_ms"], 35);
        assert_eq!(entries[0].context["service_elapsed_ms"], 2_400);
    }

    #[test]
    fn a_stored_sign_in_presentation_is_visible_with_its_cause_and_outcome() {
        use cadrumo_application::diagnostics::service::{
            PersonRestoreCause, PersonRestoreOutcome, ServiceFact,
        };
        let diagnostics = Diagnostics::default();
        diagnostics.service(
            None,
            ServiceFact::PersonRestore {
                cause: PersonRestoreCause::HeldSessionEnded,
                outcome: PersonRestoreOutcome::Refused,
            },
        );
        let entries = HostEvents::default().poll(&diagnostics);
        assert_eq!(entries.len(), 1);
        assert_eq!(
            entries[0].message,
            "person_restore: held_session_ended -> refused"
        );
        assert_eq!(entries[0].level, Some(Level::Info));
        assert_eq!(entries[0].context["service_cause"], "held_session_ended");
        assert_eq!(entries[0].context["service_outcome"], "refused");
    }

    #[test]
    fn helper_phase_durations_project_as_closed_scalars_without_child_output() {
        let diagnostics = Diagnostics::default();
        let id = diagnostics.start(4242, ProcessRole::SignIn);
        diagnostics.capture(id, Stream::Stdout, b"private-helper-output-canary");
        diagnostics.finish(id, Some(7), ProcessPhase::Exited);
        diagnostics.helper_timing(
            Some(id),
            HelperTiming {
                helper_kind: HelperKind::Mutation,
                outcome: HelperOutcome::Completed,
                admission_wait_ms: 250,
                spawn_ms: Some(20),
                execution_ms: Some(900),
                cleanup_ms: Some(1),
                output_join_ms: Some(2),
                total_ms: 1180,
            },
        );
        diagnostics.helper_timing(
            None,
            HelperTiming {
                helper_kind: HelperKind::Read,
                outcome: HelperOutcome::AdmissionRefused,
                admission_wait_ms: 30000,
                spawn_ms: None,
                execution_ms: None,
                cleanup_ms: None,
                output_join_ms: None,
                total_ms: 30001,
            },
        );
        let mut host = HostEvents::default();
        let entries = host.poll(&diagnostics);
        let completed = &entries[2];
        assert!(
            completed
                .message
                .starts_with("helper_timing: sign_in pid 4242")
        );
        assert_eq!(completed.context["helper_kind"], "mutation");
        assert_eq!(completed.context["outcome"], "completed");
        assert_eq!(completed.context["process_ref"], id);
        assert_eq!(completed.context["exit_code"], 7);
        assert_eq!(completed.context["admission_wait_ms"], 250);
        assert_eq!(completed.context["spawn_ms"], 20);
        assert_eq!(completed.context["execution_ms"], 900);
        assert_eq!(completed.context["cleanup_ms"], 1);
        assert_eq!(completed.context["output_join_ms"], 2);
        assert_eq!(completed.context["total_ms"], 1180);
        let refused = &entries[3];
        assert_eq!(refused.context["outcome"], "admission_refused");
        assert!(refused.context["spawn_ms"].is_null());
        assert!(!refused.context.contains_key("process_ref"));
        assert_eq!(refused.context["requested_role"], "sign_in");
        assert!(host.poll(&diagnostics).is_empty());
        for entry in entries {
            assert!(!format!("{entry:?}").contains("private-helper-output-canary"));
            assert!(entry.context.len() <= 32);
            assert!(
                entry
                    .context
                    .values()
                    .all(|value| !value.is_array() && !value.is_object())
            );
        }
    }

    #[test]
    fn utc_text_matches_known_instants() {
        assert_eq!(utc(0), "1970-01-01T00:00:00.000Z");
        assert_eq!(utc(951_782_400_000), "2000-02-29T00:00:00.000Z");
        assert_eq!(utc(1_791_117_001_042), "2026-10-04T12:30:01.042Z");
        assert_eq!(utc(4_107_542_399_999), "2100-02-28T23:59:59.999Z");
    }

    #[test]
    fn events_become_records_once_and_captured_output_never_does() {
        let diagnostics = Diagnostics::default();
        let mut host = HostEvents::default();
        diagnostics.event(EventKind::HostStarted, None, None);
        let id = diagnostics.start(4242, ProcessRole::Repl);
        diagnostics.capture(id, Stream::Terminal, b"PTY-PAYLOAD-7f3a");
        diagnostics.capture(id, Stream::Stdout, b"STDOUT-PAYLOAD-7f3a");
        let first = host.poll(&diagnostics);
        assert_eq!(
            first.iter().map(|e| e.message.as_str()).collect::<Vec<_>>(),
            ["host_started", "child_started: repl pid 4242"]
        );
        assert!(host.poll(&diagnostics).is_empty());
        diagnostics.finish(id, Some(3), ProcessPhase::Exited);
        diagnostics.failure(ApplicationError::new(
            ErrorCode::SpawnFailed,
            Operation::Terminal,
        ));
        let second = host.poll(&diagnostics);
        assert_eq!(second.len(), 2);
        assert_eq!(
            second[0].message,
            "child_exited: repl pid 4242, exit code 3: child_failed during launch: The child process exited unsuccessfully"
        );
        assert_eq!(second[0].level, Some(Level::Error));
        assert_eq!(
            second[0].process,
            Some(ProcessRef {
                role: "repl".to_owned(),
                pid: 4242
            })
        );
        assert_eq!(
            second[1].message,
            "failure: spawn_failed during terminal: The child process could not be started"
        );
        assert_eq!(second[1].level, Some(Level::Error));
        for entry in first.iter().chain(&second) {
            assert_eq!(entry.source, SOURCE);
            assert!(entry.timestamp_ms.is_some() && entry.timestamp.ends_with('Z'));
            assert!(!format!("{entry:?}").contains("7f3a"));
        }
    }

    #[test]
    fn full_diagnostics_ring_yields_only_new_events() {
        let diagnostics = Diagnostics::default();
        let mut host = HostEvents::default();
        for pid in 0..600 {
            diagnostics.start(pid, ProcessRole::Cli);
        }
        let records = host.poll(&diagnostics);
        assert_eq!(records.len(), 513);
        assert_eq!(records[0].level, Some(Level::Warning));
        assert!(records[0].context["dropped_records"].as_u64().unwrap() > 0);
        diagnostics.start(9_999, ProcessRole::Cli);
        let fresh = host.poll(&diagnostics);
        assert_eq!(fresh.len(), 1);
        assert_eq!(fresh[0].message, "child_started: cli pid 9999");
    }

    #[test]
    fn stage_outcomes_and_safe_failure_fields_reach_the_view() {
        use cadrumo_application::diagnostics::{HostOutcome, HostStage};
        let diagnostics = Diagnostics::new(DiagnosticSource::Manager);
        diagnostics.host_outcome(HostStage::Manager, HostOutcome::AlreadyRunning);
        diagnostics.spawn_failure(
            ProcessRole::Repl,
            ApplicationError::new(ErrorCode::SpawnFailed, Operation::Terminal)
                .caused_by(std::io::Error::from_raw_os_error(2)),
        );
        let mut host = HostEvents::default();
        let records = host.poll(&diagnostics);
        assert_eq!(records[0].source, "manager");
        assert_eq!(records[0].context["stage"], "manager");
        assert_eq!(records[0].context["outcome"], "already_running");
        assert_eq!(records[1].context["requested_role"], "repl");
        assert_eq!(records[1].context["reason_code"], "spawn_failed");
        assert_eq!(records[1].context["os_code"], 2);
        assert_eq!(records[1].process.as_ref().unwrap().role, "manager");
        assert!(host.poll(&diagnostics).is_empty());
        for _ in 0..600 {
            diagnostics.host_outcome(HostStage::Manager, HostOutcome::AlreadyRunning);
        }
        let records = host.poll(&diagnostics);
        assert_eq!(records.len(), 513);
        assert_eq!(records[0].level, Some(Level::Warning));
        assert!(records[0].context["dropped_records"].as_u64().unwrap() > 0);
        diagnostics.host_outcome(HostStage::Manager, HostOutcome::AlreadyRunning);
        assert_eq!(host.poll(&diagnostics).len(), 1);
    }

    #[test]
    fn webview_failure_context_keeps_numeric_telemetry_and_host_attribution() {
        use cadrumo_application::diagnostics::webview::{
            MonitorOperation, ReadFailures, WebviewFailure, WebviewIdentity,
        };
        let diagnostics = Diagnostics::default();
        diagnostics.webview_failure(WebviewFailure::process(
            WebviewIdentity::Main,
            Some(2),
            Some(1),
            Some(259),
            ReadFailures::default(),
        ));
        diagnostics.webview_failure(WebviewFailure::process(
            WebviewIdentity::Main,
            Some(104),
            Some(-9),
            None,
            ReadFailures {
                exit_code_hresult: Some(-2_147_467_259),
                ..ReadFailures::default()
            },
        ));
        diagnostics.webview_failure(WebviewFailure::MonitorUnavailable {
            webview: WebviewIdentity::Startup,
            operation: MonitorOperation::Register,
            hresult: Some(-2_147_467_259),
        });
        diagnostics.webview_failure(WebviewFailure::process(
            WebviewIdentity::Startup,
            Some(0),
            Some(0),
            Some(-2_147_483_645),
            ReadFailures::default(),
        ));
        let mut host = HostEvents::default();
        let entries = host.poll(&diagnostics);
        assert_eq!(
            entries[0].context["webview_process_kind"],
            "render_process_unresponsive"
        );
        assert_eq!(entries[0].context["webview_exit_code"], 259);
        assert_eq!(entries[0].context["webview_identity"], "main");
        assert!(entries[0].message.contains("exit code 259 (0x00000103)"));
        assert!(!entries[0].context.contains_key("exit_code"));
        assert_eq!(entries[1].context["webview_process_kind"], "unrecognized");
        assert_eq!(entries[1].context["webview_process_kind_code"], 104);
        assert_eq!(entries[1].context["webview_reason_code"], -9);
        assert!(
            entries[1].message.contains(
                "kind unrecognized (104), reason unrecognized (-9), exit code unavailable"
            )
        );
        assert_eq!(
            entries[1].context["webview_exit_code_hresult"],
            -2_147_467_259_i32
        );
        assert_eq!(entries[2].context["webview_monitor_operation"], "register");
        assert_eq!(entries[2].context["webview_hresult"], -2_147_467_259_i32);
        assert_eq!(entries[2].context["webview_identity"], "startup");
        assert_eq!(entries[3].context["webview_identity"], "startup");
        assert!(entries[3].message.contains("webview startup, kind browser_process_exited (0), reason unexpected (0), exit code -2147483645 (0x80000003)"));
        assert!(host.poll(&diagnostics).is_empty());
        for entry in entries {
            assert_eq!(entry.level, Some(Level::Error));
            assert_eq!(entry.context["stage"], "window");
            assert_eq!(entry.process.as_ref().unwrap().pid, std::process::id());
            assert_eq!(entry.process.as_ref().unwrap().role, "desktop");
            assert!(entry.context.len() <= 32);
            assert!(
                entry
                    .context
                    .values()
                    .all(|value| !value.is_array() && !value.is_object())
            );
        }
    }
}
