//! Per-user runtime manager for the installed Cadrumo runtime.
//!
//! The manager image holds no profile, session, credential or tax-data authority.

#[cfg(all(feature = "fixture-test-mode", not(debug_assertions)))]
compile_error!("release builds refuse the fixture test mode");

#[cfg(windows)]
pub mod activation_probe;
pub mod background;
#[cfg(windows)]
pub mod change_watch;
pub mod contract;
pub mod custody;
#[cfg(windows)]
pub mod desktop_host;
pub mod diagnostics;
pub mod identity;
#[cfg(windows)]
pub mod installation;
pub mod installed;
pub mod invocation;
pub mod ipc;
pub mod lifecycle;
pub mod local_engine;
pub mod manager_socket;
pub mod preferences;
#[cfg(windows)]
pub mod process_job;
#[cfg(windows)]
pub mod service_windows;
pub mod session;
pub mod session_binding;
pub mod startup;
pub mod strings;
pub mod supervision;
pub mod wake;
#[cfg(windows)]
pub mod windows_lifecycle;
#[cfg(windows)]
pub mod windows_tray;

#[cfg(target_os = "linux")]
pub mod linux;
#[cfg(any(target_os = "macos", target_os = "linux"))]
pub mod posix_desktop_host;

#[cfg(any(target_os = "macos", test))]
pub mod macos;

pub mod cutover;
#[cfg(windows)]
pub mod cutover_parent;
#[cfg(windows)]
pub mod cutover_windows;
pub mod failed_versions;
#[cfg(windows)]
pub mod installation_watch;

pub mod successor;

#[cfg(windows)]
pub mod cutover_coordinator;
