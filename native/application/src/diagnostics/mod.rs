#[cfg(any(test, feature = "diagnostics-test-support"))]
pub mod delivery_wait;
pub mod desktop;
mod dispatch;
pub mod helper;
pub mod lifecycle;
pub mod logging;
pub mod panic;
pub mod service;
pub mod webview;

use crate::{
    diagnostics::{
        helper::{HelperResult, HelperTiming},
        lifecycle::LifecycleFact,
        logging::{LogFile, LogPaths},
        panic::PanicFact,
        service::ServiceFact,
        webview::WebviewFailure,
    },
    error::application::{ApplicationError, ErrorCode, Operation, Result},
    process::status::{
        OutputChunk, ProcessPhase, ProcessRole, ProcessStatus, Stream, Tracker, timestamp_ms,
    },
};
use serde::{Deserialize, Serialize};
use std::{
    collections::VecDeque,
    path::{Path, PathBuf},
    sync::{Arc, Mutex, MutexGuard, OnceLock, TryLockError, mpsc},
    time::{Duration, Instant},
};

/// How long one wait for the writer's answer lasts before its progress is looked at.
const DRAIN_SLICE: Duration = Duration::from_secs(1);
/// How long a process-ending path waits for a writer that completes nothing and enters no
/// stage. Windows ends the process on its own after a session end or a console close, but
/// nothing does after Ctrl+C or an expired close deadline, so a hung writer must not hold
/// those endings without bound.
const ENDING_STALL: Duration = Duration::from_secs(5);

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum EventKind {
    HostStarted,
    StageStarted,
    StageCompleted,
    HeadlessSelected,
    GuiSelected,
    ChildStarted,
    ChildExited,
    ChildTerminated,
    HelperTiming,
    HelperResult,
    ServiceEvent,
    DesktopDiagnostic,
    Failure,
    HostStopped,
    WindowCloseRequested,
    HostExitRequested,
    Panic,
}
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum DiagnosticSource {
    #[default]
    Desktop,
    Manager,
    Installer,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum HostStage {
    Admission,
    Environment,
    Manager,
    Window,
    Shutdown,
    JobEscape,
    Instance,
    Storage,
    Package,
    Session,
    Supervision,
    Agent,
}
/// The way the host's process came to end, named in words on its final records.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ExitPath {
    /// The person closed the workspace window.
    WindowClosed,
    /// The person closed the startup window before the workspace opened.
    StartupClosed,
    /// The runtime's supervision stayed lost past its bound.
    SupervisionLost,
    /// A background task of the window panicked.
    TaskPanicked,
    /// The window failed in a way it cannot go on from.
    WindowFailed,
    /// Closing the runtime's clients or its supervision failed.
    CloseFailed,
    /// The operating system ended the session or shut down.
    SessionEnding,
    /// The console the host was attached to asked it to stop.
    ConsoleControl,
    /// A termination signal asked the host to stop.
    TerminationSignal,
    /// A close a termination signal began did not finish within its bound.
    CloseDeadlineExpired,
    /// The host's own run panicked.
    Panic,
    /// The host's run returned without failing.
    Returned,
    /// The host's run returned a failure.
    Failed,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum HostOutcome {
    Ready,
    AlreadyRunning,
    Dispatched,
    SkippedUnmanaged,
    Unavailable,
}
#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Event {
    pub sequence: u64,
    pub source: DiagnosticSource,
    pub timestamp_ms: u64,
    pub host_pid: u32,
    pub kind: EventKind,
    pub process: Option<u64>,
    /// The terminal session a terminal failure concerns; omitted otherwise.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub terminal_session: Option<u64>,
    pub failure: Option<ApplicationError>,
    pub status: Option<ProcessStatus>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub stage: Option<HostStage>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub role: Option<ProcessRole>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub outcome: Option<HostOutcome>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub host_exit_code: Option<i32>,
    /// The way the host is ending, on its exit request and its final record.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub exit_path: Option<ExitPath>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub lifecycle: Option<LifecycleFact>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub webview_failure: Option<WebviewFailure>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub helper_timing: Option<HelperTiming>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub helper_result: Option<HelperResult>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub service: Option<ServiceFact>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub panic: Option<PanicFact>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub desktop_diagnostic: Option<desktop::DesktopDiagnostic>,
}
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Snapshot {
    pub paths: Option<LogPaths>,
    pub log_failure: Option<ApplicationError>,
    pub events: Vec<Event>,
    pub processes: Vec<ProcessStatus>,
    pub output: Vec<OutputChunk>,
    pub dropped_bytes: u64,
}
#[derive(Default)]
struct State {
    first_event_ms: Option<u64>,
    file: Option<LogFile>,
    log_failure: Option<ApplicationError>,
    events: VecDeque<Event>,
    tracker: Tracker,
    next_event: u64,
}
struct Replay {
    current: PathBuf,
    through: u64,
}
#[derive(Default)]
struct Context {
    terminal_session: Option<u64>,
    stage: Option<HostStage>,
    role: Option<ProcessRole>,
    outcome: Option<HostOutcome>,
    host_exit_code: Option<i32>,
    exit_path: Option<ExitPath>,
    lifecycle: Option<LifecycleFact>,
    webview_failure: Option<WebviewFailure>,
    helper_timing: Option<HelperTiming>,
    helper_result: Option<HelperResult>,
    service: Option<ServiceFact>,
    desktop_diagnostic: Option<desktop::DesktopDiagnostic>,
}
type RecordedObserver = Arc<Mutex<Option<Arc<dyn Fn() + Send + Sync>>>>;

#[derive(Default)]
pub struct Diagnostics {
    state: Arc<Mutex<State>>,
    source: DiagnosticSource,
    writer: OnceLock<dispatch::LogWriter>,
    recorded: RecordedObserver,
    notifications: OnceLock<mpsc::SyncSender<()>>,
    exit_requested: std::sync::atomic::AtomicBool,
    stopped: std::sync::atomic::AtomicBool,
    exit_path: Mutex<Option<ExitPath>>,
}
impl Diagnostics {
    /// Schedules a coalesced `notify` outside event recording and its locks,
    /// in place of any earlier one. A reader of
    /// [`Diagnostics::snapshot`] learns of events without polling.
    pub fn on_recorded(&self, notify: Arc<dyn Fn() + Send + Sync>) {
        *self.recorded.lock().unwrap_or_else(|e| e.into_inner()) = Some(notify);
        self.notifications.get_or_init(|| {
            let (sender, receiver) = mpsc::sync_channel(1);
            let recorded = self.recorded.clone();
            let _ = std::thread::Builder::new()
                .name("diagnostic-notify".into())
                .spawn(move || {
                    for () in receiver {
                        let notify = recorded.lock().unwrap_or_else(|e| e.into_inner()).clone();
                        if let Some(notify) = notify {
                            let _ =
                                std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| notify()));
                        }
                    }
                });
            sender
        });
    }
    /// The first event of this process, retained even after the event ring wraps.
    pub fn started_ms(&self) -> u64 {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .first_event_ms
            .unwrap_or_else(timestamp_ms)
    }
    pub fn new(source: DiagnosticSource) -> Self {
        let mut diagnostics = Self::default();
        diagnostics.source = source;
        diagnostics
    }
    pub fn configure(&self, directory: &Path, max_bytes: u64, backups: u32) -> Result<()> {
        let file = LogFile::new(directory, max_bytes, backups)?;
        self.configure_log(file)
    }
    pub fn configure_file(&self, current: &Path, max_bytes: u64, backups: u32) -> Result<()> {
        self.configure_log(LogFile::for_file(current, max_bytes, backups)?)
    }
    fn configure_log(&self, file: LogFile) -> Result<()> {
        let mut state = self.state.lock().map_err(|_| poisoned())?;
        let writer = self
            .writer
            .get_or_init(|| dispatch::LogWriter::new(self.state.clone()));
        if !writer.configure(file, state.events.iter().cloned().collect()) {
            state.log_failure = Some(dispatch::unavailable());
        }
        Ok(())
    }

    /// Attempt delivery within a caller-supplied shutdown or test bound.
    pub fn flush_logs(&self, timeout: Duration) -> bool {
        self.writer.get().is_none_or(|writer| writer.flush(timeout))
    }

    /// Waits until the writer has delivered everything recorded before the call, for as
    /// long as it keeps working: a writer on a busy machine is slow, not wrong. Returns
    /// false only once it has completed nothing and entered no stage for `stall`.
    pub fn drain_logs(&self, stall: Duration) -> bool {
        let mut seen = self.log_delivery_status();
        let mut moved = Instant::now();
        while !self.flush_logs(DRAIN_SLICE.min(stall)) {
            let now = self.log_delivery_status();
            if now.completed != seen.completed
                || now.stage != seen.stage
                || now.stage_micros < seen.stage_micros
            {
                moved = Instant::now();
            }
            if moved.elapsed() >= stall {
                return false;
            }
            seen = now;
        }
        true
    }

    /// Delivery health is independent of file and event-ring locks.
    pub fn log_delivery_status(&self) -> dispatch::DeliveryStatus {
        self.writer
            .get()
            .map_or_else(dispatch::DeliveryStatus::default, |writer| writer.status())
    }
    pub fn event(&self, kind: EventKind, process: Option<u64>, failure: Option<ApplicationError>) {
        self.record(kind, process, failure, Context::default());
    }
    fn record(
        &self,
        kind: EventKind,
        process: Option<u64>,
        failure: Option<ApplicationError>,
        context: Context,
    ) {
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        state.next_event += 1;
        let status =
            process.and_then(|id| state.tracker.processes.iter().find(|p| p.id == id).cloned());
        if let Some(error) = &failure
            && error.code == ErrorCode::LogUnavailable
        {
            state.log_failure = Some(error.clone());
        }
        let event = Event {
            sequence: state.next_event,
            source: self.source,
            timestamp_ms: timestamp_ms(),
            host_pid: std::process::id(),
            kind,
            process,
            terminal_session: context.terminal_session,
            failure,
            role: context
                .role
                .or_else(|| status.as_ref().map(|status| status.role)),
            status,
            stage: context.stage,
            outcome: context.outcome,
            host_exit_code: context.host_exit_code,
            exit_path: context.exit_path,
            lifecycle: context.lifecycle,
            webview_failure: context.webview_failure,
            helper_timing: context.helper_timing,
            helper_result: context.helper_result,
            service: context.service,
            panic: None,
            desktop_diagnostic: context.desktop_diagnostic,
        };
        state.first_event_ms.get_or_insert(event.timestamp_ms);
        if let Some(writer) = self.writer.get()
            && !writer.append(event.clone())
        {
            state.log_failure = Some(dispatch::unavailable());
        }
        if state.events.len() == 512 {
            state.events.pop_front();
        }
        state.events.push_back(event);
        drop(state);
        if let Some(notify) = self.notifications.get() {
            let _ = notify.try_send(());
        }
    }
    /// Record a panic without waiting for locks, file I/O or a blocked stderr.
    pub fn panicked(&self, fact: PanicFact) {
        let mut event = Event {
            sequence: 0,
            source: self.source,
            timestamp_ms: timestamp_ms(),
            host_pid: std::process::id(),
            kind: EventKind::Panic,
            process: None,
            terminal_session: None,
            failure: None,
            status: None,
            stage: None,
            role: None,
            outcome: None,
            host_exit_code: None,
            exit_path: None,
            lifecycle: None,
            webview_failure: None,
            helper_timing: None,
            helper_result: None,
            service: None,
            panic: Some(fact),
            desktop_diagnostic: None,
        };
        if let Some(mut state) = try_guard(&self.state) {
            state.next_event += 1;
            event.sequence = state.next_event;
            state.first_event_ms.get_or_insert(event.timestamp_ms);
            if state.events.len() == 512 {
                state.events.pop_front();
            }
            state.events.push_back(event.clone());
        }
        if let Some(writer) = self.writer.get() {
            writer.append(event);
        }
    }
    /// A panic that a boundary contained; the hook has already recorded where it
    /// was raised, this records which operation it ended.
    pub fn contained_panic(&self, stage: Option<HostStage>, operation: Operation) {
        self.record(
            EventKind::Failure,
            None,
            Some(ApplicationError::new(ErrorCode::Panic, operation)),
            Context {
                stage,
                ..Context::default()
            },
        );
    }
    pub fn helper_result(
        &self,
        process: Option<u64>,
        fact: HelperResult,
        failure: Option<ApplicationError>,
    ) {
        // Count privately captured output without retaining any of its bytes.
        {
            let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(status) = state
                .tracker
                .processes
                .iter_mut()
                .find(|p| Some(p.id) == process)
            {
                status.stdout_bytes = fact.stdout_bytes;
                status.stderr_bytes = fact.stderr_bytes;
            }
        }
        self.record(
            EventKind::HelperResult,
            process,
            failure,
            Context {
                role: Some(ProcessRole::SignIn),
                helper_result: Some(fact),
                ..Context::default()
            },
        );
    }
    pub fn helper_timing(&self, process: Option<u64>, fact: HelperTiming) {
        self.record(
            EventKind::HelperTiming,
            process,
            None,
            Context {
                role: Some(ProcessRole::SignIn),
                helper_timing: Some(fact),
                ..Context::default()
            },
        );
    }
    pub fn service(&self, process: Option<u64>, fact: ServiceFact) {
        self.record(
            EventKind::ServiceEvent,
            process,
            None,
            Context {
                service: Some(fact),
                ..Context::default()
            },
        );
    }
    pub fn failure(&self, error: ApplicationError) {
        self.event(EventKind::Failure, None, Some(error));
    }
    pub fn failure_for(&self, process: u64, error: ApplicationError) {
        self.event(EventKind::Failure, Some(process), Some(error));
    }
    pub fn failure_for_terminal(&self, process: u64, session: u64, error: ApplicationError) {
        self.record(
            EventKind::Failure,
            Some(process),
            Some(error),
            Context {
                terminal_session: Some(session),
                ..Context::default()
            },
        );
    }
    pub fn spawn_failure(&self, role: ProcessRole, error: ApplicationError) {
        self.record(
            EventKind::Failure,
            None,
            Some(error),
            Context {
                role: Some(role),
                ..Context::default()
            },
        );
    }
    pub fn host_event(&self, kind: EventKind, stage: HostStage) {
        self.record(
            kind,
            None,
            None,
            Context {
                stage: Some(stage),
                ..Context::default()
            },
        );
    }
    pub fn host_outcome(&self, stage: HostStage, outcome: HostOutcome) {
        self.record(
            EventKind::StageCompleted,
            None,
            None,
            Context {
                stage: Some(stage),
                outcome: Some(outcome),
                ..Context::default()
            },
        );
    }
    pub fn host_failure(&self, stage: HostStage, error: ApplicationError) {
        self.record(
            EventKind::Failure,
            None,
            Some(error),
            Context {
                stage: Some(stage),
                ..Context::default()
            },
        );
    }
    /// Names the way the host is ending. The first path named stands: what follows
    /// it is that path's own close.
    pub fn exit_by(&self, path: ExitPath) {
        self.exit_path
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get_or_insert(path);
    }
    fn named_exit(&self) -> Option<ExitPath> {
        *self.exit_path.lock().unwrap_or_else(|e| e.into_inner())
    }
    /// Records that the host was asked to exit, once, whichever quit path asked first.
    /// Returns whether this call recorded it.
    pub fn host_exit_requested(&self) -> bool {
        if self
            .exit_requested
            .swap(true, std::sync::atomic::Ordering::SeqCst)
        {
            return false;
        }
        self.record(
            EventKind::HostExitRequested,
            None,
            None,
            Context {
                stage: Some(HostStage::Shutdown),
                exit_path: self.named_exit(),
                ..Context::default()
            },
        );
        true
    }
    /// Records the host's final outcome, once: the first path to reach it (a platform
    /// exit hook or the return path) owns the recorded code. The record names the
    /// path the host is ending by: the one named first, else how the run returned.
    pub fn host_stopped(&self, code: i32) {
        if self.stopped.swap(true, std::sync::atomic::Ordering::SeqCst) {
            return;
        }
        let path = self.named_exit().unwrap_or(if code == 0 {
            ExitPath::Returned
        } else {
            ExitPath::Failed
        });
        self.record(
            EventKind::HostStopped,
            None,
            None,
            Context {
                stage: Some(HostStage::Shutdown),
                host_exit_code: Some(code),
                exit_path: Some(path),
                ..Context::default()
            },
        );
    }
    /// Records the host's final outcome by `path` and drains the log at once, for a
    /// path the process may not return from: the platform can end it before the
    /// host's own close finishes.
    ///
    /// The process ends as soon as this returns, so returning before the record is
    /// delivered can only lose it. The wait therefore lasts as long as the writer keeps
    /// working, and ends early only for a writer that looks hung.
    pub fn host_ending(&self, path: ExitPath, code: i32) {
        self.exit_by(path);
        self.host_stopped(code);
        let _ = self.drain_logs(ENDING_STALL);
    }
    pub fn desktop_diagnostic(&self, fact: desktop::DesktopDiagnostic) {
        self.record(
            EventKind::DesktopDiagnostic,
            None,
            None,
            Context {
                stage: Some(HostStage::Window),
                desktop_diagnostic: Some(fact),
                ..Context::default()
            },
        );
    }
    pub fn webview_failure(&self, fact: WebviewFailure) {
        let code = match fact {
            WebviewFailure::ProcessFailed { .. } => ErrorCode::WebviewProcessFailed,
            WebviewFailure::MonitorUnavailable { .. } => ErrorCode::WebviewMonitorUnavailable,
        };
        self.record(
            EventKind::Failure,
            None,
            Some(ApplicationError::new(code, Operation::Webview)),
            Context {
                stage: Some(HostStage::Window),
                webview_failure: Some(fact),
                ..Context::default()
            },
        );
    }
    pub fn lifecycle(
        &self,
        kind: EventKind,
        stage: HostStage,
        fact: LifecycleFact,
        failure: Option<ApplicationError>,
    ) {
        self.record(
            kind,
            None,
            failure,
            Context {
                stage: Some(stage),
                lifecycle: Some(fact),
                ..Context::default()
            },
        );
    }
    pub fn start(&self, pid: u32, role: ProcessRole) -> u64 {
        let id = self
            .state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .tracker
            .start(pid, role);
        self.event(EventKind::ChildStarted, Some(id), None);
        id
    }
    pub fn finish(&self, id: u64, code: Option<i32>, phase: ProcessPhase) {
        self.finish_child(id, code, phase, false);
    }
    /// Helpers report their decoded envelope after output collection. A nonzero
    /// exit alone cannot distinguish a routine refusal from a broken child.
    pub fn finish_helper(&self, id: u64, code: Option<i32>, phase: ProcessPhase) {
        self.finish_child(id, code, phase, true);
    }
    fn finish_child(&self, id: u64, code: Option<i32>, phase: ProcessPhase, helper: bool) {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .tracker
            .finish(id, code, phase);
        self.event(
            if phase == ProcessPhase::Terminated {
                EventKind::ChildTerminated
            } else {
                EventKind::ChildExited
            },
            Some(id),
            if phase == ProcessPhase::Failed
                || (!helper && phase == ProcessPhase::Exited && code != Some(0))
            {
                Some(ApplicationError::new(
                    ErrorCode::ChildFailed,
                    Operation::Launch,
                ))
            } else {
                None
            },
        );
    }
    /// Record byte totals only; terminal contents never enter diagnostic capture.
    pub fn count(&self, id: u64, stream: Stream, bytes: usize) {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .tracker
            .count(id, stream, bytes);
    }
    pub fn capture(&self, id: u64, stream: Stream, bytes: &[u8]) {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .tracker
            .capture(id, stream, bytes);
    }
    pub fn snapshot(&self, after: u64) -> Snapshot {
        let state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        Snapshot {
            paths: state.file.as_ref().map(|f| f.paths.clone()),
            log_failure: state.log_failure.clone(),
            events: state.events.iter().cloned().collect(),
            processes: state.tracker.processes.iter().cloned().collect(),
            output: state
                .tracker
                .output
                .iter()
                .filter(|o| o.sequence > after)
                .cloned()
                .collect(),
            dropped_bytes: state.tracker.dropped_bytes,
        }
    }
}
impl Drop for Diagnostics {
    fn drop(&mut self) {
        // Healthy pending diagnostics get a final opportunity; blocked I/O is detached.
        self.flush_logs(Duration::from_millis(100));
    }
}

/// A guard only when it is free now; a poisoned lock still yields its data.
fn try_guard<T>(lock: &Mutex<T>) -> Option<MutexGuard<'_, T>> {
    match lock.try_lock() {
        Ok(guard) => Some(guard),
        Err(TryLockError::Poisoned(poisoned)) => Some(poisoned.into_inner()),
        Err(TryLockError::WouldBlock) => None,
    }
}
fn poisoned() -> ApplicationError {
    ApplicationError::new(ErrorCode::LockPoisoned, Operation::Logging)
}

#[cfg(test)]
mod tests {
    use super::{delivery_wait::delivered, *};
    use std::sync::Arc;

    fn fact() -> PanicFact {
        PanicFact::new(Some(std::panic::Location::caller()), Some("t"), 1, None)
    }

    fn panic_lines(directory: &Path) -> usize {
        std::fs::read_to_string(directory.join("cadrumo-native.jsonl"))
            .unwrap_or_default()
            .lines()
            .filter(|line| line.contains("\"kind\":\"panic\""))
            .count()
    }

    fn final_records(directory: &Path) -> Vec<serde_json::Value> {
        std::fs::read_to_string(directory.join("cadrumo-native.jsonl"))
            .unwrap_or_default()
            .lines()
            .filter_map(|line| serde_json::from_str::<serde_json::Value>(line).ok())
            .filter(|record| {
                record["kind"] == "host_stopped" || record["kind"] == "host_exit_requested"
            })
            .collect()
    }

    #[test]
    fn the_final_record_names_the_first_exit_path_and_is_written_once() {
        let directory = tempfile::tempdir().unwrap();
        let diagnostics = Diagnostics::default();
        diagnostics.configure(directory.path(), 1 << 20, 1).unwrap();
        diagnostics.exit_by(ExitPath::WindowClosed);
        // A failure during the window's own close does not rename its path.
        diagnostics.exit_by(ExitPath::CloseFailed);
        assert!(diagnostics.host_exit_requested());
        diagnostics.host_stopped(0);
        diagnostics.host_stopped(1);
        delivered(&diagnostics);
        let records = final_records(directory.path());
        assert_eq!(records.len(), 2, "{records:?}");
        assert_eq!(records[0]["kind"], "host_exit_requested");
        assert_eq!(records[0]["exitPath"], "window_closed");
        assert_eq!(records[1]["kind"], "host_stopped");
        assert_eq!(records[1]["exitPath"], "window_closed");
        assert_eq!(records[1]["hostExitCode"], 0);
    }

    #[test]
    fn a_run_that_returns_with_no_path_named_says_how_it_returned() {
        for (code, words) in [(0, "returned"), (69, "failed")] {
            let directory = tempfile::tempdir().unwrap();
            let diagnostics = Diagnostics::default();
            diagnostics.configure(directory.path(), 1 << 20, 1).unwrap();
            diagnostics.host_stopped(code);
            delivered(&diagnostics);
            let records = final_records(directory.path());
            assert_eq!(records.len(), 1);
            assert_eq!(records[0]["exitPath"], words);
            assert_eq!(records[0]["hostExitCode"], code);
        }
    }

    #[test]
    fn an_ending_the_process_may_not_return_from_is_on_disk_when_the_call_returns() {
        for (path, words) in [
            (ExitPath::SessionEnding, "session_ending"),
            (ExitPath::ConsoleControl, "console_control"),
            (ExitPath::CloseDeadlineExpired, "close_deadline_expired"),
        ] {
            let directory = tempfile::tempdir().unwrap();
            let diagnostics = Diagnostics::default();
            diagnostics.configure(directory.path(), 1 << 20, 1).unwrap();
            diagnostics.host_ending(path, 0);
            // No wait for delivery: the ending itself drained the log.
            let records = final_records(directory.path());
            assert_eq!(records.len(), 1, "{words}");
            assert_eq!(records[0]["kind"], "host_stopped");
            assert_eq!(records[0]["exitPath"], words);
            // The close that follows the ending records nothing over it.
            diagnostics.host_stopped(1);
            delivered(&diagnostics);
            assert_eq!(final_records(directory.path()).len(), 1);
        }
    }

    #[test]
    fn a_held_or_poisoned_state_lock_never_stops_the_panic_record() {
        let directory = tempfile::tempdir().unwrap();
        let diagnostics = Arc::new(Diagnostics::default());
        diagnostics.configure(directory.path(), 1 << 20, 1).unwrap();
        delivered(&diagnostics);
        {
            // The panicking code itself may hold the state lock.
            let _held = diagnostics.state.lock().unwrap();
            diagnostics.panicked(fact());
        }
        delivered(&diagnostics);
        assert_eq!(panic_lines(directory.path()), 1);
        assert!(diagnostics.snapshot(0).events.is_empty());
        let poisoner = diagnostics.clone();
        std::thread::spawn(move || {
            let _held = poisoner.state.lock().unwrap();
            panic!("poison the state lock");
        })
        .join()
        .unwrap_err();
        diagnostics.panicked(fact());
        delivered(&diagnostics);
        assert_eq!(panic_lines(directory.path()), 2);
        let events = diagnostics.snapshot(0).events;
        assert!(matches!(
            events.last().map(|e| e.kind),
            Some(EventKind::Panic)
        ));
    }
}
