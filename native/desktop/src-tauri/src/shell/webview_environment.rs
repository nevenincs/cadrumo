//! Refuses ambient WebView2 overrides before the window exists.
//!
//! The WebView2 loader and runtime read these variables from the host's own
//! environment, and they take precedence over the profile directory and
//! browser arguments the host chooses. Inherited from a parent process or a
//! user profile, they could move the profile out of the storage root, load a
//! browser from another folder, add browser arguments such as a remote
//! debugging port, attach a script debugger, or select a preview channel the
//! security settings were not verified against. A packaged build therefore
//! refuses to start while any of them is set.
//!
//! The variables were taken from the loader in `webview2-com-sys` 0.39.1 and
//! the installed WebView2 runtime. Variables that only affect presentation,
//! such as the default background color or the hosting mode, are not refused.
//!
//! Development builds, which load the shell from the development server,
//! are not checked. A build with the `webview2-remote-debugging` feature,
//! made only for the packaged end-to-end test, also admits
//! `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` when it is exactly one
//! `--remote-debugging-port=<port>` argument. No runtime switch relaxes the
//! check.
use crate::environment::Parent;
use cadrumo_application::error::application::{ApplicationError, ErrorCode, Operation, Result};
#[cfg(any(test, not(feature = "webview2-remote-debugging")))]
use cadrumo_application::value::RelativePath;
#[cfg(any(test, not(feature = "webview2-remote-debugging")))]
use serde::Deserialize;
use std::ffi::OsString;

const ADDITIONAL_BROWSER_ARGUMENTS: &str = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS";

/// The refused variables and what each overrides.
const REFUSED: [&str; 9] = [
    // The profile directory.
    "WEBVIEW2_USER_DATA_FOLDER",
    // The browser executable folder.
    "WEBVIEW2_BROWSER_EXECUTABLE_FOLDER",
    // Arbitrary browser command-line arguments.
    ADDITIONAL_BROWSER_ARGUMENTS,
    // A named pipe a script debugger attaches through, and a wait for it.
    "WEBVIEW2_PIPE_FOR_SCRIPT_DEBUGGER",
    "WEBVIEW2_WAIT_FOR_SCRIPT_DEBUGGER",
    // Which installed runtime or Edge channel is loaded.
    "WEBVIEW2_RELEASE_CHANNEL_PREFERENCE",
    "WEBVIEW2_RELEASE_CHANNELS",
    "WEBVIEW2_CHANNEL_SEARCH_KIND",
    "WEBVIEW2_USE_EDGE_VIEW",
];

/// How strictly a build checks.
#[derive(Clone, Copy)]
struct Policy {
    development: bool,
    remote_debugging: bool,
}

impl Policy {
    fn of_this_build() -> Self {
        Self {
            development: tauri::is_dev(),
            remote_debugging: cfg!(feature = "webview2-remote-debugging"),
        }
    }
}

/// Whether `value` is exactly one remote debugging port argument.
fn remote_debugging_port(value: &OsString) -> bool {
    value
        .to_str()
        .and_then(|text| text.strip_prefix("--remote-debugging-port="))
        .is_some_and(|port| {
            !port.starts_with('0')
                && port.bytes().all(|byte| byte.is_ascii_digit())
                && port.parse::<u16>().is_ok_and(|port| port > 0)
        })
}

/// The first refused variable `environment` sets under `policy`. Windows
/// variable names are case-insensitive, so names are compared that way.
fn first_refused(
    environment: impl IntoIterator<Item = (OsString, OsString)>,
    policy: Policy,
) -> Option<&'static str> {
    if policy.development {
        return None;
    }
    environment.into_iter().find_map(|(name, value)| {
        let name = name.to_str()?;
        let refused = REFUSED
            .into_iter()
            .find(|refused| name.eq_ignore_ascii_case(refused))?;
        let admitted = policy.remote_debugging
            && refused == ADDITIONAL_BROWSER_ARGUMENTS
            && remote_debugging_port(&value);
        (!admitted).then_some(refused)
    })
}

fn check(
    environment: impl IntoIterator<Item = (OsString, OsString)>,
    policy: Policy,
) -> Result<()> {
    match first_refused(environment, policy) {
        Some(name) => Err(
            ApplicationError::new(ErrorCode::EnvironmentFailed, Operation::Webview)
                .caused_by(std::io::Error::other(format!("{name} is set"))),
        ),
        None => Ok(()),
    }
}

/// Refuses to start while the process environment overrides WebView2.
pub fn refuse_overrides() -> Result<()> {
    check(std::env::vars_os(), Policy::of_this_build())
}

/// The port the packaged test host serves DevTools on. Read only by that
/// host; no other build knows the name. Both windows are given the port with
/// the same arguments and share one browser in the startup window's data
/// directory: WebView2 refuses a second browser on one data directory with
/// other arguments, and a browser of each window's own would have the startup
/// one take the port first, leaving the workspace's unable to serve it.
#[cfg(feature = "webview2-remote-debugging")]
pub const DEVTOOLS_PORT: &str = "CADRUMO_DEV_DESKTOP_DEVTOOLS_PORT";

/// The arguments the WebView2 runtime would otherwise get from Tauri.
#[cfg(any(test, feature = "webview2-remote-debugging"))]
const DEFAULT_BROWSER_ARGUMENTS: &str =
    "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection";

/// Every window's browser arguments when the lane names a DevTools port,
/// which must be one a remote debugging argument admits.
#[cfg(feature = "webview2-remote-debugging")]
pub fn browser_arguments() -> Option<String> {
    port_arguments(std::env::var_os(DEVTOOLS_PORT)?)
}

#[cfg(any(test, feature = "webview2-remote-debugging"))]
fn port_arguments(port: OsString) -> Option<String> {
    let argument = format!("--remote-debugging-port={}", port.to_str()?);
    remote_debugging_port(&OsString::from(&argument))
        .then(|| format!("{DEFAULT_BROWSER_ARGUMENTS} {argument}"))
}

/// Every other build leaves the windows' arguments to Tauri.
#[cfg(not(feature = "webview2-remote-debugging"))]
pub fn browser_arguments() -> Option<String> {
    None
}

/// The data directory the workspace window's browser runs in, given the
/// projected one; `None` leaves the workspace in Tauri's default directory.
///
/// The product's workspace runs in the projected directory, the one its
/// startup window already uses. The packaged test host's workspace shares the
/// startup window's browser, in the startup window's directory, with the same
/// arguments whether they come from the remote-debugging variable or the
/// DevTools port: WebView2 refuses a second browser on one data directory
/// with other arguments than the browser already running there.
pub fn workspace_data_directory(directory: std::path::PathBuf) -> Option<std::path::PathBuf> {
    workspace_directory(
        Policy::of_this_build(),
        directory,
        test_host_data_directory(),
    )
}

fn workspace_directory(
    policy: Policy,
    directory: std::path::PathBuf,
    startup: Option<std::path::PathBuf>,
) -> Option<std::path::PathBuf> {
    if policy.remote_debugging {
        startup
    } else {
        Some(directory)
    }
}

/// The data directory the packaged test host's startup window runs its
/// browser in: the `webview` directory of the storage root it was started on.
///
/// Its workspace window shares that browser, so without a directory of its
/// own every concurrent test host would join one browser in the identifier's
/// default directory, and the first host to exit would take every other
/// host's pages with it.
#[cfg(feature = "webview2-remote-debugging")]
fn test_host_data_directory() -> Option<std::path::PathBuf> {
    test_host_startup_directory(std::env::var_os(cadrumo_platform::ROOT_VARIABLE))
}

#[cfg(not(feature = "webview2-remote-debugging"))]
fn test_host_data_directory() -> Option<std::path::PathBuf> {
    None
}

/// The data directory the startup window's browser runs in; `None` leaves it
/// in Tauri's default directory, which is one per identifier in the user's
/// local application data and so outside the storage root.
///
/// The product's startup window runs in the storage root's declared webview
/// directory, the one its workspace window uses, so the application keeps
/// nothing beside its storage root, wherever that root was placed. The window
/// exists before the environment is projected, so the root is resolved here
/// from the launching environment by the resolver the projection also uses.
/// Only a launch whose root is refused, which the startup page then reports,
/// has no directory of its own to name.
#[cfg(feature = "webview2-remote-debugging")]
pub fn startup_data_directory(_: &Parent) -> Option<std::path::PathBuf> {
    test_host_data_directory()
}

#[cfg(not(feature = "webview2-remote-debugging"))]
pub fn startup_data_directory(parent: &Parent) -> Option<std::path::PathBuf> {
    let contract: Contract =
        serde_json::from_str(include_str!(concat!(env!("OUT_DIR"), "/contract.json"))).ok()?;
    storage_webview_directory(&contract.desktop_defaults.webview, &|name| {
        crate::startup_logging::environment_value(parent, name)
    })
}

#[cfg(any(test, not(feature = "webview2-remote-debugging")))]
#[derive(Deserialize)]
struct Contract {
    desktop_defaults: Defaults,
}

#[cfg(any(test, not(feature = "webview2-remote-debugging")))]
#[derive(Deserialize)]
struct Defaults {
    webview: RelativePath,
}

/// The declared webview directory beneath the storage root `lookup` resolves.
#[cfg(any(test, not(feature = "webview2-remote-debugging")))]
fn storage_webview_directory(
    webview: &RelativePath,
    lookup: &dyn Fn(&str) -> Option<OsString>,
) -> Option<std::path::PathBuf> {
    use cadrumo_platform::storage::{resolve_storage_root_with, validated_absolute_path};
    let root = resolve_storage_root_with(lookup).ok()?.root;
    validated_absolute_path(&webview.under(&root)).ok()
}

#[cfg(any(test, feature = "webview2-remote-debugging"))]
fn test_host_startup_directory(root: Option<OsString>) -> Option<std::path::PathBuf> {
    let root = std::path::PathBuf::from(root.filter(|root| !root.is_empty())?);
    root.is_absolute().then(|| root.join("webview"))
}

#[cfg(test)]
mod tests {
    use super::*;

    const PACKAGED: Policy = Policy {
        development: false,
        remote_debugging: false,
    };
    const DEBUGGING: Policy = Policy {
        development: false,
        remote_debugging: true,
    };
    const DEVELOPMENT: Policy = Policy {
        development: true,
        remote_debugging: false,
    };

    fn environment(pairs: &[(&str, &str)]) -> Vec<(OsString, OsString)> {
        pairs
            .iter()
            .map(|(name, value)| (OsString::from(name), OsString::from(value)))
            .collect()
    }

    const ORDINARY: [(&str, &str); 3] = [
        ("PATH", r"C:\Windows\System32"),
        ("WEBVIEW2_DEFAULT_BACKGROUND_COLOR", "0"),
        ("WEBVIEW2_USER_DATA", "not an override"),
    ];

    /// The variables the WebView2 loader and runtime read that relocate the
    /// profile, replace the browser, add arguments, attach a debugger or pick
    /// the channel, written out independently of the refused list.
    const OVERRIDES: [&str; 9] = [
        "WEBVIEW2_USER_DATA_FOLDER",
        "WEBVIEW2_BROWSER_EXECUTABLE_FOLDER",
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
        "WEBVIEW2_PIPE_FOR_SCRIPT_DEBUGGER",
        "WEBVIEW2_WAIT_FOR_SCRIPT_DEBUGGER",
        "WEBVIEW2_RELEASE_CHANNEL_PREFERENCE",
        "WEBVIEW2_RELEASE_CHANNELS",
        "WEBVIEW2_CHANNEL_SEARCH_KIND",
        "WEBVIEW2_USE_EDGE_VIEW",
    ];

    #[test]
    fn the_devtools_port_is_one_remote_debugging_port_or_none() {
        assert_eq!(
            port_arguments("9222".into()).as_deref(),
            Some(
                "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection --remote-debugging-port=9222"
            )
        );
        for refused in ["", "0", "09222", "65536", "9222 --inspect", "-1", "port"] {
            assert_eq!(port_arguments(refused.into()), None, "{refused}");
        }
    }

    #[test]
    fn the_product_workspace_runs_in_the_projected_directory() {
        let projected = std::path::PathBuf::from(r"C:\root\webview");
        let startup = std::path::PathBuf::from(r"C:\other\webview");
        assert_eq!(
            workspace_directory(PACKAGED, projected.clone(), Some(startup)),
            Some(projected.clone())
        );
        assert_eq!(
            workspace_directory(PACKAGED, projected.clone(), None),
            Some(projected)
        );
    }

    #[test]
    fn a_test_host_workspace_shares_the_startup_browser_in_its_storage_root() {
        // The person's own root, where the projected directory is the startup one:
        // a workspace browser of its own there is refused by WebView2.
        let startup = std::path::PathBuf::from(r"C:\run\storage\webview");
        assert_eq!(
            workspace_directory(DEBUGGING, startup.clone(), Some(startup.clone())),
            Some(startup.clone())
        );
        let package = std::path::PathBuf::from(r"C:\package\webview");
        assert_eq!(
            workspace_directory(DEBUGGING, package, Some(startup.clone())),
            Some(startup)
        );
        // Without a storage root of its own both windows use Tauri's directory.
        assert_eq!(
            workspace_directory(
                DEBUGGING,
                std::path::PathBuf::from(r"C:\root\webview"),
                None
            ),
            None
        );
    }

    #[test]
    fn a_test_host_startup_browser_runs_in_its_own_storage_root() {
        let root = std::path::PathBuf::from(r"C:\run\storage");
        assert_eq!(
            test_host_startup_directory(Some(root.clone().into_os_string())),
            Some(root.join("webview"))
        );
        // Without an absolute storage root there is no directory of its own to name.
        assert_eq!(test_host_startup_directory(None), None);
        assert_eq!(test_host_startup_directory(Some(OsString::new())), None);
        assert_eq!(
            test_host_startup_directory(Some(OsString::from(r"relative\storage"))),
            None
        );
    }

    #[test]
    fn the_product_startup_browser_runs_in_the_storage_roots_webview_directory() {
        let contract: Contract =
            serde_json::from_str(include_str!(concat!(env!("OUT_DIR"), "/contract.json"))).unwrap();
        let webview = &contract.desktop_defaults.webview;
        let root = std::fs::canonicalize(std::env::temp_dir())
            .unwrap()
            .join(format!("cadrumo-startup-webview-{}", std::process::id()));
        let given = |value: OsString| {
            move |name: &str| (name == cadrumo_platform::ROOT_VARIABLE).then(|| value.clone())
        };
        let directory =
            storage_webview_directory(webview, &given(root.clone().into_os_string())).unwrap();
        // Inside the root it was started on, never the identifier's own directory.
        assert_eq!(directory, webview.under(&root));
        assert!(directory.starts_with(&root));
        assert!(!root.exists(), "naming the directory creates nothing");
        // A refused root names no directory.
        assert_eq!(
            storage_webview_directory(webview, &given(OsString::from("relative-storage"))),
            None
        );
    }

    #[test]
    fn every_override_is_refused_in_a_packaged_build() {
        assert!(check(environment(&ORDINARY), PACKAGED).is_ok());
        for name in OVERRIDES {
            for spelled in [name.to_owned(), name.to_ascii_lowercase()] {
                let mut set = environment(&ORDINARY);
                set.push((spelled.clone().into(), "x".into()));
                let error = check(set, PACKAGED).unwrap_err();
                assert_eq!(error.code, ErrorCode::EnvironmentFailed, "{spelled}");
                assert_eq!(error.operation, Operation::Webview);
            }
            // An empty value is still set.
            let set = environment(&[(name, "")]);
            assert_eq!(first_refused(set, PACKAGED), Some(name));
        }
    }

    #[test]
    fn the_test_build_admits_only_a_remote_debugging_port() {
        for value in ["--remote-debugging-port=9222", "--remote-debugging-port=1"] {
            let set = environment(&[(ADDITIONAL_BROWSER_ARGUMENTS, value)]);
            assert_eq!(first_refused(set.clone(), DEBUGGING), None, "{value}");
            assert_eq!(
                first_refused(set, PACKAGED),
                Some(ADDITIONAL_BROWSER_ARGUMENTS),
                "{value}"
            );
        }
        for value in [
            "",
            "--remote-debugging-port=0",
            "--remote-debugging-port=09222",
            "--remote-debugging-port=65536",
            "--remote-debugging-port=",
            "--remote-debugging-port=9222 --user-data-dir=C:\\elsewhere",
            "--remote-debugging-port=9222 ",
            "--remote-debugging-address=0.0.0.0",
            "--remote-allow-origins=*",
            "--remote-debugging-pipe",
        ] {
            let set = environment(&[(ADDITIONAL_BROWSER_ARGUMENTS, value)]);
            assert_eq!(
                first_refused(set, DEBUGGING),
                Some(ADDITIONAL_BROWSER_ARGUMENTS),
                "{value:?}"
            );
        }
        // Every other override stays refused in the test build.
        for name in OVERRIDES
            .into_iter()
            .filter(|name| *name != ADDITIONAL_BROWSER_ARGUMENTS)
        {
            let set = environment(&[(name, "--remote-debugging-port=9222")]);
            assert_eq!(first_refused(set, DEBUGGING), Some(name));
        }
    }

    #[test]
    fn a_development_build_is_not_checked() {
        let set = environment(&[("WEBVIEW2_USER_DATA_FOLDER", r"C:\elsewhere")]);
        assert!(check(set, DEVELOPMENT).is_ok());
    }

    #[test]
    fn this_build_is_checked_unless_it_is_a_development_build() {
        let policy = Policy::of_this_build();
        assert_eq!(policy.development, tauri::is_dev());
        assert_eq!(
            policy.remote_debugging,
            cfg!(feature = "webview2-remote-debugging")
        );
    }
}
