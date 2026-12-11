//! Why the host last reloaded the main window, which its next page asks on
//! every platform. A notice is posted only where the shell observes its
//! webview's page process ending and reloads the page: on Windows, through
//! WebView2's process-failure events. Elsewhere nothing reloads the page, and
//! the page is told so by the absence of a notice.
use cadrumo_application::error::application::Result;
use serde::Serialize;
use std::sync::Mutex;
use tauri::{Runtime, State};

/// Why the host reloaded the main window: its page process ended and the page
/// was loaded again, or it ended again soon after such a reload and only a
/// restart of Cadrumo brings it back.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "WebviewRecovery")
)]
#[serde(rename_all = "snake_case")]
pub enum Notice {
    /// The page's process ended and the page was loaded again.
    Reloaded,
    /// It ended again soon after a reload; a restart is the way out.
    Failed,
}

/// The notice the next page of the main window takes, at most one.
#[derive(Debug, Default)]
pub struct Notices(Mutex<Option<Notice>>);

impl Notices {
    /// Leaves `notice` for the next page, replacing any it has not taken.
    #[cfg(windows)]
    pub(super) fn post(&self, notice: Notice) {
        *self
            .0
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner()) = Some(notice);
    }

    pub(super) fn take(&self) -> Option<Notice> {
        self.0
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .take()
    }
}

/// Why the host last reloaded the main window, once: the page says it.
#[tauri::command]
async fn webview_recovery(notices: State<'_, Notices>) -> Result<Option<Notice>> {
    Ok(notices.take())
}

pub fn commands<R: Runtime>() -> crate::app::Commands<R> {
    crate::app::commands![webview_recovery]
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The schema the window's generated recovery notice type is written from.
    const SCHEMA_FILE: &str = include_str!("webview.schema.json");

    #[test]
    fn the_webview_schema_file_is_current() {
        use crate::shell::host_schema::{HostSchema, assert_current};
        let mut schema = HostSchema::new();
        schema.root::<Notice>();
        assert_current(
            SCHEMA_FILE,
            &schema.document(),
            "CADRUMO_WEBVIEW_SCHEMA_OUT",
            "src/shell/webview.schema.json",
        );
    }
}
