//! The installation acts, run by the packaged command line on the window's behalf.
//!
//! The window reads the served catalogue and sends one act at a time. The
//! form and any password travel only on the helper's standard input, as the
//! exact document `config installation act --secrets-stdin` reads. An act
//! that hands out a recovery code delivers it on an inherited pipe: the host
//! passes the code to the window once, and writes the person's copy back on
//! a second inherited pipe, or closes it to decline. Nothing here keeps a
//! secret, reads a value out of a form, or words an outcome.
mod exchange;
#[cfg(test)]
mod inheritance_tests;
mod request;
#[cfg(test)]
mod window_schema;

use super::sign_in::{SignIn, process::Children, resolve_image, wire};
use crate::environment::Launch;
use cadrumo_application::{
    child::ChildConfiguration,
    diagnostics::helper::{HelperExecutable, HelperIdentity},
    error::application::{ApplicationError, ErrorCode, Operation, Result},
};
use serde::Serialize;
use std::{
    collections::HashMap,
    sync::{Arc, Mutex},
    time::Duration,
};
use tauri::{
    State,
    ipc::{InvokeBody, Request},
};
use zeroize::Zeroizing;

/// The longest an act may run: above the runtime's own bound for a bulk act
/// or a code read back, which the runtime enforces first.
const ACT_DEADLINE: Duration = Duration::from_secs(15 * 60);

const CATALOGUE: HelperIdentity = HelperIdentity {
    command: "config.installation.catalogue",
    executable: HelperExecutable::Cli,
};
const ACT: HelperIdentity = HelperIdentity {
    command: "config.installation.act",
    executable: HelperExecutable::Cli,
};

/// What a host command answers: an act's answer, or why it has none.
type Answer = std::result::Result<ActAnswer, wire::CommandFailure>;

fn failure(code: ErrorCode) -> ApplicationError {
    ApplicationError::new(code, Operation::Cli)
}

/// What one act answered: how it settled, or the code the person must copy
/// and type back before it settles.
#[derive(Debug, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "InstallationActAnswer")
)]
#[serde(tag = "kind", rename_all = "kebab-case")]
pub enum ActAnswer {
    /// The served outcome of `config installation act`, as the command line answered it.
    Settled {
        #[cfg_attr(test, schemars(schema_with = "window_schema::outcome"))]
        outcome: serde_json::Value,
    },
    /// The one-time code the act delivered: shown once, then typed back.
    Handover {
        #[serde(rename = "recoveryCode")]
        recovery_code: String,
    },
}

pub struct Installation {
    cli: Result<ChildConfiguration>,
    /// The image that adopts inherited Windows HANDLEs before it runs the command line.
    #[cfg(windows)]
    bootstrap: Result<ChildConfiguration>,
    children: Arc<Children>,
    pending: Mutex<Option<exchange::Handover>>,
    /// The catalogue served in each language. It is fixed by the installed
    /// image, so it is read once: opening a window never starts the command
    /// line. Held across the read so two askers share one.
    served: Mutex<HashMap<String, serde_json::Value>>,
}

impl Installation {
    pub fn new(launch: &Launch, sign_in: &SignIn) -> Self {
        let cli = resolve_image(launch, "aeat");
        Self {
            #[cfg(windows)]
            bootstrap: cli
                .clone()
                .map(|cli| cli.in_role(cadrumo_application::role::Role::Python)),
            cli,
            children: sign_in.children.clone(),
            pending: Mutex::new(None),
            served: Mutex::new(HashMap::new()),
        }
    }

    fn catalogue(
        &self,
        language: Option<&str>,
    ) -> std::result::Result<serde_json::Value, wire::CommandFailure> {
        let mut served = self
            .served
            .lock()
            .map_err(|_| failure(ErrorCode::LockPoisoned))?;
        let key = language.unwrap_or_default();
        if let Some(catalogue) = served.get(key) {
            return Ok(catalogue.clone());
        }
        let mut command = self.cli.as_ref().map_err(Clone::clone)?.command();
        command.args(request::catalogue_arguments(language));
        let output = self.children.read(CATALOGUE, command)?;
        match wire::decode("installation.catalogue", &output)? {
            wire::Outcome::Success { result, .. } => {
                served.insert(key.to_owned(), result.clone());
                Ok(result)
            }
            wire::Outcome::Refused { refusal } => Err(wire::CommandFailure::Refused(refusal)),
        }
    }

    fn act(&self, act: &request::Act, secret: Zeroizing<Vec<u8>>) -> Answer {
        let mut pending = self
            .pending
            .lock()
            .map_err(|_| failure(ErrorCode::LockPoisoned))?;
        if pending.as_ref().is_some_and(exchange::Handover::waiting) {
            return Err(failure(ErrorCode::CliBusy).into());
        }
        *pending = None;
        let answer = if act.hands_over {
            self.handover_act(act, secret, &mut pending)
        } else {
            let mut command = self.cli.as_ref().map_err(Clone::clone)?.command();
            command.args(request::act_arguments(act));
            let output = self
                .children
                .run_within(ACT, command, Some(secret), ACT_DEADLINE)?;
            settled("installation.act", &output)
        };
        log_answer(act, &answer);
        answer
    }

    fn handover_act(
        &self,
        act: &request::Act,
        secret: Zeroizing<Vec<u8>>,
        pending: &mut Option<exchange::Handover>,
    ) -> Answer {
        let pipes = exchange::Pipes::open()?;
        let command = self.handover_command(act, &pipes)?;
        let children = self.children.clone();
        match exchange::start(pipes, move |ends| {
            children.run_within_inheriting(ACT, command, Some(secret), ACT_DEADLINE, ends)
        })? {
            exchange::Started::Delivered { code, handover } => {
                *pending = Some(handover);
                Ok(ActAnswer::Handover {
                    recovery_code: code,
                })
            }
            exchange::Started::Settled(output) => settled("installation.act", &output?),
        }
    }

    #[cfg(windows)]
    fn handover_command(
        &self,
        act: &request::Act,
        pipes: &exchange::Pipes,
    ) -> Result<std::process::Command> {
        let mut command = self.bootstrap.as_ref().map_err(Clone::clone)?.command();
        command.args(request::windows_handover_arguments(
            act,
            pipes.handoff_number(),
            pipes.verification_number(),
        ));
        Ok(command)
    }

    #[cfg(not(windows))]
    fn handover_command(
        &self,
        act: &request::Act,
        pipes: &exchange::Pipes,
    ) -> Result<std::process::Command> {
        let mut command = self.cli.as_ref().map_err(Clone::clone)?.command();
        command.args(request::act_arguments(act));
        command.args(request::descriptor_arguments(
            pipes.handoff_number(),
            pipes.verification_number(),
        ));
        Ok(command)
    }

    fn read_back(&self, copy: Option<Zeroizing<Vec<u8>>>) -> Answer {
        let handover = self
            .pending
            .lock()
            .map_err(|_| failure(ErrorCode::LockPoisoned))?
            .take()
            .ok_or_else(|| failure(ErrorCode::InvalidArguments).with_reason("no_handover"))?;
        let declined = copy.is_none();
        let answer = match handover.finish(copy, ACT_DEADLINE) {
            Ok(output) => settled("installation.act", &output),
            Err(error) => Err(error.into()),
        };
        log::info!(
            "installation recovery code {}: {}",
            if declined { "declined" } else { "read back" },
            if answer.is_ok() { "answered" } else { "failed" }
        );
        answer
    }
}

/// The served result of a helper that answered, or the refusal it gave.
fn settled(leaf: &str, output: &super::sign_in::process::Output) -> Answer {
    match wire::decode(leaf, output)? {
        wire::Outcome::Success { result, .. } => Ok(ActAnswer::Settled { outcome: result }),
        wire::Outcome::Refused { refusal } => Err(wire::CommandFailure::Refused(refusal)),
    }
}

/// Log the act by name and how it ended, never a value it carried.
fn log_answer(act: &request::Act, answer: &Answer) {
    let ended = match answer {
        Ok(ActAnswer::Settled { outcome }) => outcome
            .get("stage")
            .and_then(serde_json::Value::as_str)
            .unwrap_or("settled"),
        Ok(ActAnswer::Handover { .. }) => "handover",
        Err(_) => "failed",
    };
    log::info!("installation act {}: {ended}", act.name);
}

fn raw(request: &Request<'_>) -> Result<Vec<u8>> {
    match request.body() {
        InvokeBody::Raw(bytes) => Ok(bytes.clone()),
        _ => Err(failure(ErrorCode::InvalidArguments)),
    }
}

/// Every act the runtime serves, with its form and wording, in `language`
/// when one is given.
#[tauri::command]
pub async fn installation_catalogue(
    state: State<'_, Arc<Installation>>,
    language: Option<String>,
) -> std::result::Result<serde_json::Value, wire::CommandFailure> {
    let language = language.map(request::language).transpose()?;
    let state = state.inner().clone();
    super::blocking(move || Ok(state.catalogue(language.as_deref()))).await?
}

/// Runs one act. The raw body is the document the command line reads on its
/// standard input; the act, its confirmation, its language and whether it
/// hands out a code travel as headers.
#[tauri::command]
pub async fn installation_act(
    state: State<'_, Arc<Installation>>,
    request: Request<'_>,
) -> std::result::Result<ActAnswer, wire::CommandFailure> {
    let header = |name: &str| {
        request
            .headers()
            .get(name)
            .and_then(|value| value.to_str().ok())
    };
    let act = request::Act::from_headers(header)?;
    let secret = request::act_document(Zeroizing::new(raw(&request)?))?;
    let state = state.inner().clone();
    super::blocking(move || Ok(state.act(&act, secret))).await?
}

/// Writes the person's copy of the delivered code back, or declines it with
/// an empty body, and answers how the act settled.
#[tauri::command]
pub async fn installation_recovery_read_back(
    state: State<'_, Arc<Installation>>,
    request: Request<'_>,
) -> std::result::Result<ActAnswer, wire::CommandFailure> {
    let body = Zeroizing::new(raw(&request)?);
    let copy = if body.is_empty() {
        None
    } else {
        Some(request::read_back_document(body)?)
    };
    let state = state.inner().clone();
    super::blocking(move || Ok(state.read_back(copy))).await?
}

/// A file the person chose for an act that reads one: its path, which the
/// form carries to the command line, and its name, which the window shows.
#[derive(Debug, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "InstallationPickedFile")
)]
pub struct PickedFile {
    path: String,
    name: String,
}

/// Opens the native dialog for one file of the kinds the served form names;
/// null when it closes without a choice. Only the kinds an installation act
/// reads are ever offered.
#[tauri::command]
pub async fn installation_pick_file<R: tauri::Runtime>(
    window: tauri::WebviewWindow<R>,
    filter_label: String,
    kinds: Option<Vec<String>>,
) -> std::result::Result<Option<PickedFile>, wire::CommandFailure> {
    if !super::picked_files::label_admitted(&filter_label) {
        return Err(failure(ErrorCode::InvalidArguments).into());
    }
    let kinds =
        super::picked_files::Kinds::narrowed(super::picked_files::Purpose::Installation, kinds)
            .map_err(|_| failure(ErrorCode::InvalidArguments))?;
    picked(window, super::picked_files::Pick::File, kinds, filter_label).await
}

/// Opens the native dialog for one folder, for an act whose served form says
/// it reads a backup folder as well as a file; null when it closes without a
/// choice.
#[tauri::command]
pub async fn installation_pick_folder<R: tauri::Runtime>(
    window: tauri::WebviewWindow<R>,
) -> std::result::Result<Option<PickedFile>, wire::CommandFailure> {
    let kinds =
        super::picked_files::Kinds::narrowed(super::picked_files::Purpose::Installation, None)
            .map_err(|_| failure(ErrorCode::InvalidArguments))?;
    picked(
        window,
        super::picked_files::Pick::Folder,
        kinds,
        String::new(),
    )
    .await
}

async fn picked<R: tauri::Runtime>(
    window: tauri::WebviewWindow<R>,
    pick: super::picked_files::Pick,
    kinds: super::picked_files::Kinds,
    filter_label: String,
) -> std::result::Result<Option<PickedFile>, wire::CommandFailure> {
    let chosen = super::picked_files::choose_kinds(window, pick, kinds, filter_label)
        .await
        .map_err(|_| failure(ErrorCode::DesktopUnavailable))?;
    let Some(path) = chosen.into_iter().next() else {
        return Ok(None);
    };
    let name = path
        .file_name()
        .and_then(|name| name.to_str())
        .map(str::to_owned)
        .ok_or_else(|| failure(ErrorCode::InvalidArguments))?;
    let path = path
        .into_os_string()
        .into_string()
        .map_err(|_| failure(ErrorCode::InvalidArguments))?;
    Ok(Some(PickedFile { path, name }))
}

pub fn commands<R: tauri::Runtime>() -> crate::app::Commands<R> {
    crate::app::commands![
        installation_catalogue,
        installation_act,
        installation_recovery_read_back,
        installation_pick_file,
        installation_pick_folder
    ]
}
