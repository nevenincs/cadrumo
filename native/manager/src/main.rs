//! Entrypoint of the per-user runtime manager image.
//!
//! Package verification and ownership precede runtime supervision.
#![windows_subsystem = "windows"]

use cadrumo_application::diagnostics::{DiagnosticSource, Diagnostics, panic};
#[cfg(any(windows, target_os = "macos", target_os = "linux"))]
use cadrumo_application::diagnostics::{EventKind, HostOutcome, HostStage};
use cadrumo_manager::{
    identity,
    invocation::{Intent, Invocation},
};
use std::{
    env,
    io::{self, Write},
    process::ExitCode,
    sync::Arc,
};

const USAGE_ERROR: u8 = 2;
const STARTUP_FAILED: u8 = 69;

// The manager component's build identity belongs to this image alone: the library the desktop
// links never reads it, so a manager change never rebuilds the desktop.
/// Build id of the manager component, `YYYYMMDD` and an iteration; it changes only when the
/// manager's inputs do.
const BUILD_ID: &str = env!(
    "CADRUMO_MANAGER_BUILD_ID",
    "CADRUMO_MANAGER_BUILD_ID must come from the manager component's build identity"
);
/// Per-build-directory sequence of that identity, the fourth Windows file-version field.
const BUILD_SEQUENCE: &str = env!(
    "CADRUMO_MANAGER_BUILD_SEQUENCE",
    "CADRUMO_MANAGER_BUILD_SEQUENCE must come from the manager component's build identity"
);
/// `{VERSION}+{BUILD_ID}`, with a `.debug` suffix for a debug build.
const DISPLAY_VERSION: &str = env!("CADRUMO_DISPLAY_VERSION");
const _: () = assert!(
    !BUILD_ID.is_empty() && !BUILD_SEQUENCE.is_empty(),
    "the manager component's build identity is empty"
);

fn start(
    diagnostics: Arc<Diagnostics>,
    breakaway_attempted: bool,
    intent: Intent,
    designation: Option<cadrumo_manager::cutover::Designation>,
) -> ExitCode {
    #[cfg(windows)]
    diagnostics.host_event(EventKind::HostStarted, HostStage::Admission);
    #[cfg(windows)]
    diagnostics.host_event(EventKind::StageStarted, HostStage::Admission);
    #[cfg(windows)]
    diagnostics.host_outcome(HostStage::Admission, HostOutcome::Ready);
    #[cfg(windows)]
    match run_windows(
        breakaway_attempted,
        intent,
        designation,
        diagnostics.clone(),
    ) {
        Ok(()) => {
            diagnostics.host_stopped(0);
            ExitCode::SUCCESS
        }
        Err(error) => {
            use cadrumo_application::error::application::{ApplicationError, ErrorCode, Operation};
            diagnostics.failure(
                ApplicationError::new(ErrorCode::ManagerUnavailable, Operation::Manager)
                    .caused_by(error),
            );
            diagnostics.host_stopped(i32::from(STARTUP_FAILED));
            let _ = writeln!(io::stderr(), "manager_startup_failed");
            cadrumo_manager::windows_lifecycle::show_startup_failure();
            ExitCode::from(STARTUP_FAILED)
        }
    }
    #[cfg(target_os = "macos")]
    {
        let _ = breakaway_attempted;
        diagnostics.host_event(EventKind::HostStarted, HostStage::Admission);
        // A cutover designation needs a versioned installation to hand over to.
        if designation.is_some() {
            diagnostics.host_outcome(HostStage::Admission, HostOutcome::Unavailable);
            diagnostics.host_stopped(i32::from(STARTUP_FAILED));
            let _ = writeln!(io::stderr(), "manager_cutover_unavailable");
            return ExitCode::from(STARTUP_FAILED);
        }
        diagnostics.host_outcome(HostStage::Admission, HostOutcome::Ready);
        match run_macos(intent, diagnostics.clone()) {
            Ok(()) => {
                diagnostics.host_stopped(0);
                ExitCode::SUCCESS
            }
            Err(error) => {
                use cadrumo_application::error::application::{
                    ApplicationError, ErrorCode, Operation,
                };
                diagnostics.failure(
                    ApplicationError::new(ErrorCode::ManagerUnavailable, Operation::Manager)
                        .caused_by(error),
                );
                diagnostics.host_stopped(i32::from(STARTUP_FAILED));
                let _ = writeln!(io::stderr(), "manager_startup_failed");
                ExitCode::from(STARTUP_FAILED)
            }
        }
    }
    #[cfg(target_os = "linux")]
    {
        let _ = breakaway_attempted;
        diagnostics.host_event(EventKind::HostStarted, HostStage::Admission);
        // A cutover designation needs a versioned installation to hand over to.
        if designation.is_some() {
            diagnostics.host_outcome(HostStage::Admission, HostOutcome::Unavailable);
            diagnostics.host_stopped(i32::from(STARTUP_FAILED));
            let _ = writeln!(io::stderr(), "manager_cutover_unavailable");
            return ExitCode::from(STARTUP_FAILED);
        }
        diagnostics.host_outcome(HostStage::Admission, HostOutcome::Ready);
        match run_linux(intent, diagnostics.clone()) {
            Ok(()) => {
                diagnostics.host_stopped(0);
                ExitCode::SUCCESS
            }
            Err(error) => {
                use cadrumo_application::error::application::{
                    ApplicationError, ErrorCode, Operation,
                };
                diagnostics.failure(
                    ApplicationError::new(ErrorCode::ManagerUnavailable, Operation::Manager)
                        .caused_by(error),
                );
                diagnostics.host_stopped(i32::from(STARTUP_FAILED));
                let _ = writeln!(io::stderr(), "manager_startup_failed");
                ExitCode::from(STARTUP_FAILED)
            }
        }
    }
    #[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
    {
        let _ = (diagnostics, breakaway_attempted, intent, designation);
        let _ = writeln!(io::stderr(), "manager_platform_unavailable");
        ExitCode::from(STARTUP_FAILED)
    }
}

/// How long a host whose event loop returned keeps polling its supervisor to settlement.
#[cfg(any(target_os = "macos", target_os = "linux"))]
const SETTLEMENT_BOUND: std::time::Duration = std::time::Duration::from_secs(30);

/// The Linux manager: the session's owner serves the manager socket and supervises the
/// runtime until its login session ends. Login start and a tray menu are not composed here.
#[cfg(target_os = "linux")]
fn run_linux(intent: Intent, diagnostics: Arc<Diagnostics>) -> io::Result<()> {
    use cadrumo_application::error::application::{ErrorCode, Operation};
    use cadrumo_manager::{
        background::Background,
        diagnostics::{configure, inspection_failed, stage},
        installed::InstalledRuntime,
        linux::{
            host::Host,
            ipc,
            lifecycle::{Termination, activity},
        },
        preferences::Preferences,
        session::{
            ManagerSession,
            instance::{claim_session, manager_id},
            ownership::StartKind,
        },
        supervision::environment::ManagedLocations,
    };
    let executable = env::current_exe()?;
    let locations = stage(
        &diagnostics,
        HostStage::Package,
        ErrorCode::PackageUnavailable,
        Operation::Manager,
        || ManagedLocations::resolve(&executable),
    )?;
    let manager_id = stage(
        &diagnostics,
        HostStage::Storage,
        ErrorCode::EnvironmentFailed,
        Operation::Manager,
        || manager_id(locations.storage_root()),
    )?;
    let Some(session_lock) = stage(
        &diagnostics,
        HostStage::Instance,
        ErrorCode::InstanceLockForeign,
        Operation::Manager,
        || claim_session(&manager_id, std::time::Duration::ZERO),
    )?
    else {
        diagnostics.host_outcome(HostStage::Instance, HostOutcome::AlreadyRunning);
        if let Some(request) = intent.existing_request() {
            // The session's core may be hosted by this package's desktop instead.
            let response = ipc::request_host(&manager_id, locations.package_root(), &request)?;
            if intent == Intent::Retry
                && response.outcome != cadrumo_manager::ipc::Outcome::ReEvaluated
            {
                return Err(io::ErrorKind::WouldBlock.into());
            }
        }
        return Ok(());
    };
    configure(&locations, &diagnostics);
    if intent == Intent::Retry {
        // Only an admitted session owner may clear failures for a fresh launch.
        // Existing owners receive Retry over their authenticated IPC instead.
        cadrumo_manager::failed_versions::FailedVersions::retry(locations.storage_root())?;
    }
    let preferences = Preferences::read(locations.storage_root())?;
    if matches!(intent, Intent::SignIn | Intent::Recovery) && !preferences.start_at_sign_in {
        return Ok(());
    }
    let termination = Termination::install()?;
    let server = ipc::Server::bind_installed(locations.package_root(), &session_lock)?;
    diagnostics.host_event(EventKind::StageStarted, HostStage::Package);
    let installed = InstalledRuntime::inspect(&locations)
        .map_err(|error| inspection_failed(&diagnostics, error))?;
    diagnostics.host_outcome(HostStage::Package, HostOutcome::Ready);
    let session = stage(
        &diagnostics,
        HostStage::Session,
        ErrorCode::SessionUnavailable,
        Operation::Manager,
        ManagerSession::current,
    )?;
    let background = Background::new(
        installed,
        session,
        activity,
        diagnostics.clone(),
        match intent {
            Intent::SignIn => StartKind::SignIn,
            Intent::Recovery => StartKind::Recovery,
            Intent::Manual | Intent::Retry => StartKind::Manual,
        },
    )?;
    Host::new(background, session_lock, server, termination).run(SETTLEMENT_BOUND)
}

#[cfg(target_os = "macos")]
fn run_macos(intent: Intent, diagnostics: Arc<Diagnostics>) -> io::Result<()> {
    use cadrumo_application::error::application::{ErrorCode, Operation};
    use cadrumo_manager::{
        background::Background,
        diagnostics::{configure, inspection_failed, stage},
        installed::InstalledRuntime,
        macos::{
            activity, ipc,
            lifecycle::appkit::Host,
            menu::{Controller, effects::PackageEffects},
        },
        preferences::Preferences,
        session::{
            ManagerSession,
            instance::{claim_session, manager_id},
            ownership::StartKind,
        },
        strings::Strings,
        supervision::environment::ManagedLocations,
    };
    use objc2_foundation::MainThreadMarker;
    let mtm =
        MainThreadMarker::new().ok_or_else(|| io::Error::other("manager_main_thread_required"))?;
    let executable = env::current_exe()?;
    let locations = stage(
        &diagnostics,
        HostStage::Package,
        ErrorCode::PackageUnavailable,
        Operation::Manager,
        || ManagedLocations::resolve(&executable),
    )?;
    let manager_id = stage(
        &diagnostics,
        HostStage::Storage,
        ErrorCode::EnvironmentFailed,
        Operation::Manager,
        || manager_id(locations.storage_root()),
    )?;
    let Some(session_lock) = stage(
        &diagnostics,
        HostStage::Instance,
        ErrorCode::InstanceLockForeign,
        Operation::Manager,
        || claim_session(&manager_id, std::time::Duration::ZERO),
    )?
    else {
        diagnostics.host_outcome(HostStage::Instance, HostOutcome::AlreadyRunning);
        if let Some(request) = intent.existing_request() {
            // The session's core may be hosted by this package's desktop instead.
            let response = ipc::request_host(&manager_id, locations.package_root(), &request)?;
            if intent == Intent::Retry
                && response.outcome != cadrumo_manager::ipc::Outcome::ReEvaluated
            {
                return Err(io::ErrorKind::WouldBlock.into());
            }
        }
        return Ok(());
    };
    configure(&locations, &diagnostics);
    if intent == Intent::Retry {
        // Only an admitted session owner may clear failures for a fresh launch.
        // Existing owners receive Retry over their authenticated IPC instead.
        cadrumo_manager::failed_versions::FailedVersions::retry(locations.storage_root())?;
    }
    let preferences = Preferences::read(locations.storage_root())?;
    if matches!(intent, Intent::SignIn | Intent::Recovery) && !preferences.start_at_sign_in {
        return Ok(());
    }
    let effects = PackageEffects::new(&locations)?;
    // Login start is a convenience: a refused registration never stops supervision, and
    // the menu row still reports the stored preference.
    let _ = effects.reconcile_login(preferences);
    let server = ipc::Server::bind_installed(locations.package_root(), &session_lock)?;
    diagnostics.host_event(EventKind::StageStarted, HostStage::Package);
    let installed = InstalledRuntime::inspect(&locations)
        .map_err(|error| inspection_failed(&diagnostics, error))?;
    diagnostics.host_outcome(HostStage::Package, HostOutcome::Ready);
    let session = stage(
        &diagnostics,
        HostStage::Session,
        ErrorCode::SessionUnavailable,
        Operation::Manager,
        ManagerSession::current,
    )?;
    let background = Background::new(
        installed,
        session,
        activity::activity,
        diagnostics.clone(),
        match intent {
            Intent::SignIn => StartKind::SignIn,
            Intent::Recovery => StartKind::Recovery,
            Intent::Manual | Intent::Retry => StartKind::Manual,
        },
    )?;
    let menu = Controller::new(Strings::current()?, preferences, Box::new(effects));
    diagnostics.host_event(EventKind::StageStarted, HostStage::Window);
    // AppKit ends the process itself once the host may finish; a return is a failure
    // whose custody is settled before the session lock is released.
    let failure = Host::new(background, session_lock, server, menu).run(mtm);
    if !failure.host.settle(SETTLEMENT_BOUND) {
        diagnostics.host_failure(
            HostStage::Window,
            cadrumo_application::error::application::ApplicationError::new(
                ErrorCode::ManagerUnavailable,
                Operation::Manager,
            ),
        );
    }
    Err(failure.error)
}

#[cfg(windows)]
fn run_windows(
    breakaway_attempted: bool,
    intent: Intent,
    designation: Option<cadrumo_manager::cutover::Designation>,
    diagnostics: Arc<Diagnostics>,
) -> io::Result<()> {
    use cadrumo_application::error::application::{ErrorCode, Operation};
    use cadrumo_manager::{
        background::Background,
        diagnostics::{configure, inspection_failed, stage},
        installation::DispatchOutcome,
        installed::InstalledRuntime,
        session::{
            ManagerSession,
            instance::{claim_session, manager_id},
        },
        windows_lifecycle,
    };
    if stage(
        &diagnostics,
        HostStage::JobEscape,
        ErrorCode::ManagerUnavailable,
        Operation::Manager,
        || windows_lifecycle::escape_job(breakaway_attempted || designation.is_some(), intent),
    )? {
        diagnostics.host_outcome(HostStage::JobEscape, HostOutcome::Dispatched);
        return Ok(());
    }
    let (installation, successor) = if let Some(designation) = designation {
        let admitted = cadrumo_manager::successor::windows::admit(designation)?;
        (
            admitted.installation,
            Some((admitted.permit, admitted.reporter)),
        )
    } else {
        let installation = match stage(
            &diagnostics,
            HostStage::Package,
            ErrorCode::PackageUnavailable,
            Operation::Manager,
            || cadrumo_manager::installation::dispatch_newest(&env::current_exe()?, intent),
        )? {
            DispatchOutcome::Dispatched => {
                diagnostics.host_outcome(HostStage::Package, HostOutcome::Dispatched);
                return Ok(());
            }
            DispatchOutcome::Current(installation) => installation,
        };
        (installation, None)
    };
    let manager_id = stage(
        &diagnostics,
        HostStage::Storage,
        ErrorCode::EnvironmentFailed,
        Operation::Manager,
        || manager_id(installation.locations().storage_root()),
    )?;
    let Some(session_lock) = stage(
        &diagnostics,
        HostStage::Instance,
        ErrorCode::InstanceLockForeign,
        Operation::Manager,
        || claim_session(&manager_id, std::time::Duration::ZERO),
    )?
    else {
        diagnostics.host_outcome(HostStage::Instance, HostOutcome::AlreadyRunning);
        if successor.is_some() {
            return Err(io::ErrorKind::WouldBlock.into());
        }
        if let Some(request) = intent.existing_request() {
            let response = cadrumo_manager::ipc::windows::request_host(
                &manager_id,
                &env::current_exe()?,
                &request,
            )?;
            if intent == Intent::Retry
                && response.outcome != cadrumo_manager::ipc::Outcome::ReEvaluated
            {
                return Err(io::ErrorKind::WouldBlock.into());
            }
        }
        return Ok(());
    };
    configure(installation.locations(), &diagnostics);
    if intent == Intent::Retry {
        // Only an admitted session owner may clear failures for a fresh launch.
        // Existing owners receive Retry over their authenticated IPC instead.
        cadrumo_manager::failed_versions::FailedVersions::retry(
            installation.locations().storage_root(),
        )?;
    }
    let preferences =
        cadrumo_manager::preferences::Preferences::read(installation.locations().storage_root())?;
    if matches!(intent, Intent::SignIn | Intent::Recovery) && !preferences.start_at_sign_in {
        return Ok(());
    }
    let tray =
        cadrumo_manager::windows_tray::Configuration::new(installation.locations(), preferences)?;
    let ipc = cadrumo_manager::ipc::windows::Server::bind_installed(
        installation.locations().package_root(),
        &manager_id,
    )?;
    diagnostics.host_event(EventKind::StageStarted, HostStage::Package);
    let selected = installation.selection().clone();
    let installed = InstalledRuntime::from_admitted(installation)
        .map_err(|error| inspection_failed(&diagnostics, error))?;
    diagnostics.host_outcome(HostStage::Package, HostOutcome::Ready);
    let session = stage(
        &diagnostics,
        HostStage::Session,
        ErrorCode::SessionUnavailable,
        Operation::Manager,
        ManagerSession::current,
    )?;
    let mut background = Background::new(
        installed,
        session,
        windows_lifecycle::activity,
        diagnostics.clone(),
        if intent == Intent::SignIn {
            cadrumo_manager::session::ownership::StartKind::SignIn
        } else if intent == Intent::Recovery {
            cadrumo_manager::session::ownership::StartKind::Recovery
        } else {
            cadrumo_manager::session::ownership::StartKind::Manual
        },
    )?;
    if let Some((permit, reporter)) = successor {
        background.designated(permit, reporter);
    }
    background.watch_installation(Box::new(
        cadrumo_manager::installation_watch::InstallationWatch::new(&selected)?,
    ));
    stage(
        &diagnostics,
        HostStage::Window,
        ErrorCode::ManagerUnavailable,
        Operation::Manager,
        || windows_lifecycle::run(background, ipc, tray, selected, session_lock, manager_id),
    )
}

fn main() -> ExitCode {
    // Before anything is created: an unusable program image must fail its creation, not
    // raise a dialog nobody answers. Every start, the service included, enters here.
    #[cfg(windows)]
    cadrumo_platform::error_mode::suppress_dialogs_for_process();
    // Next, so a panic on any thread is recorded once the log is configured,
    // and the default hook never prints a payload.
    let diagnostics = Arc::new(Diagnostics::new(DiagnosticSource::Manager));
    panic::install(diagnostics.clone());
    let arguments: Vec<_> = env::args_os().skip(1).collect();
    match Invocation::parse(&arguments) {
        #[cfg(windows)]
        Ok(Invocation::Service) => match cadrumo_manager::service_windows::run() {
            Ok(()) => ExitCode::SUCCESS,
            Err(_) => {
                let _ = writeln!(io::stderr(), "manager_service_failed");
                ExitCode::from(STARTUP_FAILED)
            }
        },
        #[cfg(windows)]
        Ok(Invocation::ServiceWorker { sign_in }) => {
            if cadrumo_manager::service_windows::admit_worker().is_err() {
                let _ = writeln!(io::stderr(), "manager_service_worker_refused");
                return ExitCode::from(STARTUP_FAILED);
            }
            start(
                diagnostics,
                true,
                if sign_in {
                    Intent::SignIn
                } else {
                    Intent::Recovery
                },
                None,
            )
        }
        #[cfg(not(windows))]
        Ok(Invocation::Service | Invocation::ServiceWorker { .. }) => {
            let _ = writeln!(io::stderr(), "manager_platform_unavailable");
            ExitCode::from(STARTUP_FAILED)
        }
        Ok(Invocation::Start { intent, breakaway }) => start(diagnostics, breakaway, intent, None),
        Ok(Invocation::Cutover(designation)) => {
            start(diagnostics, false, Intent::Manual, Some(designation))
        }
        Ok(Invocation::SupportsRetry) => ExitCode::SUCCESS,
        Ok(Invocation::Version) => {
            match writeln!(
                io::stdout(),
                "{} {}",
                identity::MANAGER_NAME,
                DISPLAY_VERSION
            ) {
                Ok(()) => ExitCode::SUCCESS,
                Err(_) => ExitCode::FAILURE,
            }
        }
        _ => {
            // A GUI-subsystem image may have no stderr; the exit code carries the refusal.
            let _ = writeln!(io::stderr(), "usage: cadrumo-manager [--version | --retry]");
            ExitCode::from(USAGE_ERROR)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `debug` or `release`, from the Cargo profile that compiled this image.
    const BUILD_TYPE: &str = env!("CADRUMO_BUILD_TYPE");

    #[test]
    fn display_version_names_the_build_and_its_type() {
        let release = format!("{}+{BUILD_ID}", identity::VERSION);
        let expected = if BUILD_TYPE == "debug" {
            format!("{release}.debug")
        } else {
            release
        };
        assert_eq!(DISPLAY_VERSION, expected);
        assert_eq!(
            BUILD_TYPE,
            if cfg!(debug_assertions) {
                "debug"
            } else {
                "release"
            }
        );
    }

    #[test]
    fn build_id_is_a_utc_day_and_an_iteration() {
        assert!(BUILD_ID.len() >= 10, "{BUILD_ID}");
        assert!(
            BUILD_ID.bytes().all(|byte| byte.is_ascii_digit()),
            "{BUILD_ID}"
        );
        let sequence: u16 = BUILD_SEQUENCE.parse().expect("a 16-bit build sequence");
        assert!(sequence > 0);
    }
}
