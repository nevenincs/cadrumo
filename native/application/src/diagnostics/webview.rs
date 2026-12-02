//! Browser-process observations contain only closed labels and numeric telemetry.
use serde::Serialize;

/// Shell-owned identity, never an arbitrary window label or browser profile path.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum WebviewIdentity {
    Startup,
    Main,
    Other,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ProcessKind {
    BrowserProcessExited,
    RenderProcessExited,
    RenderProcessUnresponsive,
    FrameRenderProcessExited,
    UtilityProcessExited,
    SandboxHelperProcessExited,
    GpuProcessExited,
    PpapiPluginProcessExited,
    PpapiBrokerProcessExited,
    UnknownProcessExited,
    Unrecognized,
}
impl ProcessKind {
    pub const fn from_code(code: i32) -> Self {
        match code {
            0 => Self::BrowserProcessExited,
            1 => Self::RenderProcessExited,
            2 => Self::RenderProcessUnresponsive,
            3 => Self::FrameRenderProcessExited,
            4 => Self::UtilityProcessExited,
            5 => Self::SandboxHelperProcessExited,
            6 => Self::GpuProcessExited,
            7 => Self::PpapiPluginProcessExited,
            8 => Self::PpapiBrokerProcessExited,
            9 => Self::UnknownProcessExited,
            _ => Self::Unrecognized,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum FailureReason {
    Unexpected,
    Unresponsive,
    Terminated,
    Crashed,
    LaunchFailed,
    OutOfMemory,
    ProfileDeleted,
    Unrecognized,
}
impl FailureReason {
    pub const fn from_code(code: i32) -> Self {
        match code {
            0 => Self::Unexpected,
            1 => Self::Unresponsive,
            2 => Self::Terminated,
            3 => Self::Crashed,
            4 => Self::LaunchFailed,
            5 => Self::OutOfMemory,
            6 => Self::ProfileDeleted,
            _ => Self::Unrecognized,
        }
    }
}

/// What the shell did about a process failure, recorded with the failure so
/// the log says which path ran.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum RecoveryStep {
    /// The page was asked to load again, and the webview accepted the request.
    Reloaded,
    /// It failed again soon after a reload: the page was loaded once more only
    /// to tell the person to restart Cadrumo.
    ReloadedToReportFailure,
    /// The webview refused the reload; the page stays as the failure left it.
    ReloadFailed,
    /// Nothing can bring the page back, so no reload was asked for.
    NotReloaded,
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ReadFailures {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub arguments_hresult: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub kind_hresult: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub details_hresult: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason_hresult: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub exit_code_hresult: Option<i32>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum MonitorOperation {
    Dispatch,
    CoreWebview,
    Register,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(
    tag = "event",
    rename_all = "snake_case",
    rename_all_fields = "camelCase"
)]
pub enum WebviewFailure {
    ProcessFailed {
        webview: WebviewIdentity,
        kind: Option<ProcessKind>,
        kind_code: Option<i32>,
        reason: Option<FailureReason>,
        reason_code: Option<i32>,
        // For an unresponsive renderer this is STILL_ACTIVE, not a confirmed exit.
        exit_code: Option<i32>,
        read_failures: ReadFailures,
        /// Absent when the failure needed nothing from the shell.
        #[serde(skip_serializing_if = "Option::is_none")]
        recovery: Option<RecoveryStep>,
    },
    MonitorUnavailable {
        webview: WebviewIdentity,
        operation: MonitorOperation,
        hresult: Option<i32>,
    },
}
impl WebviewFailure {
    pub fn process(
        webview: WebviewIdentity,
        kind_code: Option<i32>,
        reason_code: Option<i32>,
        exit_code: Option<i32>,
        read_failures: ReadFailures,
    ) -> Self {
        Self::ProcessFailed {
            webview,
            kind: kind_code.map(ProcessKind::from_code),
            kind_code,
            reason: reason_code.map(FailureReason::from_code),
            reason_code,
            exit_code,
            read_failures,
            recovery: None,
        }
    }

    /// The same observation, with what the shell did about it.
    #[must_use]
    pub fn with_recovery(self, step: RecoveryStep) -> Self {
        match self {
            Self::ProcessFailed {
                webview,
                kind,
                kind_code,
                reason,
                reason_code,
                exit_code,
                read_failures,
                ..
            } => Self::ProcessFailed {
                webview,
                kind,
                kind_code,
                reason,
                reason_code,
                exit_code,
                read_failures,
                recovery: Some(step),
            },
            other => other,
        }
    }
}
