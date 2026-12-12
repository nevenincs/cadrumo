pub mod about;
pub mod aeat_access;
pub mod aeat_sync;
pub mod agent_access;
#[cfg(any(feature = "native-automation", test))]
pub mod automation_nonce;
#[cfg(any(feature = "native-automation", test))]
mod automation_picker;
pub mod background_tasks;
pub mod channel;
mod clipboard;
mod coalesced;
mod external;
#[cfg(test)]
pub(crate) mod host_schema;
pub mod installation;
mod interrupts;
pub mod language;
pub mod ledger;
pub mod modelo;
pub mod navigation;
mod picked_files;
pub mod provider_settings;
pub(crate) mod relay;
#[cfg(test)]
mod scripted;
pub mod sede_view;
mod settle;
pub mod setup;
pub mod sign_in;
pub mod single_instance;
pub mod task_windows;
pub mod token;
#[cfg(target_os = "macos")]
pub mod traffic_lights;
pub mod user_profile;
pub mod webview;
#[cfg(windows)]
pub mod webview_environment;
pub mod window_controls;
pub mod window_state;

use crate::{app::Commands, docs, environment::Launch};
use cadrumo_application::{
    diagnostics::Diagnostics,
    error::application::{ApplicationError, ErrorCode, Operation, Result},
};
use serde::Serialize;
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
};
use tauri::{
    AppHandle, Config, Manager, RunEvent, Runtime, State, WindowEvent,
    plugin::TauriPlugin,
    utils::config::{FrontendDist, WindowConfig},
};

/// What the shell needs from the launch to describe its environment.
struct Shell {
    output_language: String,
    log_level: crate::logs::Level,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct DesktopEnvironment {
    output_language: String,
    log_level: crate::logs::Level,
    docs: docs::Published,
}

#[derive(Serialize)]
struct ClipboardText {
    text: String,
}

/// Runs blocking host work off the async runtime's workers.
async fn blocking<T: Send + 'static>(
    work: impl FnOnce() -> Result<T> + Send + 'static,
) -> Result<T> {
    tauri::async_runtime::spawn_blocking(work)
        .await
        .map_err(|e| ApplicationError::new(ErrorCode::Panic, Operation::Webview).caused_by(e))?
}

/// Tauri runs window lifecycle hooks with its plugin store locked, and Wry
/// runs `run_on_main_thread` inline on the UI thread. Post from a runtime
/// worker so native calls that send window events run after the hook returns.
fn defer_window_work<R: Runtime>(
    app: &AppHandle<R>,
    diagnostics: Arc<Diagnostics>,
    work: impl FnOnce() + Send + 'static,
) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        if let Err(error) = app.run_on_main_thread(work) {
            diagnostics.failure(
                ApplicationError::new(ErrorCode::WebviewFailed, Operation::Webview)
                    .caused_by(error),
            );
        }
    });
}

#[tauri::command]
fn desktop_environment(
    shell: State<'_, Shell>,
    docs: State<'_, docs::Published>,
) -> DesktopEnvironment {
    DesktopEnvironment {
        output_language: shell.output_language.clone(),
        log_level: shell.log_level,
        docs: docs.inner().clone(),
    }
}

/// Resolving and starting the system handler can block, so the launch runs
/// off the main thread, as Tauri's own opener plugin launches URLs from its
/// asynchronous commands.
#[tauri::command]
async fn open_external(url: String) -> Result<()> {
    let url = external::admit(&url)?;
    blocking(move || external::open(&url)).await
}

#[tauri::command]
async fn shell_clipboard_read<R: Runtime>(app: AppHandle<R>) -> Result<ClipboardText> {
    let text = blocking(move || clipboard::read(&app)).await?;
    Ok(ClipboardText { text })
}

#[tauri::command]
async fn shell_clipboard_write<R: Runtime>(app: AppHandle<R>, text: String) -> Result<()> {
    clipboard::admit(&text)?;
    blocking(move || clipboard::write(&app, text)).await
}

pub fn plugin<R: Runtime>(launch: &Launch) -> TauriPlugin<R> {
    let sign_in = Arc::new(sign_in::SignIn::new(launch));
    let installation = Arc::new(installation::Installation::new(launch, &sign_in));
    let output_language = launch.output_language.clone();
    let log_level = launch.log_level;
    #[cfg(windows)]
    let diagnostics = launch.diagnostics.clone();
    let about = Arc::new(about::About::new(launch));
    let activation = launch.diagnostics.clone();
    let task_windows = Arc::new(task_windows::TaskWindows::new(launch.diagnostics.clone()));
    let window_states = Arc::new(window_state::WindowStates::open(
        &launch.webview,
        launch.diagnostics.clone(),
    ));
    let placement = window_states.clone();
    let builder = tauri::plugin::Builder::new("cadrumo-shell")
        .setup(move |app, _| {
            #[cfg(windows)]
            interrupts::restore(&diagnostics);
            single_instance::verify(app.config())?;
            app.manage(Shell {
                output_language: output_language.clone(),
                log_level,
            });
            app.manage(Arc::new(language::LanguageHost::new(
                sign_in.clone(),
                output_language,
            )));
            app.manage(installation.clone());
            app.manage(sign_in);
            app.manage(about.clone());
            app.manage(channel::Deliveries::default());
            app.manage(window_controls::Controls::default());
            app.manage(window_controls::CloseGuard::default());
            app.manage(webview::Notices::default());
            app.manage(task_windows.clone());
            app.manage(placement.clone());
            Ok(())
        })
        .on_window_ready(move |window| {
            // The same task label can reopen. Pair queued work with this
            // particular window's destruction event and dispatcher.
            let destroyed = Arc::new(AtomicBool::new(false));
            let closed = destroyed.clone();
            window.on_window_event(move |event| {
                if matches!(event, WindowEvent::Destroyed) {
                    closed.store(true, Ordering::Relaxed);
                }
            });
            let states = window_states.clone();
            let activation = activation.clone();
            let app = window.app_handle().clone();
            defer_window_work(&app, activation.clone(), move || {
                if !destroyed.load(Ordering::Relaxed) && window.is_visible().is_ok() {
                    states.attach(&window);
                    if !destroyed.load(Ordering::Relaxed) {
                        single_instance::attach(&window, activation);
                        window_controls::attach(&window);
                    }
                }
            });
        })
        .on_page_load(|webview, payload| {
            if !matches!(payload.event(), tauri::webview::PageLoadEvent::Started) {
                return;
            }
            // A new top document has no channel to the view the old one held,
            // and cannot ask for the frames the old one left waiting. The view
            // belongs to the main document; a task window's blank document
            // starting replaces nothing of it.
            if !task_windows::is_task_window(webview.label())
                && let Some(view) = webview.try_state::<Arc<sede_view::SedeViewHost>>()
            {
                view.page_replaced();
            }
            if let Some(deliveries) = webview.try_state::<channel::Deliveries>() {
                deliveries.forget(webview.label());
            }
        })
        .on_event(move |app, event| match event {
            RunEvent::WindowEvent {
                label,
                event: WindowEvent::CloseRequested { .. },
                ..
            } if task_windows::is_task_window(label) => task_windows::closing(app, label),
            RunEvent::WindowEvent {
                label,
                event: WindowEvent::Destroyed,
                ..
            } => {
                task_windows::destroyed(app, label);
                if app
                    .config()
                    .app
                    .windows
                    .first()
                    .is_some_and(|config| config.label == *label)
                {
                    single_instance::close();
                }
            }
            RunEvent::Exit => single_instance::close(),
            _ => {}
        });
    #[cfg(windows)]
    let builder = {
        let ready = launch.diagnostics.clone();
        builder.on_webview_ready(move |webview| {
            webview::webview2::restrict(&webview, ready.clone());
            webview::webview2::observe(&webview, ready.clone());
        })
    };
    #[cfg(target_os = "linux")]
    let builder = {
        let ready = launch.diagnostics.clone();
        builder.on_webview_ready(move |webview| {
            webview::gtk::restrict(&webview, ready.clone());
            webview::gtk::observe(&webview, ready.clone());
        })
    };
    builder.build()
}

/// The clipboard plugin, registered for its Rust API only: no capability
/// grants its commands to a webview.
pub fn clipboard_plugin<R: Runtime>() -> TauriPlugin<R> {
    tauri_plugin_clipboard_manager::init()
}

pub fn commands<R: Runtime>() -> Commands<R> {
    crate::app::commands![
        desktop_environment,
        open_external,
        shell_clipboard_read,
        shell_clipboard_write
    ]
}

/// The origins that may serve the shell document in `window`, following how
/// tauri resolves an app URL: the custom protocol origin, plus a development
/// server or a remote frontend when the configuration selects one.
pub fn origins(config: &Config, window: &WindowConfig) -> Vec<String> {
    let protocol = if cfg!(any(windows, target_os = "android")) {
        let scheme = if window.use_https_scheme {
            "https"
        } else {
            "http"
        };
        format!("{scheme}://tauri.localhost")
    } else {
        "tauri://localhost".to_owned()
    };
    let served = if tauri::is_dev() {
        config.build.dev_url.as_ref()
    } else {
        match &config.build.frontend_dist {
            Some(FrontendDist::Url(url)) => Some(url),
            _ => None,
        }
    };
    let mut origins = vec![protocol];
    if let Some(url) = served {
        origins.push(url.origin().ascii_serialization());
    }
    origins
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shell_origin_follows_the_https_scheme_choice() {
        let config = Config::default();
        let mut window = WindowConfig::default();
        let insecure = origins(&config, &window);
        window.use_https_scheme = true;
        let secure = origins(&config, &window);
        if cfg!(windows) {
            assert_eq!(insecure[0], "http://tauri.localhost");
            assert_eq!(secure[0], "https://tauri.localhost");
        } else {
            assert_eq!(insecure[0], "tauri://localhost");
            assert_eq!(secure[0], "tauri://localhost");
        }
    }

    #[test]
    fn served_frontend_adds_its_origin() {
        let mut config = Config::default();
        let url: tauri::Url = "http://127.0.0.1:1420/index.html".parse().unwrap();
        config.build.dev_url = Some(url.clone());
        config.build.frontend_dist = Some(FrontendDist::Url(url));
        let resolved = origins(&config, &WindowConfig::default());
        assert_eq!(resolved.len(), 2);
        assert_eq!(resolved[1], "http://127.0.0.1:1420");
    }

    fn invoke(
        window: &tauri::WebviewWindow<tauri::test::MockRuntime>,
        cmd: &str,
    ) -> std::result::Result<(), serde_json::Value> {
        tauri::test::get_ipc_response(
            window,
            tauri::webview::InvokeRequest {
                cmd: cmd.into(),
                callback: tauri::ipc::CallbackFn(0),
                error: tauri::ipc::CallbackFn(1),
                url: if cfg!(windows) {
                    "http://tauri.localhost"
                } else {
                    "tauri://localhost"
                }
                .parse()
                .unwrap(),
                body: tauri::ipc::InvokeBody::Json(serde_json::json!({"text": "probe"})),
                headers: Default::default(),
                invoke_key: tauri::test::INVOKE_KEY.to_owned(),
            },
        )
        .map(|_| ())
    }

    /// The application's real access control, as built from its configuration
    /// and the plugins' permission manifests, grants the webview no plugin
    /// command, so the shell origin and the documentation frame alike reach
    /// the clipboard only through the token-checked app commands.
    #[test]
    fn the_configuration_grants_no_plugin_command() {
        let app = tauri::test::mock_builder()
            .plugin(clipboard_plugin())
            .build(tauri::generate_context!(test = true))
            .unwrap();
        let window = tauri::WebviewWindowBuilder::new(&app, "main", Default::default())
            .build()
            .unwrap();
        let plugin_commands = [
            "plugin:clipboard-manager|read_text",
            "plugin:clipboard-manager|write_text",
            "plugin:clipboard-manager|clear",
            "plugin:menu|popup",
            "plugin:menu|new",
            "plugin:window|close",
            "plugin:webview|print",
            "plugin:opener|open_url",
            "plugin:window-state|save_window_state",
        ];
        for cmd in plugin_commands {
            let refused = invoke(&window, cmd).unwrap_err();
            assert!(
                refused.as_str().is_some_and(|m| m.contains("not allowed")),
                "{cmd}: {refused}"
            );
        }
        // Control: a granted permission is admitted, so the refusals above are
        // the access control's and not an unknown command's. Reading leaves
        // the clipboard as it was.
        app.add_capability(
            tauri::ipc::CapabilityBuilder::new("control")
                .window("main")
                .permission("clipboard-manager:allow-read-text"),
        )
        .unwrap();
        let admitted = invoke(&window, "plugin:clipboard-manager|read_text");
        assert!(
            admitted
                .as_ref()
                .err()
                .and_then(|m| m.as_str())
                .is_none_or(|m| !m.contains("not allowed")),
            "{admitted:?}"
        );
    }

    /// The main window may listen for host events and stop listening; it emits
    /// none, and no other window listens.
    #[test]
    fn only_the_main_window_listens_for_host_events() {
        let app = tauri::test::mock_builder()
            .build(tauri::generate_context!(test = true))
            .unwrap();
        let main = tauri::WebviewWindowBuilder::new(&app, "main", Default::default())
            .build()
            .unwrap();
        let other = tauri::WebviewWindowBuilder::new(&app, "startup", Default::default())
            .build()
            .unwrap();
        let refused = |window: &tauri::WebviewWindow<tauri::test::MockRuntime>, cmd: &str| {
            invoke(window, cmd)
                .err()
                .and_then(|m| m.as_str().map(|m| m.contains("not allowed")))
                .unwrap_or(false)
        };
        for cmd in ["plugin:event|listen", "plugin:event|unlisten"] {
            assert!(!refused(&main, cmd), "{cmd}");
            assert!(refused(&other, cmd), "{cmd}");
        }
        assert!(refused(&main, "plugin:event|emit"));
        assert!(refused(&main, "plugin:event|emit_to"));
    }
}
