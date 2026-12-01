//! The desktop establishes verified supervision using the shared manager core.

use crate::environment::Launch;
use cadrumo_application::{
    child::ChildConfiguration,
    component::Cancellation,
    diagnostics::{Diagnostics, EventKind, HostOutcome, HostStage},
    error::application::{ApplicationError, ErrorCode, Operation, Result},
    installation::Selection,
};
// The catalogue manager dispatch is Windows-only; its pure parts are tested everywhere.
#[cfg(any(windows, test))]
use cadrumo_application::{
    installation::{DiscoveryContract, RegistrationHints},
    process::status::{ProcessPhase, ProcessRole},
};
use serde::{Deserialize, Serialize};
#[cfg(any(windows, test))]
use std::process::Stdio;
use std::{
    path::{Path, PathBuf},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    time::Duration,
};
use tauri::State;
#[cfg(any(windows, test))]
use tokio::io::AsyncReadExt;

mod observation;
pub use observation::{ManagerState, ManagerStatus};

/// The desktop's supervision host on this platform.
#[cfg(windows)]
type DesktopHost = cadrumo_manager::desktop_host::DesktopHost;
/// The desktop's supervision host on this platform.
#[cfg(any(target_os = "macos", target_os = "linux"))]
type DesktopHost = cadrumo_manager::posix_desktop_host::DesktopHost;

#[cfg(any(windows, test))]
const DISPATCH: &str = include_str!("python/manager_dispatch.py");
const STARTUP_TIMEOUT: Duration =
    Duration::from_secs(cadrumo_platform::DEFAULT_ORCHESTRATION_TIMEOUT_SECONDS);

async fn wait_for_readiness(
    ready: impl std::future::Future<Output = Result<()>>,
    startup_timeout: Duration,
) -> Result<()> {
    tokio::time::timeout(startup_timeout, ready)
        .await
        .map_err(|_| failure(ErrorCode::TimedOut).with_reason("runtime_timeout"))?
}

/// A requested stop ends the wait as an unavailable session; only an elapsed
/// deadline is a timeout, and the stop wins when both are ready.
async fn wait_for_readiness_or_stop(
    ready: impl std::future::Future<Output = Result<()>>,
    stopped: impl std::future::Future<Output = ()>,
    startup_timeout: Duration,
) -> Result<()> {
    tokio::select! {
        biased;
        () = stopped => Err(failure(ErrorCode::SessionUnavailable)),
        result = wait_for_readiness(ready, startup_timeout) => result,
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum StartOutcome {
    Dispatched,
    #[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
    Unsupported,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum InstallScope {
    User,
    Machine,
}

struct Attempt {
    outcome: Result<StartOutcome>,
    retry: bool,
}

pub struct ManagerStart {
    /// The package to supervise, or the reason this image does not supervise one.
    package_root: Result<std::result::Result<PathBuf, &'static str>>,
    child: ChildConfiguration,
    storage_root: PathBuf,
    diagnostics: Arc<Diagnostics>,
    attempt: Arc<tokio::sync::Mutex<Option<Attempt>>>,
    generation: AtomicU64,
    closed: Arc<AtomicBool>,
    cancellation: Arc<Cancellation>,
    spawn_fence: Arc<Mutex<()>>,
    closing: tokio::sync::Notify,
    /// Bumped on every supervision status change and at close, so watchers wait
    /// on it instead of polling the host.
    supervision: Arc<tokio::sync::watch::Sender<u64>>,
    observation: observation::Observer,
    #[cfg(any(windows, target_os = "macos", target_os = "linux"))]
    host: Mutex<Option<DesktopHost>>,
    /// Why the shared login session rule last refused this window's own process, if
    /// it did: no supervisor can exist for such a login, and the window says why.
    #[cfg(target_os = "linux")]
    login_refusal: Mutex<Option<cadrumo_manager::session_binding::Refusal>>,
}

impl ManagerStart {
    pub fn new(launch: &Launch) -> Self {
        Self {
            package_root: unmanaged(launch).map(|reason| match reason {
                None => Ok(launch.package_root.clone()),
                Some(reason) => Err(reason),
            }),
            child: launch.child.clone(),
            storage_root: launch.working_directory.clone(),
            diagnostics: launch.diagnostics.clone(),
            attempt: Arc::new(tokio::sync::Mutex::new(None)),
            generation: AtomicU64::new(0),
            closed: Arc::new(AtomicBool::new(false)),
            cancellation: Arc::new(Cancellation::default()),
            spawn_fence: Arc::new(Mutex::new(())),
            closing: tokio::sync::Notify::new(),
            supervision: Arc::new(tokio::sync::watch::Sender::new(0)),
            observation: observation::Observer::new(cfg!(any(
                windows,
                target_os = "macos",
                target_os = "linux"
            ))),
            #[cfg(any(windows, target_os = "macos", target_os = "linux"))]
            host: Mutex::new(None),
            #[cfg(target_os = "linux")]
            login_refusal: Mutex::new(None),
        }
    }

    /// Bind this window's own process to its login session under the shared rule, as
    /// the runtime will bind it, and keep the refusal so the sign-in status can say why.
    #[cfg(target_os = "linux")]
    pub async fn check_login(&self) -> Result<Option<cadrumo_manager::session_binding::Refusal>> {
        let refusal = tokio::task::spawn_blocking(login_refusal)
            .await
            .map_err(|_| failure(ErrorCode::Panic))?;
        *self
            .login_refusal
            .lock()
            .map_err(|_| failure(ErrorCode::LockPoisoned))? = refusal;
        Ok(refusal)
    }

    /// Whether the shared rule refused this window's login when it was last checked.
    pub fn login_refused(&self) -> bool {
        #[cfg(target_os = "linux")]
        {
            // A poisoned record cannot show the login was bound.
            match self.login_refusal.lock() {
                Ok(refusal) => refusal.is_some(),
                Err(_) => true,
            }
        }
        #[cfg(not(target_os = "linux"))]
        false
    }

    /// Concurrent callers share the initial attempt; retries are explicit.
    pub async fn start(self: &Arc<Self>, retry: bool) -> Result<StartOutcome> {
        self.start_with(retry, move |owner| async move {
            owner.dispatch(retry, true).await
        })
        .await
    }

    /// Health uses the same supervised fallback without installing or registering.
    pub async fn start_existing(self: &Arc<Self>) -> Result<StartOutcome> {
        self.start_with(false, move |owner| async move {
            owner.dispatch(false, false).await
        })
        .await
    }

    /// GUI startup and headless package acceptance use the same verified gate.
    pub async fn ensure_ready(
        self: &Arc<Self>,
        sign_in: &Arc<crate::shell::sign_in::SignIn>,
    ) -> Result<()> {
        // A login the shared rule refuses can have no supervisor: the window opens and
        // its sign-in status says why, instead of the launch failing.
        #[cfg(target_os = "linux")]
        if self.check_login().await?.is_some() {
            self.diagnostics
                .host_outcome(HostStage::Manager, HostOutcome::Unavailable);
            return Ok(());
        }
        let closing = self.closing.notified();
        tokio::pin!(closing);
        closing.as_mut().enable();
        let result = wait_for_readiness_or_stop(
            async {
                if self.start_existing().await? != StartOutcome::Dispatched {
                    return Err(failure(ErrorCode::ManagerUnavailable));
                }
                let mut supervision = self.supervision_changes();
                loop {
                    if self.closed.load(Ordering::Acquire) {
                        return Err(failure(ErrorCode::SessionUnavailable));
                    }
                    // Subscribed before reading, so a change meanwhile still wakes.
                    supervision.borrow_and_update();
                    let observed = sign_in.observation_changed();
                    if !self.supervision_status()? {
                        log::debug!("startup awaiting supervision");
                        supervision
                            .changed()
                            .await
                            .map_err(|_| failure(ErrorCode::ManagerUnavailable))?;
                        continue;
                    }
                    log::debug!("startup reading sign-in status");
                    let status = sign_in.read_status().await?;
                    log::debug!("startup sign-in status read");
                    if status.runtime_ready() && self.supervision_status()? {
                        self.diagnostics
                            .host_outcome(HostStage::Manager, HostOutcome::Ready);
                        return Ok(());
                    }
                    if status.runtime_available && status.refusal.is_some() {
                        return Err(failure(ErrorCode::ReadFailed));
                    }
                    tokio::select! {
                        changed = supervision.changed() => {
                            changed.map_err(|_| failure(ErrorCode::ManagerUnavailable))?;
                        }
                        () = observed => {}
                    }
                }
            },
            closing,
            STARTUP_TIMEOUT,
        )
        .await;
        if result
            .as_ref()
            .is_err_and(|error| error.reason.as_deref() == Some("runtime_timeout"))
        {
            self.close_checked()
                .await
                .map_err(|error| error.with_reason("runtime_timeout"))?;
        }
        result
    }

    /// An explicit scope never shares a different caller's installation decision.
    pub async fn install(self: &Arc<Self>, scope: InstallScope) -> Result<StartOutcome> {
        let previous = self.attempt.clone().lock_owned().await;
        if self.closed.load(Ordering::Acquire) {
            return Err(failure(ErrorCode::SessionUnavailable));
        }
        let owner = self.clone();
        let diagnostic_scope = match scope {
            InstallScope::User => {
                cadrumo_application::diagnostics::service::InstallationScope::User
            }
            InstallScope::Machine => {
                cadrumo_application::diagnostics::service::InstallationScope::Machine
            }
        };
        self.diagnostics.service(
            None,
            cadrumo_application::diagnostics::service::ServiceFact::ManagerInstallationStarted {
                scope: diagnostic_scope,
            },
        );
        tokio::spawn(async move {
            owner
                .complete_attempt(previous, false, async {
                    owner.stop_owned().await?;
                    let target = match owner.install_target(scope).await {
                        Ok(target) => target,
                        Err(error) => {
                            // Failed/cancelled optional installation restores GUI ownership.
                            if let Err(restored) = owner.dispatch(false, false).await {
                                owner.diagnostics.host_failure(HostStage::Manager, restored);
                            }
                            return Err(error);
                        }
                    };
                    drop(target);
                    owner.diagnostics.service(None, cadrumo_application::diagnostics::service::ServiceFact::ManagerInstallationCompleted { scope: diagnostic_scope });
                    owner.dispatch(false, false).await
                })
                .await
        })
        .await
        .map_err(|_| failure(ErrorCode::Panic))?
    }

    async fn start_with<F, Work>(self: &Arc<Self>, retry: bool, work: F) -> Result<StartOutcome>
    where
        F: FnOnce(Arc<Self>) -> Work + Send + 'static,
        Work: std::future::Future<Output = Result<StartOutcome>> + Send + 'static,
    {
        if self.closed.load(Ordering::Acquire) {
            return Err(failure(ErrorCode::SessionUnavailable));
        }
        let observed = self.generation.load(Ordering::Acquire);
        let previous = self.attempt.clone().lock_owned().await;
        if self.closed.load(Ordering::Acquire) {
            return Err(failure(ErrorCode::SessionUnavailable));
        }
        if let Some(attempt) = previous.as_ref()
            && (!retry || (attempt.retry && observed != self.generation.load(Ordering::Acquire)))
        {
            return attempt.outcome.clone();
        }
        let owner = self.clone();
        // The host owns settlement even if an IPC caller abandons its answer.
        tokio::spawn(async move {
            owner
                .complete_attempt(previous, retry, work(owner.clone()))
                .await
        })
        .await
        .map_err(|_| failure(ErrorCode::Panic))?
    }

    async fn complete_attempt(
        &self,
        mut previous: tokio::sync::OwnedMutexGuard<Option<Attempt>>,
        retry: bool,
        work: impl std::future::Future<Output = Result<StartOutcome>>,
    ) -> Result<StartOutcome> {
        self.diagnostics
            .host_event(EventKind::StageStarted, HostStage::Manager);
        if let Err(error) = self.observation.observe(ManagerState::Starting) {
            self.observation.observation_failed(error);
        }
        let outcome = work.await;
        match &outcome {
            Ok(StartOutcome::Dispatched) => self
                .diagnostics
                .host_outcome(HostStage::Manager, HostOutcome::Dispatched),
            #[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
            Ok(StartOutcome::Unsupported) => self
                .diagnostics
                .host_outcome(HostStage::Manager, HostOutcome::Unavailable),
            Err(_) => {}
        }
        match &outcome {
            #[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
            Ok(StartOutcome::Unsupported) => {
                if let Err(error) = self.observation.set_state(ManagerState::Unsupported) {
                    self.observation.observation_failed(error);
                }
            }
            Err(error) => self.report_failure(error.clone()),
            Ok(StartOutcome::Dispatched) => {}
        }
        *previous = Some(Attempt {
            outcome: outcome.clone(),
            retry,
        });
        self.generation.fetch_add(1, Ordering::Release);
        outcome
    }

    /// Fence requests, cancel verification and join its actual worker before host exit.
    /// Blocking OS calls themselves cannot be forcibly interrupted.
    /// No manager or runtime process handle is owned or stopped here.
    pub async fn close(&self) {
        if let Err(error) = self.close_checked().await {
            self.diagnostics.host_failure(HostStage::Shutdown, error);
        }
    }

    pub async fn close_checked(&self) -> Result<()> {
        if let Err(error) = self.observation.set_state(ManagerState::Stopping) {
            self.diagnostics
                .host_failure(HostStage::Shutdown, error.clone());
            self.observation.observation_failed(error);
        }
        self.observation.close();
        {
            let _fence = self
                .spawn_fence
                .lock()
                .unwrap_or_else(|error| error.into_inner());
            self.closed.store(true, Ordering::Release);
            self.cancellation.cancel();
        }
        self.closing.notify_waiters();
        self.supervision
            .send_modify(|count| *count = count.wrapping_add(1));
        let _settled = self.attempt.lock().await;
        let result = self.stop_owned().await;
        match &result {
            Ok(()) => {
                if let Err(error) = self.observation.set_state(ManagerState::Stopped) {
                    self.diagnostics
                        .host_failure(HostStage::Shutdown, error.clone());
                    self.observation.observation_failed(error);
                }
            }
            Err(error) => self.report_failure(error.clone()),
        }
        self.observation.close();
        result
    }

    /// Wait for this host's actual supervisor worker and owned runtime settlement.
    pub async fn stop_owned(&self) -> Result<()> {
        #[cfg(any(windows, target_os = "macos", target_os = "linux"))]
        {
            let host = self
                .host
                .lock()
                .map_err(|_| failure(ErrorCode::Panic))?
                .take();
            if let Some(host) = host {
                tokio::task::spawn_blocking(move || host.close())
                    .await
                    .map_err(|_| failure(ErrorCode::Panic))?
                    .map_err(|error| failure(ErrorCode::CleanupFailed).caused_by(error))?;
            }
        }
        Ok(())
    }

    /// Changes whenever the supervision status may have changed, or at close.
    pub fn supervision_changes(&self) -> tokio::sync::watch::Receiver<u64> {
        self.supervision.subscribe()
    }

    pub fn supervision_status(&self) -> Result<bool> {
        #[cfg(any(windows, target_os = "macos", target_os = "linux"))]
        {
            let host = self.host.lock().map_err(|_| {
                let error = failure(ErrorCode::LockPoisoned);
                self.observation.observation_failed(error.clone());
                error
            })?;
            let status = host.as_ref().map(DesktopHost::status);
            if status.is_none() {
                let previous = self
                    .observation
                    .status()
                    .inspect_err(|error| self.observation.observation_failed(error.clone()))?;
                if let Some(error) = previous.failure {
                    return Err(error);
                }
            }
            if status == Some(cadrumo_manager::ipc::Outcome::Unavailable) {
                let error = failure(ErrorCode::ManagerUnavailable);
                self.report_failure(error.clone());
                return Err(error);
            }
            use cadrumo_manager::ipc::Outcome;
            self.observation
                .observe(match status {
                    Some(Outcome::Running) => ManagerState::Ready,
                    Some(Outcome::Stopping) => ManagerState::Stopping,
                    Some(Outcome::Starting) | None => ManagerState::Starting,
                    _ => ManagerState::Waiting,
                })
                .inspect_err(|error| self.observation.observation_failed(error.clone()))?;
            Ok(status == Some(cadrumo_manager::ipc::Outcome::Running))
        }
        #[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
        Ok(false)
    }

    pub fn read_status(&self) -> Result<ManagerStatus> {
        if !self.is_closed() {
            // Terminal manager failure is a status; observer failure remains an error.
            if let Err(error) = self.supervision_status()
                && error.code == ErrorCode::LockPoisoned
            {
                return Err(error);
            }
        }
        self.observation.status()
    }

    pub fn report_failure(&self, error: ApplicationError) {
        let changed = self.observation.status().ok().is_none_or(|status| {
            status.failure.as_ref().is_none_or(|previous| {
                previous.code != error.code
                    || previous.operation != error.operation
                    || previous.io_kind != error.io_kind
                    || previous.os_code != error.os_code
            })
        });
        if changed {
            self.diagnostics
                .host_failure(HostStage::Manager, error.clone());
        }
        if error.code == ErrorCode::LockPoisoned {
            self.observation.observation_failed(error);
        } else {
            self.observation.failed(error);
        }
    }

    pub fn is_closed(&self) -> bool {
        self.closed.load(Ordering::Acquire)
    }

    async fn dispatch(&self, _retry: bool, _provision: bool) -> Result<StartOutcome> {
        #[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
        {
            return Ok(StartOutcome::Unsupported);
        }
        #[cfg(target_os = "linux")]
        if let Some(refusal) = self.check_login().await? {
            return Err(failure(ErrorCode::SessionUnavailable).with_reason(refusal.code()));
        }
        #[cfg(any(windows, target_os = "macos", target_os = "linux"))]
        {
            let package_root = self
                .package_root
                .as_ref()
                .map_err(Clone::clone)?
                .as_ref()
                .map_err(|reason| failure(ErrorCode::ManagerUnavailable).with_reason(reason))?
                .clone();
            #[cfg(windows)]
            let default_root =
                cadrumo_manager::supervision::environment::ManagedLocations::for_host(
                    &std::env::current_exe()
                        .map_err(|error| failure(ErrorCode::EnvironmentFailed).caused_by(error))?,
                    &package_root,
                    &self.storage_root,
                )
                .map_err(|error| failure(ErrorCode::EnvironmentFailed).caused_by(error))?
                .is_default_root();
            if _retry {
                let finished = self
                    .host
                    .lock()
                    .map_err(|_| failure(ErrorCode::Panic))?
                    .as_ref()
                    .is_some_and(DesktopHost::finished);
                if finished {
                    // A failed worker has already drained its owned runtime. Retain
                    // its failure evidence, then allow an explicit retry to re-admit.
                    if let Err(error) = self.stop_owned().await {
                        self.diagnostics.host_failure(HostStage::Manager, error);
                    }
                    cadrumo_manager::failed_versions::FailedVersions::retry(&self.storage_root)
                        .map_err(|error| failure(ErrorCode::ManagerUnavailable).caused_by(error))?;
                }
            }
            // Recheck package bytes on every actual attempt, off the GUI/runtime thread.
            #[cfg(windows)]
            let manager = self
                .activate_installed(default_root, package_root.clone(), _retry)
                .await?;
            // The installed manager starts at login on its own; the desktop never starts
            // it, and reaches it only at an exact image of its own package.
            #[cfg(any(target_os = "macos", target_os = "linux"))]
            let manager = None;
            let mut host = self.host.lock().map_err(|_| failure(ErrorCode::Panic))?;
            if let Some(host) = host.as_ref() {
                if _retry {
                    host.retry()
                        .map_err(|error| failure(ErrorCode::ManagerUnavailable).caused_by(error))?;
                }
            } else {
                let started = DesktopHost::start(
                    &package_root,
                    &self.storage_root,
                    manager,
                    self.diagnostics.clone(),
                )
                .map_err(|error| failure(ErrorCode::ManagerUnavailable).caused_by(error))?;
                let supervision = self.supervision.clone();
                started.notify_with(Arc::new(move || {
                    supervision.send_modify(|count| *count = count.wrapping_add(1));
                }));
                *host = Some(started);
                // Changes before the notify was installed are read by this bump.
                self.supervision
                    .send_modify(|count| *count = count.wrapping_add(1));
            }
            Ok(StartOutcome::Dispatched)
        }
    }

    #[cfg(any(windows, test))]
    async fn activate_installed(
        &self,
        default_root: bool,
        discovery_package: PathBuf,
        retry: bool,
    ) -> Result<Option<PathBuf>> {
        if !default_root {
            // A selected isolated root has its own supervisor claim and endpoint.
            // Never activate a catalogue manager against the real user's root.
            return Ok(None);
        }
        let selected = self
            .resolve_with(move |cancellation| target(&discovery_package, &cancellation))
            .await;
        Ok(match selected {
            Ok(target) => {
                let manager = target.manager.clone();
                // Dispatch is only an activation attempt; embedded arbitration
                // verifies the manager endpoint and takes over when it is absent.
                if let Err(error) = self.dispatch_target(target, retry).await {
                    self.diagnostics.host_failure(HostStage::Manager, error);
                }
                Some(manager)
            }
            Err(_) => None,
        })
    }

    async fn install_target(&self, scope: InstallScope) -> Result<Selection> {
        let Ok(package) = self.package_root.as_ref().map_err(Clone::clone)? else {
            return Err(installation_failure(ErrorCode::InstallationRefused));
        };
        let package = package.clone();
        let temporary = self
            .child
            .environment()
            .iter()
            .find(|(name, _)| name.to_string_lossy().eq_ignore_ascii_case("TEMP"))
            .map(|(_, value)| PathBuf::from(value))
            .ok_or_else(|| installation_failure(ErrorCode::EnvironmentFailed))?;
        let closed = self.closed.clone();
        let fence = self.spawn_fence.clone();
        self.resolve_with(move |_| install_package(&package, scope, &temporary, &closed, &fence))
            .await
    }

    #[cfg(any(windows, test))]
    async fn dispatch_target(&self, target: Selection, retry: bool) -> Result<StartOutcome> {
        if self.closed.load(Ordering::Acquire) {
            return Err(failure(ErrorCode::SessionUnavailable));
        }
        let outcome = self
            .run_dispatch(self.dispatch_command(&target, retry), STARTUP_TIMEOUT)
            .await;
        drop(target);
        outcome
    }

    #[cfg(any(windows, test))]
    fn dispatch_command(&self, target: &Selection, retry: bool) -> tokio::process::Command {
        let mut command = tokio::process::Command::from(self.child.command());
        command
            .args(["-I", "-c", DISPATCH])
            .arg(if retry {
                &target.manager
            } else {
                &target.entrypoint
            })
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        if retry {
            command.arg("--retry");
        }
        #[cfg(windows)]
        command.creation_flags(0x0800_0000);
        command
    }

    async fn resolve_with<F, T>(&self, inspect: F) -> Result<T>
    where
        F: FnOnce(Arc<Cancellation>) -> Result<T> + Send + 'static,
        T: Send + 'static,
    {
        if self.closed.load(Ordering::Acquire) {
            return Err(failure(ErrorCode::SessionUnavailable));
        }
        let cancellation = self.cancellation.clone();
        // The owned attempt awaits this handle fully, even if its IPC caller is
        // dropped. Close cancels first and then waits that same attempt to settle.
        let target = tokio::task::spawn_blocking(move || inspect(cancellation))
            .await
            .map_err(|_| failure(ErrorCode::Panic))??;
        if self.closed.load(Ordering::Acquire) {
            return Err(failure(ErrorCode::SessionUnavailable));
        }
        Ok(target)
    }

    #[cfg(any(windows, test))]
    async fn run_dispatch(
        &self,
        mut command: tokio::process::Command,
        startup_timeout: Duration,
    ) -> Result<StartOutcome> {
        let timeout_deadline = tokio::time::Instant::now() + startup_timeout;
        let closing = self.closing.notified();
        tokio::pin!(closing);
        closing.as_mut().enable();
        let spawned = {
            let _fence = self
                .spawn_fence
                .lock()
                .map_err(|_| failure(ErrorCode::Panic))?;
            if self.closed.load(Ordering::Acquire) {
                return Err(failure(ErrorCode::SessionUnavailable));
            }
            cadrumo_application::process::creation::run(|| command.spawn())
        };
        let mut child = spawned.map_err(|error| {
            let error = failure(ErrorCode::ManagerDispatchFailed).caused_by(error);
            self.diagnostics
                .spawn_failure(ProcessRole::ManagerDispatch, error.clone());
            error
        })?;
        let id = self.diagnostics.start(
            child.id().ok_or_else(|| failure(ErrorCode::SpawnFailed))?,
            ProcessRole::ManagerDispatch,
        );
        let mut recorded_exit = false;
        let read = tokio::time::timeout_at(timeout_deadline, async {
            let mut stdout = child
                .stdout
                .take()
                .ok_or_else(|| failure(ErrorCode::ReadFailed))?
                .take(4097);
            let mut bytes = Vec::new();
            stdout
                .read_to_end(&mut bytes)
                .await
                .map_err(|error| failure(ErrorCode::ReadFailed).caused_by(error))?;
            if bytes.len() > 4096 {
                return Err(failure(ErrorCode::OutputLimit));
            }
            let status = child
                .wait()
                .await
                .map_err(|error| failure(ErrorCode::CleanupFailed).caused_by(error))?;
            self.diagnostics
                .finish(id, status.code(), ProcessPhase::Exited);
            recorded_exit = true;
            decode(&bytes, status.success())
        });
        let result = tokio::select! {
            biased;
            _ = &mut closing => Ok(Err(failure(ErrorCode::SessionUnavailable))),
            result = read => result,
        };
        match result {
            Ok(Ok(outcome)) => Ok(outcome),
            other => {
                let error = match other {
                    Ok(Err(error)) => error,
                    _ => failure(ErrorCode::TimedOut).with_reason("runtime_timeout"),
                };
                self.diagnostics.failure_for(id, error.clone());
                let cleanup: Result<()> = async {
                    if recorded_exit {
                        return Ok(());
                    }
                    let (status, phase) = match child
                        .try_wait()
                        .map_err(|error| failure(ErrorCode::CleanupFailed).caused_by(error))?
                    {
                        Some(status) => (status, ProcessPhase::Exited),
                        None => {
                            child.kill().await.map_err(|error| {
                                failure(ErrorCode::CleanupFailed).caused_by(error)
                            })?;
                            (
                                child.wait().await.map_err(|error| {
                                    failure(ErrorCode::CleanupFailed).caused_by(error)
                                })?,
                                ProcessPhase::Terminated,
                            )
                        }
                    };
                    self.diagnostics.finish(id, status.code(), phase);
                    Ok(())
                }
                .await;
                if let Err(cleanup_error) = cleanup {
                    self.diagnostics.failure_for(id, cleanup_error);
                }
                Err(error)
            }
        }
    }
}

fn failure(code: ErrorCode) -> ApplicationError {
    ApplicationError::new(code, Operation::Manager)
}

fn installation_failure(code: ErrorCode) -> ApplicationError {
    ApplicationError::new(code, Operation::Installation)
}

#[cfg(windows)]
fn install_package(
    package: &Path,
    scope: InstallScope,
    temporary: &Path,
    closed: &AtomicBool,
    fence: &Mutex<()>,
) -> Result<Selection> {
    use cadrumo_installer::{
        admission::Scope,
        runner::bootstrap::{self, Failure},
    };
    if !cadrumo_platform::desktop::available() {
        return Err(installation_failure(ErrorCode::SessionUnavailable));
    }
    let contract: DiscoveryContract =
        serde_json::from_str(include_str!(concat!(env!("OUT_DIR"), "/contract.json"))).map_err(
            |error| installation_failure(ErrorCode::InstallationRefused).caused_by(error),
        )?;
    let scope = match scope {
        InstallScope::User => Scope::User,
        InstallScope::Machine => Scope::Machine,
    };
    bootstrap::install(package, &contract, scope, temporary, || {
        let guard = fence.lock().map_err(|_| Failure::NativeFailed)?;
        if closed.load(Ordering::Acquire) {
            return Err(Failure::Cancelled);
        }
        Ok(guard)
    })
    .map_err(|error| {
        installation_failure(match error {
            Failure::KitUnavailable => ErrorCode::InstallationUnavailable,
            Failure::KitRefused => ErrorCode::InstallationRefused,
            Failure::Cancelled => ErrorCode::InstallationCancelled,
            Failure::NativeFailed => ErrorCode::InstallationFailed,
            Failure::PublicationUnconfirmed => ErrorCode::InstallationUnsettled,
        })
    })
}

#[cfg(not(windows))]
fn install_package(
    _: &Path,
    _: InstallScope,
    _: &Path,
    _: &AtomicBool,
    _: &Mutex<()>,
) -> Result<Selection> {
    Err(installation_failure(ErrorCode::UnsupportedPlatform))
}

#[cfg(any(windows, test))]
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct DispatchReply {
    dispatched: bool,
    os_code: Option<i32>,
}

#[cfg(any(windows, test))]
fn decode(bytes: &[u8], success: bool) -> Result<StartOutcome> {
    let reply: DispatchReply =
        serde_json::from_slice(bytes).map_err(|_| failure(ErrorCode::ManagerDispatchFailed))?;
    if success && reply.dispatched && reply.os_code.is_none() {
        return Ok(StartOutcome::Dispatched);
    }
    let error = failure(ErrorCode::ManagerDispatchFailed);
    Err(match reply.os_code {
        Some(code) => error.caused_by(std::io::Error::from_raw_os_error(code)),
        None => error,
    })
}

#[cfg(any(windows, test))]
fn target(package_root: &Path, cancellation: &Cancellation) -> Result<Selection> {
    let contract: DiscoveryContract =
        serde_json::from_str(include_str!(concat!(env!("OUT_DIR"), "/contract.json")))
            .map_err(|error| failure(ErrorCode::PackageUnavailable).caused_by(error))?;
    #[cfg(windows)]
    let native = cadrumo_platform::installation::manager_entry_points(
        &contract.installation_identity.application_id,
    )
    .map_err(|error| failure(ErrorCode::PackageUnavailable).caused_by(error))?;
    #[cfg(windows)]
    let registered = RegistrationHints {
        this_user: native.this_user.as_deref(),
        all_users: native.all_users.as_deref(),
    };
    #[cfg(not(windows))]
    let registered = RegistrationHints::default();
    target_from(package_root, &contract, &registered, cancellation)
}

#[cfg(any(windows, test))]
fn target_from(
    package_root: &Path,
    contract: &DiscoveryContract,
    registered: &RegistrationHints<'_>,
    cancellation: &Cancellation,
) -> Result<Selection> {
    let member = contract
        .manager_member()
        .map_err(|error| failure(ErrorCode::PackageUnavailable).caused_by(error))?;
    contract
        .discover_cancellable(&member.under(package_root), registered, cancellation)
        .map_err(|error| match error {
            cadrumo_application::error::Error::Cancelled => failure(ErrorCode::SessionUnavailable),
            error => failure(ErrorCode::PackageUnavailable).caused_by(error),
        })
}

/// Why this image supervises no package: only the packaged image of the selected
/// package, serving that package's own resolved storage root, supervises.
#[cfg(any(windows, target_os = "macos", target_os = "linux"))]
fn unmanaged(launch: &Launch) -> Result<Option<&'static str>> {
    use cadrumo_platform::storage;
    if storage::authority_override_present(std::env::vars_os()) {
        return Err(failure(ErrorCode::EnvironmentFailed));
    }
    let executable = std::env::current_exe()
        .map_err(|error| failure(ErrorCode::EnvironmentFailed).caused_by(error))?;
    let package =
        storage::Package::locate(&executable).map_err(|_| failure(ErrorCode::EnvironmentFailed))?;
    if !package.packaged {
        return Ok(Some("image_not_installed"));
    }
    let actual_package = std::fs::canonicalize(&package.root)
        .map_err(|error| failure(ErrorCode::PackageUnavailable).caused_by(error))?;
    let selected_package = std::fs::canonicalize(&launch.package_root)
        .map_err(|error| failure(ErrorCode::PackageUnavailable).caused_by(error))?;
    if actual_package != selected_package {
        return Ok(Some("image_outside_selected_package"));
    }
    let resolved =
        storage::resolve_storage_root().map_err(|_| failure(ErrorCode::EnvironmentFailed))?;
    let own_root = std::fs::canonicalize(&resolved.root)
        .map_err(|error| failure(ErrorCode::EnvironmentFailed).caused_by(error))?
        == std::fs::canonicalize(&launch.working_directory)
            .map_err(|error| failure(ErrorCode::EnvironmentFailed).caused_by(error))?;
    Ok((!own_root).then_some("storage_root_not_package_root"))
}

/// Why the shared rule refuses to bind this process to a login session, if it does.
#[cfg(target_os = "linux")]
fn login_refusal() -> Option<cadrumo_manager::session_binding::Refusal> {
    cadrumo_manager::session::ManagerSession::current()
        .err()
        .map(|error| {
            cadrumo_manager::linux::login::refusal(&error)
                .unwrap_or(cadrumo_manager::session_binding::Refusal::LookupFailed)
        })
}

#[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
fn unmanaged(_: &Launch) -> Result<Option<&'static str>> {
    Ok(Some("unsupported_platform"))
}

pub fn commands<R: tauri::Runtime>() -> crate::app::Commands<R> {
    crate::app::commands![
        manager_start,
        manager_install,
        manager_status,
        manager_subscribe,
        manager_unsubscribe
    ]
}

#[tauri::command]
fn manager_status(state: State<'_, Arc<ManagerStart>>) -> Result<ManagerStatus> {
    state.read_status()
}

#[tauri::command]
fn manager_subscribe(
    state: State<'_, Arc<ManagerStart>>,
    updates: tauri::ipc::Channel<observation::Signal>,
) -> Result<u32> {
    state.read_status()?;
    state.observation.subscribe(updates)
}

#[tauri::command]
fn manager_unsubscribe(state: State<'_, Arc<ManagerStart>>, subscription: u32) -> Result<()> {
    state.observation.unsubscribe(subscription)
}

#[tauri::command]
async fn manager_start(state: State<'_, Arc<ManagerStart>>) -> Result<StartOutcome> {
    state.start(true).await
}

#[tauri::command]
async fn manager_install(
    state: State<'_, Arc<ManagerStart>>,
    scope: InstallScope,
) -> Result<StartOutcome> {
    state.install(scope).await
}

#[cfg(test)]
#[path = "manager/tests.rs"]
mod tests;

#[cfg(all(test, windows))]
#[path = "manager/package_tests.rs"]
mod package_tests;
