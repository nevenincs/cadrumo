//! The supervised runner: one long-lived contained child for as long as it
//! may serve, unlike the sign-in runner's short calls. The agent service's
//! launcher and the network MCP door both run under it. The child and
//! everything it starts are contained, so they end with this host however it
//! ends. Standard input carries what the child is started with and then stays
//! open: closing it is the stop request.

use crate::agent::launcher::{self, Event, LINE_LIMIT};
use cadrumo_application::{
    diagnostics::Diagnostics,
    error::application::{ApplicationError, ErrorCode, Operation, Result},
    process::status::{ProcessPhase, ProcessRole},
};
use std::{
    io::{Read, Write},
    process::{Child, ChildStdin, Command, Stdio},
    sync::Arc,
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

/// How long the launcher has to stop its agent and exit after its standard
/// input closes, before its containment ends it.
pub const STOP_GRACE: Duration = Duration::from_secs(10);
/// How long the contained processes, once ended, have to finish exiting.
const SETTLE_BOUND: Duration = Duration::from_secs(10);

fn failure(code: ErrorCode) -> ApplicationError {
    ApplicationError::new(code, Operation::Cli)
}

/// What the launcher's standard output said, in order.
#[derive(Debug, PartialEq, Eq)]
pub enum Signal {
    Event(Event),
    /// A line outside the protocol. Nothing it says is acted on.
    Violation,
    /// Standard output closed: the launcher and everything holding its
    /// output have ended.
    Ended,
}

/// One line of a child that reports in lines, in order.
#[derive(Debug, PartialEq, Eq)]
pub enum Line {
    /// A line without its terminator.
    Text(Vec<u8>),
    /// A line longer than [`LINE_LIMIT`]: it and the rest of the output are dropped.
    Oversized,
    /// Standard output closed.
    Ended,
}

/// How a child's standard output is read.
enum Reading {
    /// The launcher protocol, as [`Signal`]s.
    Launcher(Box<dyn Fn(Signal) + Send>),
    /// Drained; only its end is reported.
    Discarded(Box<dyn Fn(Signal) + Send>),
    /// Bounded lines, each reported as read.
    Lines(Box<dyn FnMut(Line) + Send>),
}

/// How a stopped launcher ended.
#[derive(Debug, PartialEq, Eq)]
pub enum Ending {
    /// It exited within its grace after its standard input closed.
    Exited(Option<i32>),
    /// It overran its grace and its containment ended it.
    Terminated,
}

/// What holds a launcher and everything it starts. Dropping it ends every
/// process still in it.
#[cfg(windows)]
type Containment = cadrumo_manager::process_job::ProcessJob;
/// What holds a launcher and everything it starts. Dropping it ends every
/// process still in it; a descendant that leaves its process group escapes it.
#[cfg(unix)]
type Containment = cadrumo_platform::process_scope::ProcessScope;

/// A running child. Dropping it drops its containment, which ends every
/// process still in it.
pub struct Supervised {
    child: Child,
    stdin: Option<ChildStdin>,
    containment: Containment,
    process: u64,
    threads: Vec<JoinHandle<()>>,
    diagnostics: Arc<Diagnostics>,
    phases: SpawnPhases,
}

/// Where a start's process launch spent its time.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct SpawnPhases {
    /// Waiting for the host's one process-creation lock; none outside Windows.
    pub creation_lock: Duration,
    /// Creating the process.
    pub create: Duration,
    /// Containing it: its job or scope, its adoption, and its output readers.
    pub contain: Duration,
}

/// Starts `command` contained, writes the startup frame, and reports each
/// output line to `signals` from a reader thread.
#[cfg(test)]
pub fn start(
    command: Command,
    bearer: &str,
    gateway_bearer: &str,
    local_engine_default: cadrumo_application::provisioning::local_ai::LocalEngine,
    signals: impl Fn(Signal) + Send + 'static,
    diagnostics: Arc<Diagnostics>,
) -> Result<Supervised> {
    start_child(
        command,
        Some(launcher::Startup {
            bearer,
            gateway_bearer,
            local_engine_default,
        }),
        signals,
        diagnostics,
    )
}

/// Starts the agent launcher `command` contained, as [`start`] does. Without a
/// bearer it is a child that speaks no launcher protocol: nothing is written to
/// it, its output is read only to drain it, and its end is the one signal.
pub fn start_child(
    command: Command,
    bearer: Option<launcher::Startup<'_>>,
    signals: impl Fn(Signal) + Send + 'static,
    diagnostics: Arc<Diagnostics>,
) -> Result<Supervised> {
    let reading = match bearer {
        Some(_) => Reading::Launcher(Box::new(signals)),
        None => Reading::Discarded(Box::new(signals)),
    };
    let mut supervised = spawn(command, ProcessRole::AgentLauncher, reading, diagnostics)?;
    if let Some(startup) = bearer {
        let frame = launcher::bearer_frame(startup);
        if let Err(error) = supervised.write_input(&frame) {
            supervised.abandon(error.clone());
            return Err(error);
        }
    }
    Ok(supervised)
}

/// Starts `command` contained as `role`, writing nothing to it, and reports
/// each bounded line of its standard output to `lines` from a reader thread.
pub fn start_lines(
    command: Command,
    role: ProcessRole,
    lines: impl FnMut(Line) + Send + 'static,
    diagnostics: Arc<Diagnostics>,
) -> Result<Supervised> {
    spawn(command, role, Reading::Lines(Box::new(lines)), diagnostics)
}

/// Creates `command`'s process into a kill-on-close job of its own, nested in
/// the application's, and supervises it.
#[cfg(windows)]
fn spawn(
    mut command: Command,
    role: ProcessRole,
    reading: Reading,
    diagnostics: Arc<Diagnostics>,
) -> Result<Supervised> {
    use cadrumo_manager::process_job::{CREATE_SUSPENDED, ProcessJob};
    use std::os::windows::process::CommandExt;

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .creation_flags(CREATE_NO_WINDOW | CREATE_SUSPENDED);
    let began = Instant::now();
    let job =
        ProcessJob::new().map_err(|cause| failure(ErrorCode::SpawnFailed).caused_by(cause))?;
    let asked = Instant::now();
    let (entered, spawned) =
        cadrumo_application::process::creation::run(|| (Instant::now(), command.spawn()));
    let created = Instant::now();
    let mut child = spawned.map_err(|cause| {
        let error = failure(ErrorCode::SpawnFailed).caused_by(cause);
        diagnostics.spawn_failure(role, error.clone());
        error
    })?;
    if let Err(cause) = job.adopt_suspended(&child) {
        // The child is still suspended: none of its code has run.
        let _ = child.kill();
        let _ = child.wait();
        let error = failure(ErrorCode::SpawnFailed).caused_by(cause);
        diagnostics.spawn_failure(role, error.clone());
        return Err(error);
    }
    let mut supervised = supervise(child, job, role, reading, diagnostics)?;
    supervised.phases = SpawnPhases {
        creation_lock: entered.duration_since(asked),
        create: created.duration_since(entered),
        contain: asked.duration_since(began) + created.elapsed(),
    };
    Ok(supervised)
}

/// Creates `command`'s process into a process scope of its own, so it and what
/// it starts end with the scope, and supervises it.
#[cfg(unix)]
fn spawn(
    mut command: Command,
    role: ProcessRole,
    reading: Reading,
    diagnostics: Arc<Diagnostics>,
) -> Result<Supervised> {
    let spawn_failure = |cause: std::io::Error| {
        let error = failure(ErrorCode::SpawnFailed).caused_by(cause);
        diagnostics.spawn_failure(role, error.clone());
        error
    };
    let began = Instant::now();
    let scope = cadrumo_platform::process_scope::ProcessScope::new().map_err(spawn_failure)?;
    scope.join(&mut command).map_err(spawn_failure)?;
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let entered = Instant::now();
    let child =
        cadrumo_application::process::creation::run(|| command.spawn()).map_err(spawn_failure)?;
    let created = Instant::now();
    let mut supervised = supervise(child, scope, role, reading, diagnostics)?;
    supervised.phases = SpawnPhases {
        creation_lock: Duration::ZERO,
        create: created.duration_since(entered),
        contain: entered.duration_since(began) + created.elapsed(),
    };
    Ok(supervised)
}

/// Supervises a child its containment already holds: reads its output.
fn supervise(
    mut child: Child,
    containment: Containment,
    role: ProcessRole,
    reading: Reading,
    diagnostics: Arc<Diagnostics>,
) -> Result<Supervised> {
    let process = diagnostics.start(child.id(), role);
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let mut supervised = Supervised {
        stdin: child.stdin.take(),
        child,
        containment,
        process,
        threads: Vec::new(),
        diagnostics,
        phases: SpawnPhases::default(),
    };
    let (Some(stdout), Some(stderr)) = (stdout, stderr) else {
        supervised.abandon(failure(ErrorCode::SpawnFailed));
        return Err(failure(ErrorCode::SpawnFailed));
    };
    supervised
        .threads
        .push(thread::spawn(move || match reading {
            Reading::Launcher(signals) => read_events(stdout, signals),
            Reading::Discarded(signals) => {
                discard(stdout);
                signals(Signal::Ended);
            }
            Reading::Lines(lines) => read_lines(stdout, lines),
        }));
    // Diagnostics carry no content, so standard error is read only to keep
    // the child from blocking on a full pipe.
    supervised
        .threads
        .push(thread::spawn(move || discard(stderr)));
    Ok(supervised)
}

impl Supervised {
    /// Where launching this process spent its time.
    pub fn phases(&self) -> SpawnPhases {
        self.phases
    }

    pub fn process_ref(&self) -> u64 {
        self.process
    }
    /// Closes standard input, waits up to `grace` for the launcher to exit,
    /// and ends its containment either way, so nothing it started outlives it.
    pub fn stop(mut self, grace: Duration) -> Result<Ending> {
        drop(self.stdin.take());
        let started = Instant::now();
        let mut ending = None;
        while started.elapsed() < grace {
            match self.child.try_wait() {
                Ok(Some(status)) => {
                    ending = Some(Ending::Exited(status.code()));
                    break;
                }
                Ok(None) => thread::sleep(Duration::from_millis(20)),
                Err(cause) => {
                    let error = failure(ErrorCode::CleanupFailed).caused_by(cause);
                    self.abandon(error.clone());
                    return Err(error);
                }
            }
        }
        let terminated = self.terminate();
        let ending = ending.unwrap_or(Ending::Terminated);
        let reaped = self
            .child
            .wait()
            .map_err(|cause| failure(ErrorCode::CleanupFailed).caused_by(cause));
        // Every writer of the pipes has ended, so the readers reach their end.
        self.join_readers();
        let phase = match ending {
            Ending::Exited(_) => ProcessPhase::Exited,
            Ending::Terminated => ProcessPhase::Terminated,
        };
        let code = reaped.as_ref().ok().and_then(|status| status.code());
        self.diagnostics.finish(self.process, code, phase);
        terminated?;
        reaped?;
        Ok(ending)
    }

    fn join_readers(&mut self) {
        for reader in self.threads.drain(..) {
            if reader.join().is_err() {
                self.diagnostics.contained_panic(None, Operation::Cli);
            }
        }
    }

    #[cfg(windows)]
    fn terminate(&self) -> Result<()> {
        let cleanup = |cause| failure(ErrorCode::CleanupFailed).caused_by(cause);
        self.containment.terminate().map_err(cleanup)?;
        // Termination is asynchronous: a process the job ended can still be
        // exiting when the call returns. Stopped means the job is empty.
        let deadline = Instant::now() + SETTLE_BOUND;
        while self.containment.active_processes().map_err(cleanup)? != 0 {
            if Instant::now() >= deadline {
                return Err(failure(ErrorCode::CleanupFailed));
            }
            thread::sleep(Duration::from_millis(10));
        }
        Ok(())
    }

    #[cfg(unix)]
    fn terminate(&self) -> Result<()> {
        // Stopped means no process of the scope's group still runs.
        self.containment
            .terminate(SETTLE_BOUND)
            .map_err(|cause| failure(ErrorCode::CleanupFailed).caused_by(cause))
    }

    /// Ends the containment after a failure, records it, and reaps what it can.
    fn abandon(&mut self, error: ApplicationError) {
        drop(self.stdin.take());
        if let Err(cleanup) = self.terminate() {
            self.diagnostics.failure_for(self.process, cleanup);
        }
        let code = self.child.wait().ok().and_then(|status| status.code());
        self.join_readers();
        self.diagnostics.failure_for(self.process, error);
        self.diagnostics
            .finish(self.process, code, ProcessPhase::Terminated);
    }

    /// The child's process id. It stays this child's while the child is held
    /// unreaped, which this value is until [`Supervised::stop`].
    pub fn id(&self) -> u32 {
        self.child.id()
    }

    /// Writes `bytes` to the child's standard input as one record.
    pub fn write_input(&mut self, bytes: &[u8]) -> Result<()> {
        let stdin = self
            .stdin
            .as_mut()
            .ok_or_else(|| failure(ErrorCode::WriteFailed))?;
        stdin
            .write_all(bytes)
            .and_then(|()| stdin.flush())
            .map_err(|cause| failure(ErrorCode::WriteFailed).caused_by(cause))
    }
}

/// Reads bounded lines and reports each as its event, a violation, and at
/// last the end. After a violation the rest is read and dropped.
fn read_events(mut pipe: impl Read, signals: impl Fn(Signal)) {
    let mut line = Vec::with_capacity(256);
    let mut buffer = [0u8; 4096];
    let mut violated = false;
    loop {
        let count = match pipe.read(&mut buffer) {
            Ok(0) | Err(_) => break,
            Ok(count) => count,
        };
        if violated {
            continue;
        }
        for &byte in &buffer[..count] {
            if byte == b'\n' {
                match launcher::decode(&line) {
                    Ok(event) => signals(Signal::Event(event)),
                    Err(_) => {
                        signals(Signal::Violation);
                        violated = true;
                        break;
                    }
                }
                line.clear();
            } else if line.len() > LINE_LIMIT {
                signals(Signal::Violation);
                violated = true;
                break;
            } else {
                line.push(byte);
            }
        }
    }
    // A last line without its terminator is not an event either.
    if !violated && !line.is_empty() {
        signals(Signal::Violation);
    }
    signals(Signal::Ended);
}

/// Reads bounded lines and reports each, and at last the end. After an
/// oversized line the rest is read and dropped.
fn read_lines(mut pipe: impl Read, mut lines: impl FnMut(Line)) {
    let mut line = Vec::with_capacity(256);
    let mut buffer = [0u8; 4096];
    let mut oversized = false;
    loop {
        let count = match pipe.read(&mut buffer) {
            Ok(0) | Err(_) => break,
            Ok(count) => count,
        };
        if oversized {
            continue;
        }
        for &byte in &buffer[..count] {
            if byte == b'\n' {
                lines(Line::Text(std::mem::take(&mut line)));
            } else if line.len() >= LINE_LIMIT {
                lines(Line::Oversized);
                oversized = true;
                break;
            } else {
                line.push(byte);
            }
        }
    }
    lines(Line::Ended);
}

fn discard(mut pipe: impl Read) {
    let mut buffer = [0u8; 4096];
    while matches!(pipe.read(&mut buffer), Ok(count) if count > 0) {}
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::sync::Mutex;

    #[test]
    fn output_lines_become_events_and_a_violation_silences_the_rest() {
        let seen = Arc::new(Mutex::new(Vec::new()));
        let sink = seen.clone();
        read_events(
            &b"{\"event\":\"agent_ready\",\"gateway_port\":5000,\"agent_version\":\"1\",\"hosting_contract\":1,\"workspace_root\":\"C:\\\\ws\"}\nnot json\n{\"event\":\"agent_stopped\",\"reason\":\"x\"}\n"[..],
            move |signal| sink.lock().unwrap().push(signal),
        );
        assert_eq!(
            *seen.lock().unwrap(),
            [
                Signal::Event(Event::Ready {
                    gateway_port: 5000,
                    agent_version: "1".into(),
                    workspace_root: r"C:\ws".into()
                }),
                Signal::Violation,
                Signal::Ended
            ]
        );
        let seen = Arc::new(Mutex::new(Vec::new()));
        let sink = seen.clone();
        let flood = vec![b'x'; LINE_LIMIT * 3];
        read_events(&flood[..], move |signal| sink.lock().unwrap().push(signal));
        assert_eq!(*seen.lock().unwrap(), [Signal::Violation, Signal::Ended]);
    }

    #[cfg(windows)]
    pub(crate) fn powershell(script: &str) -> Command {
        let root = std::env::var_os("SystemRoot").unwrap();
        let mut command = Command::new(
            std::path::Path::new(&root).join("System32/WindowsPowerShell/v1.0/powershell.exe"),
        );
        command.args([
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script,
        ]);
        // A test's children never open a console: the person's terminal is
        // not theirs to take.
        std::os::windows::process::CommandExt::creation_flags(&mut command, 0x0800_0000);
        command
    }

    #[cfg(windows)]
    pub(crate) fn alive(pid: u32) -> bool {
        let mut command = Command::new(
            std::path::Path::new(&std::env::var_os("SystemRoot").unwrap())
                .join("System32/tasklist.exe"),
        );
        std::os::windows::process::CommandExt::creation_flags(&mut command, 0x0800_0000);
        let output = command
            .args(["/FI", &format!("PID eq {pid}"), "/FO", "CSV", "/NH"])
            .output()
            .unwrap();
        String::from_utf8_lossy(&output.stdout).contains(&format!("\"{pid}\""))
    }

    /// A real child that reads the bearer line, reports ready, starts a
    /// grandchild, and stops when its standard input ends, unless told to
    /// ignore it.
    #[cfg(windows)]
    pub(crate) fn launcher_script(ignore_end: bool) -> String {
        format!(
            "$line = [Console]::In.ReadLine(); \
             $frame = $line | ConvertFrom-Json; \
             $bearer = $frame.bearer; \
             if (-not $frame.gateway_bearer -or $frame.gateway_bearer -eq $bearer) {{ exit 1 }}; \
             if ($frame.local_engine_default -cne 'llamacpp' -and $frame.local_engine_default -cne 'ollama') {{ exit 1 }}; \
             $grandchild = Start-Process -PassThru -WindowStyle Hidden -FilePath $env:SystemRoot\\System32\\WindowsPowerShell\\v1.0\\powershell.exe -ArgumentList '-NoProfile','-Command','Start-Sleep -Seconds 120'; \
             [Console]::Error.WriteLine('grandchild ' + $grandchild.Id); \
             [Console]::Out.WriteLine('{{\"event\":\"agent_ready\",\"gateway_port\":4000,\"agent_version\":\"' + $bearer.Length + '-' + $grandchild.Id + '\",\"hosting_contract\":1,\"workspace_root\":\"C:\\\\lane\\\\ws\"}}'); \
             [Console]::Out.Flush(); \
             {}",
            if ignore_end {
                "Start-Sleep -Seconds 120"
            } else {
                "$null = [Console]::In.ReadToEnd(); [Console]::Out.WriteLine('{\"event\":\"agent_stopped\",\"reason\":\"agent_host_closed\"}'); exit 0"
            }
        )
    }

    /// A real child that reads the bearer line, reports ready, starts a
    /// grandchild, and stops when its standard input ends, unless told to
    /// ignore it.
    #[cfg(unix)]
    pub(crate) fn launcher(ignore_end: bool) -> Command {
        const SCRIPT: &str = r#"IFS= read -r line || exit 1
bearer=$(printf '%s' "$line" | /usr/bin/sed -n 's/^{"bearer":"\([^"]*\)".*/\1/p')
gateway=$(printf '%s' "$line" | /usr/bin/sed -n 's/.*"gateway_bearer":"\([^"]*\)".*/\1/p')
if [ -z "$gateway" ] || [ "$gateway" = "$bearer" ]; then exit 1; fi
engine=$(printf '%s' "$line" | /usr/bin/sed -n 's/.*"local_engine_default":"\([^"]*\)".*/\1/p')
case "$engine" in llamacpp|ollama) ;; *) exit 1 ;; esac
/bin/sleep 120 </dev/null >/dev/null 2>&1 &
grandchild=$!
printf '{"event":"agent_ready","gateway_port":4000,"agent_version":"%s-%s","hosting_contract":1,"workspace_root":"/lane/ws"}\n' "${#bearer}" "$grandchild"
if [ "$1" = ignore ]; then
  trap '' HUP
  while :; do /bin/sleep 120; done
fi
/bin/cat >/dev/null
printf '{"event":"agent_stopped","reason":"agent_host_closed"}\n'
exit 0
"#;
        let mut command = Command::new("/bin/sh");
        command.args([
            "-c",
            SCRIPT,
            "launcher",
            if ignore_end { "ignore" } else { "stop" },
        ]);
        command
    }

    #[cfg(unix)]
    pub(crate) fn alive(pid: u32) -> bool {
        // A zombie still answers a probe; one that exited and was reaped does not.
        let status = Command::new("/bin/ps")
            .args(["-o", "stat=", "-p", &pid.to_string()])
            .output()
            .unwrap();
        let state = String::from_utf8_lossy(&status.stdout);
        let state = state.trim();
        !state.is_empty() && !state.starts_with('Z')
    }

    /// The platform's test launcher.
    fn test_launcher(ignore_end: bool) -> Command {
        #[cfg(windows)]
        return powershell(&launcher_script(ignore_end));
        #[cfg(unix)]
        return launcher(ignore_end);
    }

    /// The bearer length and grandchild id the test launcher reports as its
    /// version.
    pub(crate) fn reported(version: &str) -> (u32, String) {
        let (length, grandchild) = version.split_once('-').unwrap();
        (grandchild.parse().unwrap(), length.to_owned())
    }

    pub(crate) fn ready(seen: &Mutex<Vec<Signal>>) -> (u32, String) {
        let deadline = Instant::now() + Duration::from_secs(30);
        loop {
            if let Some(Signal::Event(Event::Ready { agent_version, .. })) =
                seen.lock().unwrap().first()
            {
                return reported(agent_version);
            }
            assert!(Instant::now() < deadline, "no ready line");
            thread::sleep(Duration::from_millis(20));
        }
    }

    #[test]
    fn a_real_launcher_gets_the_bearer_and_stops_when_its_input_closes() {
        let seen = Arc::new(Mutex::new(Vec::new()));
        let sink = seen.clone();
        let diagnostics = Arc::new(Diagnostics::default());
        let bearer = "b".repeat(64);
        let launching = Instant::now();
        let running = start(
            test_launcher(false),
            &bearer,
            "synthetic-gateway-secret",
            cadrumo_application::provisioning::local_ai::LocalEngine::LlamaCpp,
            move |signal| sink.lock().unwrap().push(signal),
            diagnostics.clone(),
        )
        .unwrap();
        let launched = launching.elapsed();
        // The launch's parts are measured and lie within it.
        let phases = running.phases();
        assert!(phases.create > Duration::ZERO, "{phases:?}");
        assert!(phases.contain > Duration::ZERO, "{phases:?}");
        assert!(
            phases.creation_lock + phases.create + phases.contain <= launched,
            "{phases:?} within {launched:?}"
        );
        // The script reports the bearer's length and its grandchild's id as
        // its version, which keeps both checkable.
        let (grandchild, version) = ready(&seen);
        assert_eq!(version, "64");
        assert!(alive(grandchild));
        assert_eq!(running.stop(STOP_GRACE).unwrap(), Ending::Exited(Some(0)));
        assert!(!alive(grandchild), "the job ends what the launcher started");
        assert_eq!(
            seen.lock().unwrap()[1..],
            [
                Signal::Event(Event::Stopped {
                    reason: "agent_host_closed".into()
                }),
                Signal::Ended
            ]
        );
        let snapshot = diagnostics.snapshot(0);
        assert_eq!(snapshot.processes[0].phase, ProcessPhase::Exited);
        assert!(snapshot.output.is_empty());
        assert!(
            !serde_json::to_string(&snapshot.events)
                .unwrap()
                .contains(&bearer)
        );
    }

    /// A start waiting while another process is being created reports that wait
    /// as the creation lock's, not as creating its own process.
    #[cfg(windows)]
    #[test]
    fn a_wait_on_the_creation_lock_is_reported_apart_from_the_creation() {
        const HELD: Duration = Duration::from_millis(400);
        let (holding, held) = std::sync::mpsc::channel();
        let holder = thread::spawn(move || {
            cadrumo_application::process::creation::run(|| {
                holding.send(()).unwrap();
                thread::sleep(HELD);
            })
        });
        held.recv().unwrap();
        let running = start(
            test_launcher(false),
            &"b".repeat(64),
            "synthetic-gateway-secret",
            cadrumo_application::provisioning::local_ai::LocalEngine::LlamaCpp,
            |_| {},
            Arc::new(Diagnostics::default()),
        )
        .unwrap();
        holder.join().unwrap();
        let phases = running.phases();
        // The start asks for the lock a few milliseconds into the holder's hold,
        // and that wait is the lock's. Creating the process takes what the
        // machine's load makes it take, so it is not compared with the hold.
        assert!(phases.creation_lock >= HELD / 2, "{phases:?}");
        running.stop(STOP_GRACE).unwrap();
    }

    #[test]
    fn a_launcher_that_overruns_its_grace_is_ended_with_its_tree() {
        let seen = Arc::new(Mutex::new(Vec::new()));
        let sink = seen.clone();
        let diagnostics = Arc::new(Diagnostics::default());
        let running = start(
            test_launcher(true),
            "bearer",
            "synthetic-gateway-secret",
            cadrumo_application::provisioning::local_ai::LocalEngine::Ollama,
            move |signal| sink.lock().unwrap().push(signal),
            diagnostics.clone(),
        )
        .unwrap();
        let launcher = running.id();
        let (grandchild, _) = ready(&seen);
        let stopping = Instant::now();
        assert_eq!(
            running.stop(Duration::from_millis(500)).unwrap(),
            Ending::Terminated
        );
        assert!(stopping.elapsed() < Duration::from_secs(10));
        assert!(!alive(launcher) && !alive(grandchild));
        assert_eq!(seen.lock().unwrap().last(), Some(&Signal::Ended));
        assert_eq!(
            diagnostics.snapshot(0).processes[0].phase,
            ProcessPhase::Terminated
        );
    }

    #[test]
    fn dropping_a_running_launcher_ends_its_tree() {
        let seen = Arc::new(Mutex::new(Vec::new()));
        let sink = seen.clone();
        let running = start(
            test_launcher(true),
            "bearer",
            "synthetic-gateway-secret",
            cadrumo_application::provisioning::local_ai::LocalEngine::Ollama,
            move |signal| sink.lock().unwrap().push(signal),
            Arc::new(Diagnostics::default()),
        )
        .unwrap();
        let launcher = running.id();
        let (grandchild, _) = ready(&seen);
        // As when the host itself ends without stopping it: the job's last
        // handle closes.
        drop(running);
        let deadline = Instant::now() + Duration::from_secs(10);
        while alive(launcher) || alive(grandchild) {
            assert!(Instant::now() < deadline, "the tree outlived its job");
            thread::sleep(Duration::from_millis(50));
        }
    }
}
