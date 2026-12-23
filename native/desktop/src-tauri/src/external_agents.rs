//! The network MCP door for agents outside Cadrumo, held by the desktop application.
//!
//! The door lives as long as this application: it is started once, after the
//! runtime is ready, as a direct child in a containment of its own (a
//! kill-on-close job inside the application's job on Windows, a process scope
//! on Linux and macOS), and stopped only in the application's own shutdown.
//! Sign-in, sign-out and the profile lock-down do nothing to it.
//!
//! The application vouches for its door on a sessionless connection of its own
//! to the runtime: it attaches as the desktop application, writes a fresh
//! 32-byte registration secret on the door's standard input, and registers the
//! door's process id and creation stamp with the same secret. When the runtime
//! restarts, the connection ends; it is opened again, attached and the door
//! registered again with a fresh secret. Closing the door's standard input is
//! its stop request.

use crate::supervised::{self, Line, Supervised};
use cadrumo_application::{
    diagnostics::{Diagnostics, HostStage},
    error::application::{ApplicationError, ErrorCode, Operation, Result},
    process::status::ProcessRole,
    runtime_client::{
        connection::Connection,
        door::DOOR_SECRET_BYTES,
        endpoint::{Endpoint, OpenCancellation},
        events::Event,
        handshake::Cohort,
        refusal::Refusal,
        timeout::TimeoutWait,
    },
};
use std::{
    process::Command,
    sync::{
        Arc, Mutex, MutexGuard,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread,
    time::Duration,
};
use zeroize::Zeroizing;

/// The door's arguments: the HTTP door, started from this application's pipe.
pub(crate) const DOOR_ARGUMENTS: [&str; 2] = ["--http", "--starter-pipe"];

/// Tells the window that the door's listener reported a new state.
pub(crate) const LISTENING_CHANGED: &str = "door-listening-changed";

/// Waits between attempts to reach a runtime that is not serving the root yet,
/// as the sign-in observation waits.
const RETRY: [Duration; 4] = [
    Duration::from_millis(500),
    Duration::from_secs(1),
    Duration::from_secs(3),
    Duration::from_secs(10),
];

fn lock<T>(value: &Mutex<T>) -> MutexGuard<'_, T> {
    value.lock().unwrap_or_else(|error| error.into_inner())
}

fn failure(code: ErrorCode, reason: &'static str) -> ApplicationError {
    ApplicationError::new(code, Operation::Cli).with_reason(reason)
}

/// Whether the door's port is held, as the door last said it.
#[derive(Clone, Copy, Debug, Default, PartialEq, serde::Serialize)]
#[serde(rename_all = "snake_case")]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "DoorListeningState")
)]
pub(crate) enum ListeningState {
    /// The door has not said yet, or did not start.
    #[default]
    Unreported,
    Listening,
    AddressUnavailable,
    /// Another program holds the port, a second Cadrumo among them.
    PortInUse,
    BindFailed,
    Closed,
}

/// The state of the door's listener and the port it is about.
#[derive(Clone, Copy, Debug, Default, PartialEq, serde::Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "DoorListening"))]
pub(crate) struct Listening {
    pub(crate) state: ListeningState,
    pub(crate) port: Option<u16>,
}

impl Listening {
    /// The listener state one door line reports, when it reports one.
    fn of(line: &[u8]) -> Option<Self> {
        let document: serde_json::Value = serde_json::from_slice(line).ok()?;
        let state = match document.get("state")?.as_str()? {
            "listening" => ListeningState::Listening,
            "address_unavailable" => ListeningState::AddressUnavailable,
            "port_in_use" => ListeningState::PortInUse,
            "bind_failed" => ListeningState::BindFailed,
            "closed" => ListeningState::Closed,
            _ => return None,
        };
        let port = document
            .get("port")
            .and_then(serde_json::Value::as_u64)
            .and_then(|port| port.try_into().ok());
        Some(Self { state, port })
    }

    /// Records a listener that could not open where a person reads warnings.
    fn log(self) {
        let port = self.port.unwrap_or_default();
        match self.state {
            ListeningState::PortInUse => log::warn!(
                "mcp door is not listening: port {port} is in use by another program or another Cadrumo"
            ),
            ListeningState::BindFailed => {
                log::warn!("mcp door is not listening: port {port} could not be opened");
            }
            _ => {}
        }
    }
}

/// The door process, with the identity the runtime is told.
pub(crate) struct Door {
    supervised: Supervised,
    process_id: u32,
    born: u64,
}

impl Door {
    /// Starts `command` contained, hands each listener state its lines report
    /// to `heard`, and reads its creation stamp through the native process handle.
    pub(crate) fn start(
        command: Command,
        diagnostics: Arc<Diagnostics>,
        mut heard: impl FnMut(Listening) + Send + 'static,
    ) -> Result<Self> {
        let supervised = supervised::start_lines(
            command,
            ProcessRole::McpDoor,
            move |line| {
                if let Line::Text(text) = line {
                    if let Some(state) = state_name(&text) {
                        log::info!("mcp door state {state}");
                    }
                    if let Some(listening) = Listening::of(&text) {
                        listening.log();
                        heard(listening);
                    }
                }
            },
            diagnostics,
        )?;
        let process_id = supervised.id();
        match creation_stamp(process_id) {
            Ok(born) => Ok(Self {
                supervised,
                process_id,
                born,
            }),
            Err(cause) => {
                let error = failure(ErrorCode::SpawnFailed, "mcp_door_identity").caused_by(cause);
                // Closing its input stops it; its containment ends what remains.
                let _ = supervised.stop(Duration::ZERO);
                Err(error)
            }
        }
    }

    /// Writes one fresh registration secret on the door's pipe and returns it.
    fn offer_secret(&mut self) -> Result<Zeroizing<[u8; DOOR_SECRET_BYTES]>> {
        let mut secret = Zeroizing::new([0u8; DOOR_SECRET_BYTES]);
        getrandom::fill(&mut *secret).map_err(|cause| {
            failure(ErrorCode::SpawnFailed, "mcp_door_secret")
                .caused_by(std::io::Error::other(cause.to_string()))
        })?;
        self.supervised.write_input(&*secret)?;
        Ok(secret)
    }

    /// Closes the door's pipe and ends its containment once its grace passes.
    fn stop(self) -> Result<supervised::Ending> {
        self.supervised.stop(supervised::STOP_GRACE)
    }
}

/// The platform creation stamp of the live process `pid`, as the runtime reads it.
#[cfg(any(windows, target_os = "linux", target_os = "macos"))]
fn creation_stamp(pid: u32) -> std::io::Result<u64> {
    use cadrumo_manager::supervision::process::{InspectError, open_process};
    open_process(pid)
        .map(|opened| opened.identity.created)
        .map_err(|error| match error {
            InspectError::NotRunning => std::io::ErrorKind::NotFound.into(),
            InspectError::Unsupported => std::io::ErrorKind::Unsupported.into(),
            InspectError::Failed(cause) => cause,
        })
}

#[cfg(not(any(windows, target_os = "linux", target_os = "macos")))]
fn creation_stamp(_pid: u32) -> std::io::Result<u64> {
    Err(std::io::ErrorKind::Unsupported.into())
}

/// The name of the state a door line reports, from a closed list: nothing
/// else of the line is logged.
fn state_name(line: &[u8]) -> Option<&'static str> {
    const NAMES: [&str; 8] = [
        "registered",
        "unregistered",
        "revoked",
        "listening",
        "address_unavailable",
        "port_in_use",
        "bind_failed",
        "closed",
    ];
    let document: serde_json::Value = serde_json::from_slice(line).ok()?;
    let named = document
        .get("admission")
        .or_else(|| document.get("state"))
        .and_then(serde_json::Value::as_str)?;
    NAMES.into_iter().find(|name| *name == named)
}

/// What turning the door's switch off on the attach came to.
#[derive(Debug, PartialEq)]
pub(crate) enum SwitchedOff {
    /// The switch record as it stands after the change.
    Switched(serde_json::Map<String, serde_json::Value>),
    /// The runtime refused it with this code; nothing changed.
    Refused(String),
    /// No attached connection: nothing was sent.
    NotAttached,
    /// Sent, and no answer heard: it may have taken effect.
    Unheard,
}

struct Inner {
    diagnostics: Arc<Diagnostics>,
    door: Mutex<Option<Door>>,
    listening: Mutex<Listening>,
    attached: Mutex<Option<Arc<Connection>>>,
    opening: Mutex<Option<Arc<OpenCancellation>>>,
    closed: AtomicBool,
    stopping: Mutex<Option<mpsc::Sender<()>>>,
    worker: Mutex<Option<thread::JoinHandle<()>>>,
}

/// The door this application holds and the attach that vouches for it.
pub(crate) struct ExternalAgents {
    inner: Arc<Inner>,
}

impl ExternalAgents {
    pub(crate) fn new(diagnostics: Arc<Diagnostics>) -> Self {
        Self {
            inner: Arc::new(Inner {
                diagnostics,
                door: Mutex::new(None),
                listening: Mutex::new(Listening::default()),
                attached: Mutex::new(None),
                opening: Mutex::new(None),
                closed: AtomicBool::new(false),
                stopping: Mutex::new(None),
                worker: Mutex::new(None),
            }),
        }
    }

    /// Starts the door once and keeps it registered with the runtime at
    /// `target` for as long as this application runs. A door that cannot start
    /// is recorded; the application runs on without one. `changed` is called
    /// after each listener state the door reports, once [`Self::listening`]
    /// answers it.
    pub(crate) fn start(
        &self,
        command: Command,
        target: (Endpoint, Cohort),
        changed: impl Fn() + Send + 'static,
    ) {
        if self.inner.closed.load(Ordering::Acquire) || lock(&self.inner.door).is_some() {
            return;
        }
        let inner = self.inner.clone();
        let heard = move |listening| {
            *lock(&inner.listening) = listening;
            changed();
        };
        let door = match Door::start(command, self.inner.diagnostics.clone(), heard) {
            Ok(door) => door,
            Err(error) => {
                self.inner.diagnostics.host_failure(HostStage::Agent, error);
                return;
            }
        };
        let mut owner = lock(&self.inner.door);
        if self.inner.closed.load(Ordering::Acquire) {
            drop(owner);
            self.record(door.stop().map(drop));
            return;
        }
        *owner = Some(door);
        drop(owner);
        let (stop, stopping) = mpsc::channel();
        *lock(&self.inner.stopping) = Some(stop);
        let inner = self.inner.clone();
        let worker = thread::Builder::new()
            .name("mcp-door-attach".into())
            .spawn(move || vouch(&inner, &target, &stopping));
        match worker {
            Ok(worker) => *lock(&self.inner.worker) = Some(worker),
            Err(cause) => self.inner.diagnostics.host_failure(
                HostStage::Agent,
                failure(ErrorCode::SpawnFailed, "mcp_door_attach").caused_by(cause),
            ),
        }
    }

    /// The listener's state as the door last reported it.
    pub(crate) fn listening(&self) -> Listening {
        *lock(&self.inner.listening)
    }

    /// Turns the door's switch off on the attached connection, whoever is
    /// signed in: off is the safe direction, which the runtime takes from the
    /// verified desktop application alone.
    pub(crate) fn switch_off(&self) -> SwitchedOff {
        let Some(connection) = lock(&self.inner.attached).clone() else {
            return SwitchedOff::NotAttached;
        };
        match connection.door_switch_off(TimeoutWait::new().deadline()) {
            Ok(record) => SwitchedOff::Switched(record),
            Err(refusal @ Refusal::Denied { .. }) => {
                SwitchedOff::Refused(refusal.code().to_owned())
            }
            Err(_) => SwitchedOff::Unheard,
        }
    }

    /// Stops the door and then ends the attach; called once, in the
    /// application's own shutdown, before the agent and sign-in teardown.
    pub(crate) fn stop(&self) -> Result<()> {
        self.inner.closed.store(true, Ordering::Release);
        lock(&self.inner.stopping).take();
        let stopped = lock(&self.inner.door).take().map(Door::stop);
        if let Some(opening) = lock(&self.inner.opening).as_ref() {
            opening.cancel();
        }
        if let Some(connection) = lock(&self.inner.attached).as_ref() {
            connection.request_close();
        }
        if let Some(worker) = lock(&self.inner.worker).take()
            && worker.join().is_err()
        {
            self.inner
                .diagnostics
                .contained_panic(Some(HostStage::Shutdown), Operation::Cli);
        }
        stopped.map_or(Ok(()), |ending| ending.map(drop))
    }

    fn record(&self, result: Result<()>) {
        if let Err(error) = result {
            self.inner.diagnostics.host_failure(HostStage::Agent, error);
        }
    }
}

/// Attaches and registers the door for as long as the application runs,
/// trying again when the runtime is not there yet or the connection ends.
fn vouch(inner: &Inner, target: &(Endpoint, Cohort), stopping: &mpsc::Receiver<()>) {
    let mut retries = 0usize;
    while !inner.closed.load(Ordering::Acquire) {
        if attach(inner, target) {
            retries = 0;
        }
        if inner.closed.load(Ordering::Acquire) {
            return;
        }
        let delay = RETRY[retries.min(RETRY.len() - 1)];
        retries += 1;
        if !matches!(
            stopping.recv_timeout(delay),
            Err(mpsc::RecvTimeoutError::Timeout)
        ) {
            return;
        }
    }
}

/// One connection's life: opened, attached, the door registered on it, then
/// held until it ends. Says whether the runtime was reached.
fn attach(inner: &Inner, (endpoint, cohort): &(Endpoint, Cohort)) -> bool {
    let Ok(opening) = OpenCancellation::new().map(Arc::new) else {
        return false;
    };
    {
        let mut owner = lock(&inner.opening);
        if inner.closed.load(Ordering::Acquire) {
            return false;
        }
        *owner = Some(opening.clone());
    }
    let waiting = TimeoutWait::new();
    let opened = Connection::open_cancellable(endpoint, cohort, waiting.deadline(), opening);
    lock(&inner.opening).take();
    let Ok(connection) = opened.map(Arc::new) else {
        return false;
    };
    // Subscribed before the first exchange, so the end is never missed.
    let events = connection.subscribe();
    match connection.application_attach(TimeoutWait::new().deadline()) {
        Ok(()) => {
            let mut owner = lock(&inner.attached);
            if inner.closed.load(Ordering::Acquire) {
                drop(owner);
                connection.close();
                return true;
            }
            *owner = Some(connection.clone());
        }
        Err(refusal) => {
            log::warn!("mcp door attach refused: {}", refusal.code());
            connection.close();
            return true;
        }
    }
    register(inner, &connection);
    for event in events {
        if matches!(event, Event::Disconnected) {
            break;
        }
    }
    lock(&inner.attached).take();
    connection.close();
    true
}

/// Hands the door a fresh secret and registers it on `connection`. A refusal
/// is logged by its code; the runtime ends the connection with it.
fn register(inner: &Inner, connection: &Connection) {
    let offered = {
        let mut door = lock(&inner.door);
        let Some(door) = door.as_mut() else {
            return;
        };
        door.offer_secret()
            .map(|secret| (secret, door.process_id, door.born))
    };
    let (secret, process_id, born) = match offered {
        Ok(offered) => offered,
        Err(error) => {
            inner.diagnostics.host_failure(HostStage::Agent, error);
            return;
        }
    };
    match connection.register_door(process_id, born, &secret, TimeoutWait::new().deadline()) {
        Ok(_) => log::info!("mcp door registered"),
        Err(refusal) => log::warn!("mcp door registration refused: {}", refusal.code()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Instant;

    #[test]
    fn only_named_states_are_read_from_a_door_line() {
        assert_eq!(
            state_name(br#"{"admission":"registered"}"#),
            Some("registered")
        );
        assert_eq!(
            state_name(br#"{"state":"listening","port":23745,"listening":["127.0.0.1"]}"#),
            Some("listening")
        );
        assert_eq!(state_name(br#"{"admission":"anything else"}"#), None);
        assert_eq!(state_name(b"not json"), None);
    }

    #[test]
    fn a_door_line_says_whether_its_port_is_held() {
        assert_eq!(
            Listening::of(
                br#"{"state":"port_in_use","port":23745,"listening":[],"cause":"EADDRINUSE"}"#
            ),
            Some(Listening {
                state: ListeningState::PortInUse,
                port: Some(23745),
            })
        );
        assert_eq!(
            Listening::of(br#"{"state":"closed","port":null}"#),
            Some(Listening {
                state: ListeningState::Closed,
                port: None,
            })
        );
        assert_eq!(Listening::of(br#"{"admission":"registered"}"#), None);
        assert_eq!(Listening::of(br#"{"state":"unreported"}"#), None);
        assert_eq!(Listening::of(b"not json"), None);
    }

    #[test]
    fn a_port_clash_is_kept_and_announced() {
        let agents = ExternalAgents::new(Arc::new(Diagnostics::default()));
        assert_eq!(agents.listening(), Listening::default());
        let root = std::env::temp_dir().join(format!("cadrumo-door-clash-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        let target = (
            Endpoint::of(&root).unwrap(),
            Cohort {
                product_version: "0.0.0".into(),
                authority_generation: None,
            },
        );
        let (announce, announced) = mpsc::channel();
        agents.start(clashing_door(), target, move || {
            let _ = announce.send(());
        });
        announced.recv_timeout(Duration::from_secs(30)).unwrap();
        assert_eq!(
            agents.listening(),
            Listening {
                state: ListeningState::PortInUse,
                port: Some(23745),
            }
        );
        agents.stop().unwrap();
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// A real child that reports its port taken and exits when its input closes.
    #[cfg(windows)]
    fn clashing_door() -> Command {
        crate::supervised::tests::powershell(
            "[Console]::Out.WriteLine('{\"state\":\"port_in_use\",\"port\":23745}'); \
             [Console]::Out.Flush(); [void][Console]::In.ReadToEnd()",
        )
    }

    #[cfg(unix)]
    fn clashing_door() -> Command {
        let mut command = Command::new("/bin/sh");
        command.args([
            "-c",
            r#"printf '{"state":"port_in_use","port":23745}\n'; /bin/cat >/dev/null"#,
        ]);
        command
    }

    /// A real child that answers each 32-byte record on its input with one
    /// state line and exits when its input closes.
    #[cfg(windows)]
    fn fake_door() -> Command {
        crate::supervised::tests::powershell(
            "$in = [Console]::OpenStandardInput(); $buffer = New-Object byte[] 32; \
             while ($true) { $read = 0; \
               while ($read -lt 32) { $count = $in.Read($buffer, $read, 32 - $read); \
                 if ($count -le 0) { exit 0 }; $read += $count }; \
               [Console]::Out.WriteLine('{\"admission\":\"registered\"}'); [Console]::Out.Flush() }",
        )
    }

    #[cfg(unix)]
    fn fake_door() -> Command {
        let mut command = Command::new("/bin/sh");
        command.args([
            "-c",
            r#"while :; do n=$(/usr/bin/head -c 32 | /usr/bin/wc -c); [ "$n" -eq 32 ] || exit 0; printf '{"admission":"registered"}\n'; done"#,
        ]);
        command
    }

    #[test]
    fn a_door_takes_one_secret_per_registration_and_stops_when_its_pipe_closes() {
        let diagnostics = Arc::new(Diagnostics::default());
        let mut door = Door::start(fake_door(), diagnostics.clone(), |_| {}).unwrap();
        // The stamp is the one the runtime reads for the same live process.
        assert_eq!(door.born, creation_stamp(door.process_id).unwrap());
        assert!(crate::supervised::tests::alive(door.process_id));
        let first = door.offer_secret().unwrap();
        let second = door.offer_secret().unwrap();
        assert_ne!(*first, *second, "each registration has a fresh secret");
        let process_id = door.process_id;
        let stopping = Instant::now();
        assert_eq!(door.stop().unwrap(), supervised::Ending::Exited(Some(0)));
        assert!(stopping.elapsed() < supervised::STOP_GRACE);
        assert!(!crate::supervised::tests::alive(process_id));
        let snapshot = diagnostics.snapshot(0);
        assert_eq!(snapshot.processes[0].role, ProcessRole::McpDoor);
    }

    #[test]
    fn stopping_the_application_stops_its_door_and_starts_none_again() {
        let agents = ExternalAgents::new(Arc::new(Diagnostics::default()));
        // A target nobody serves: the attach keeps trying until the stop.
        let root = std::env::temp_dir().join(format!("cadrumo-door-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        let target = (
            Endpoint::of(&root).unwrap(),
            Cohort {
                product_version: "0.0.0".into(),
                authority_generation: None,
            },
        );
        agents.start(fake_door(), target.clone(), || {});
        let process_id = lock(&agents.inner.door).as_ref().unwrap().process_id;
        // A second start, as a second launch would ask, starts no second door.
        agents.start(fake_door(), target.clone(), || {});
        assert_eq!(
            lock(&agents.inner.door).as_ref().unwrap().process_id,
            process_id
        );
        agents.stop().unwrap();
        assert!(!crate::supervised::tests::alive(process_id));
        assert!(lock(&agents.inner.attached).is_none());
        assert_eq!(agents.switch_off(), SwitchedOff::NotAttached);
        agents.start(fake_door(), target, || {});
        assert!(lock(&agents.inner.door).is_none());
        std::fs::remove_dir_all(&root).unwrap();
    }
}
