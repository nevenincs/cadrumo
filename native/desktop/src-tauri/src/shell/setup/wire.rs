//! The closed shapes of the window's setup snapshot and the setup actions the
//! window may ask for. The snapshot carries codes and locale-neutral facts
//! only: item ids, states and their reasons, step and failure codes, byte
//! counts, hosts, folders and versions. The window words every one of them
//! from its own catalogue. A value outside a closed set or a bound exceeded is
//! a host failure, never passed on.
use cadrumo_application::{
    error::application::{ApplicationError, ErrorCode, Operation},
    provisioning::{items::ItemId, local_ai::models::ModelName},
};
use serde::{Deserialize, Serialize};
use std::{collections::BTreeSet, error::Error};

const MAX_ITEMS: usize = 16;
const MAX_HOSTS: usize = 8;
const NAME_LIMIT: usize = 256;
const VERSION_LIMIT: usize = 128;
const PATH_LIMIT: usize = 4096;
const DETAILS_LIMIT: usize = 16 * 1024;

/// The parts a local AI plan is made of: its program, then the model the
/// person selected for each local role.
pub const PARTS: [&str; 6] = [
    "program",
    "download",
    "vision_transcription",
    "text_extraction",
    "column_role_mapping",
    "supply_nature_proposal",
];

fn invalid() -> ApplicationError {
    ApplicationError::new(ErrorCode::InvalidArguments, Operation::Cli)
}

/// Why a setup command was refused, as the stable code the window words.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupRefusalCode")
)]
#[serde(rename_all = "snake_case")]
pub enum Refusal {
    NotSignedIn,
    Busy,
    PlanChanged,
    NotPending,
    NotCancellable,
    Unavailable,
    /// The requested model cannot be handed to the engine: it is not on a turned-on
    /// local lane's model list, or its name is not one the engine can pull.
    ModelSelectionUnusable,
    /// The engine did not remove the model; what is stored is unchanged or reads
    /// again on the next check.
    ModelNotRemoved,
    /// The engine did not remove the browser; what is stored is unchanged or reads
    /// again on the next check.
    BrowserNotRemoved,
    /// The engine did not remove the local AI, or its program; what is stored is
    /// unchanged or reads again on the next check.
    LocalAiNotRemoved,
}

/// What the local AI's server does while its row is ready.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupServer"))]
#[serde(rename_all = "snake_case")]
pub enum Server {
    /// No server runs; it starts when a document is read.
    Dormant,
}

/// What the local AI still waits for while its row is absent and its program is set up.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupAwaits"))]
#[serde(rename_all = "snake_case")]
pub enum Awaits {
    /// A model downloaded from the person's list.
    Model,
}

/// What a removal deletes from this computer.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupRemoval"))]
#[serde(rename_all = "snake_case")]
pub enum Removal {
    /// The browser for the tax agency website.
    Browser,
    /// The local AI: its program, the models on the person's lists and its record.
    LocalAi,
    /// The local AI's program and record alone; every model stays.
    LocalAiProgram,
}

impl Removal {
    /// The item whose setup a removal waits for, and whose row it reads again.
    pub fn item(self) -> ItemId {
        match self {
            Self::Browser => ItemId::Browser,
            Self::LocalAi | Self::LocalAiProgram => ItemId::LocalAi,
        }
    }
}

/// What a command refuses with. Only the code crosses to the window.
#[derive(Debug, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupRefusal"))]
pub struct Refused {
    pub code: Refusal,
}

#[derive(Debug, Serialize)]
#[serde(untagged)]
pub enum CommandFailure {
    Host(ApplicationError),
    Refused(Refused),
}
impl From<ApplicationError> for CommandFailure {
    fn from(error: ApplicationError) -> Self {
        Self::Host(error)
    }
}
impl From<Refusal> for CommandFailure {
    fn from(code: Refusal) -> Self {
        Self::Refused(Refused { code })
    }
}

/// Why a setup command or one of its steps stopped, before the window is told by a
/// code alone. The window words `unavailable` as "the services are not answering"
/// whatever lay behind it, so that cause travels here for diagnostics to keep.
#[derive(Debug)]
pub enum Stop {
    /// A refusal the window words and the person can act on.
    Refused(Refusal),
    /// The window's `unavailable`, and the failure behind it.
    Unavailable(ApplicationError),
    /// A host failure: the window words only its code.
    Host(ApplicationError),
}

impl Stop {
    /// The window's `unavailable` for `reason`, a stable snake_case name of the cause.
    pub fn unavailable(reason: &'static str) -> Self {
        Self::Unavailable(
            ApplicationError::new(ErrorCode::SessionUnavailable, Operation::Cli)
                .with_reason(reason),
        )
    }

    /// This stop with `cause` chained to its failure. A refusal the person can act on
    /// has no failure to chain to.
    pub fn because<E: Error + Send + Sync + 'static>(self, cause: E) -> Self {
        match self {
            Self::Unavailable(error) => Self::Unavailable(error.caused_by(cause)),
            Self::Host(error) => Self::Host(error.caused_by(cause)),
            refused @ Self::Refused(_) => refused,
        }
    }

    /// The failure diagnostics keep for this stop, if it is one.
    pub fn cause(&self) -> Option<&ApplicationError> {
        match self {
            Self::Unavailable(error) | Self::Host(error) => Some(error),
            Self::Refused(_) => None,
        }
    }

    /// The refusal the window is told, unless it is told a host failure.
    pub fn refusal(&self) -> Option<Refusal> {
        match self {
            Self::Refused(code) => Some(*code),
            Self::Unavailable(_) => Some(Refusal::Unavailable),
            Self::Host(_) => None,
        }
    }
}

impl From<ApplicationError> for Stop {
    fn from(error: ApplicationError) -> Self {
        Self::Host(error)
    }
}

impl From<Refusal> for Stop {
    /// An `unavailable` is never left without its cause.
    fn from(code: Refusal) -> Self {
        match code {
            Refusal::Unavailable => Self::unavailable("setup_unavailable_unnamed"),
            code => Self::Refused(code),
        }
    }
}

impl From<Stop> for CommandFailure {
    fn from(stop: Stop) -> Self {
        match stop {
            Stop::Host(error) => error.into(),
            Stop::Refused(code) => code.into(),
            Stop::Unavailable(_) => Refusal::Unavailable.into(),
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupItemKind"))]
#[serde(rename_all = "snake_case")]
pub enum ItemKind {
    Browser,
    LocalAi,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupState"))]
#[serde(rename_all = "snake_case")]
pub enum State {
    Absent,
    Provisioning,
    Verifying,
    Ready,
    Stale,
    Failed,
    Blocked,
    Unknown,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupBlockedReason")
)]
#[serde(rename_all = "snake_case")]
pub enum BlockedReason {
    Offline,
    NeedsPerson,
    Hardware,
    NotInThisBuild,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupStaleReason")
)]
#[serde(rename_all = "snake_case")]
pub enum StaleReason {
    OlderRevision,
    ProgramTooOld,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupFailureCategory")
)]
#[serde(rename_all = "snake_case")]
pub enum Failure {
    Offline,
    HostUnreachable,
    ServerError,
    SecureConnectionFailed,
    BlockedByNetwork,
    DiskFull,
    NoPermission,
    DamagedDownload,
    NotEnoughMemory,
    MemoryBusy,
    ProgramMissing,
    ProgramNotRunning,
    EngineProgramUnusable,
    EnginePackageDamaged,
    Interrupted,
    NeedsSignIn,
    NotInThisBuild,
    Cancelled,
    Unexpected,
}

/// The one button a row offers, worded by the window.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupRecovery"))]
#[serde(rename_all = "snake_case")]
pub enum Recovery {
    SetUp,
    Update,
    TryAgain,
    Resume,
    CheckAgain,
    ReinstallEngineProgram,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupCheckMode")
)]
#[serde(rename_all = "snake_case")]
pub enum CheckMode {
    Quick,
    Full,
}

impl CheckMode {
    pub fn parse(text: &str) -> Option<Self> {
        match text {
            "quick" => Some(Self::Quick),
            "full" => Some(Self::Full),
            _ => None,
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupStep"))]
#[serde(rename_all = "snake_case")]
pub enum Step {
    Plan,
    Preflight,
    Download,
    Install,
    Verify,
    Cleanup,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupCheckKind")
)]
#[serde(rename_all = "snake_case")]
pub enum CheckKind {
    StatusQuick,
    StatusFull,
    Verify,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupCheckStage")
)]
#[serde(rename_all = "snake_case")]
pub enum CheckStage {
    Running,
    Done,
    Failed,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupRunStage"))]
#[serde(rename_all = "snake_case")]
pub enum RunStage {
    Planning,
    Review,
    Running,
    Settled,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupOutcome"))]
#[serde(rename_all = "snake_case")]
pub enum Outcome {
    Completed,
    NothingToDo,
    Rejected,
    PlanChanged,
    NotEnoughSpace,
    Interrupted,
    Cancelled,
    Failed,
}

/// What the profile's Google sign-in reads as, from the product's own status
/// read. The account is the profile's, not a setup item.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "GoogleAccountState")
)]
#[serde(rename_all = "snake_case")]
pub enum GoogleState {
    SignedIn,
    SignedOut,
    NotInThisBuild,
    Unknown,
}

/// The sign-in or sign-out this window started, while it runs or after it failed.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "GoogleActStage")
)]
#[serde(rename_all = "snake_case")]
pub enum GoogleStage {
    Idle,
    SigningIn,
    SigningOut,
    Failed,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    Apply,
    Reject,
}

impl Decision {
    pub fn parse(text: &str) -> Option<Self> {
        match text {
            "apply" => Some(Self::Apply),
            "reject" => Some(Self::Reject),
            _ => None,
        }
    }
}

/// One item's derived state, with exactly the reason it needs.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupRow"))]
#[serde(deny_unknown_fields)]
pub struct Row {
    #[cfg_attr(test, schemars(schema_with = "item_id_schema"))]
    pub item: String,
    pub kind: ItemKind,
    pub mode: CheckMode,
    pub state: State,
    pub stale_reason: Option<StaleReason>,
    pub blocked_reason: Option<BlockedReason>,
    pub failure: Option<Failure>,
    pub recovery: Option<Recovery>,
    /// The operator action that offers `recovery`, such as
    /// `operator.provision.browser`; present exactly when `recovery` is.
    pub recovery_action_id: Option<String>,
    pub version: Option<String>,
    pub size_bytes: Option<u64>,
    /// The removals the row offers, in the order they are listed; the window offers
    /// no other.
    pub removals: Vec<Removal>,
    /// What the local AI's server does while it is ready; on no other row or state.
    pub server: Option<Server>,
    /// What the local AI still waits for while it is absent and its program is set up;
    /// on no other row or state.
    pub awaits: Option<Awaits>,
}

/// A status read or a full check this window started. A settled check has
/// already replaced `rows`; a failed one leaves the earlier rows, except a
/// status read refused because the local engine record cannot be read, which
/// replaces them with the browser row alone.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupCheck"))]
#[serde(deny_unknown_fields)]
pub struct Check {
    pub operation_id: String,
    pub kind: CheckKind,
    pub stage: CheckStage,
    /// The category a failed check carried, worded as a row's failure is; absent while
    /// the check runs, when it is done, and when a failure carried no category.
    pub failure: Option<Failure>,
    /// Why the check was refused before the engine ran: the person's selection of local
    /// models could not be handed to it, or the local engine record cannot be read, when a
    /// status read still reads the browser alone. Present only on a failed check, and never
    /// with a `failure`.
    pub refusal: Option<Refusal>,
}

/// One part of the local AI's plan: its program, or the model one role reads
/// with. A part sharing an earlier part's download has size 0.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupPlanPart"))]
#[serde(deny_unknown_fields)]
pub struct PlanPart {
    pub part: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    pub download_bytes: Option<u64>,
    /// The folder this part is stored in.
    pub destination: Option<String>,
}

/// One entry of the plan a person approves: what, how large, from where and
/// where it is stored. Shown, never sent back.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupPlanEntry")
)]
#[serde(deny_unknown_fields)]
pub struct PlanEntry {
    #[cfg_attr(test, schemars(schema_with = "item_id_schema"))]
    pub item: String,
    pub download_bytes: Option<u64>,
    pub source_hosts: Vec<String>,
    /// The folder the entry as a whole is stored in; none for the local AI, whose parts
    /// each carry their own.
    pub destination: Option<String>,
    pub installs_outside_program: bool,
    /// Another entry of this plan that downloads the same files.
    #[cfg_attr(test, schemars(schema_with = "optional_item_id_schema"))]
    pub shares_download_with: Option<String>,
    /// The parts of the local AI, in the order setup carries them out; empty
    /// for any other item.
    pub parts: Vec<PlanPart>,
}

/// The plan awaiting approval. `plan_digest` is what an answer binds.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupReview"))]
#[serde(deny_unknown_fields)]
pub struct Review {
    pub plan_digest: String,
    pub entries: Vec<PlanEntry>,
    pub known_download_bytes: u64,
    pub has_unknown_size: bool,
    pub installs_outside_program: bool,
    pub required_bytes: u64,
    pub free_bytes: Option<u64>,
    pub space_sufficient: bool,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupRetry"))]
#[serde(deny_unknown_fields)]
pub struct Retry {
    pub attempt: u32,
    pub delay_s: u32,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupItemResult")
)]
#[serde(deny_unknown_fields)]
pub struct ItemResult {
    pub changed: bool,
    pub failure: Option<Failure>,
    pub transferred_bytes: u64,
}

/// How far one part of the local AI's setup came: its program, which names no model,
/// or the model one part pulls, which it always names so that model's own row finds its
/// progress. A part sharing an earlier part's model moves no bytes of its own.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupPartProgress")
)]
#[serde(deny_unknown_fields)]
pub struct PartProgress {
    pub part: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    pub step: Option<Step>,
    pub completed: Option<u64>,
    pub total: Option<u64>,
    pub result: Option<ItemResult>,
}

/// The item a setup sets up while it runs: its current step, byte progress
/// and last retry notice, then its result once setup settles.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupItemProgress")
)]
#[serde(deny_unknown_fields)]
pub struct ItemProgress {
    #[cfg_attr(test, schemars(schema_with = "item_id_schema"))]
    pub item: String,
    pub step: Option<Step>,
    pub completed: Option<u64>,
    pub total: Option<u64>,
    pub retry: Option<Retry>,
    pub result: Option<ItemResult>,
    /// The local AI's parts in the order setup carries them out; empty for any other item.
    pub parts: Vec<PartProgress>,
}

/// One item's setup this window started or joined.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupRun"))]
#[serde(deny_unknown_fields)]
pub struct Run {
    /// The one item this setup sets up.
    #[cfg_attr(test, schemars(schema_with = "item_id_schema"))]
    pub item: String,
    pub operation_id: String,
    pub stage: RunStage,
    pub review: Option<Review>,
    pub items: Vec<ItemProgress>,
    pub cancellable: bool,
    pub cancel_requested: bool,
    pub outcome: Option<Outcome>,
    /// Why the setup failed; present exactly when `outcome` is `failed`.
    pub failure: Option<Failure>,
}

/// The signed-in profile's Google account: not a setup item.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "GoogleAccount"))]
#[serde(deny_unknown_fields)]
pub struct Google {
    /// Null until the profile's sign-in has been read.
    pub state: Option<GoogleState>,
    /// The signed-in account's address; present only when signed in.
    pub email: Option<String>,
    /// The profile's saved folder, only with a stored Drive grant.
    pub drive_folder_id: Option<String>,
    pub stage: GoogleStage,
    /// Why the sign-in or sign-out failed; present exactly when `stage` is
    /// `failed`.
    pub failure: Option<Failure>,
    /// Whether the failed act's effect is unknown: Google may hold a grant
    /// for it although the profile stored no sign-in. `false` unless `stage`
    /// is `failed`.
    pub effect_unknown: bool,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "SetupSnapshot"))]
#[serde(deny_unknown_fields)]
pub struct Snapshot {
    /// Empty until the first status read settles.
    pub rows: Vec<Row>,
    /// Null until the first status read settles, as are the next two.
    pub rows_mode: Option<CheckMode>,
    /// Every item ready or usable: Cadrumo is set up.
    pub complete: Option<bool>,
    /// Setup cannot complete on this computer's hardware.
    pub hardware_limited: Option<bool>,
    pub check: Option<Check>,
    /// Each item's setup, at most one per item, in the engine's item order.
    pub runs: Vec<Run>,
    pub google: Google,
    /// The redacted report "Copy details" puts on the clipboard.
    pub details: String,
}

/// The schema of an item id: the window reads it under its own name.
#[cfg(test)]
fn item_id_schema(generator: &mut schemars::SchemaGenerator) -> schemars::Schema {
    generator.definitions_mut().insert(
        "SetupItemId".into(),
        serde_json::json!({"type": "string", "description": "`browser` or `local_ai`."}),
    );
    schemars::json_schema!({"$ref": "#/$defs/SetupItemId"})
}

#[cfg(test)]
fn optional_item_id_schema(generator: &mut schemars::SchemaGenerator) -> schemars::Schema {
    let item = item_id_schema(generator);
    schemars::json_schema!({"anyOf": [item, {"type": "null"}]})
}

/// `browser` or `local_ai`.
pub fn is_item_id(text: &str) -> bool {
    matches!(text, "browser" | "local_ai")
}

pub fn is_hex64(text: &str) -> bool {
    text.len() == 64
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn is_host(text: &str) -> bool {
    let labels: Vec<&str> = text.split('.').collect();
    text.len() <= 253
        && labels.len() >= 2
        && labels.iter().all(|label| {
            !label.is_empty()
                && label.len() <= 63
                && !label.starts_with('-')
                && !label.ends_with('-')
                && label
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        })
}

fn plain(text: &str, limit: usize) -> bool {
    !text.is_empty() && text.len() <= limit && !text.chars().any(char::is_control)
}

fn plain_option(text: Option<&String>, limit: usize) -> bool {
    text.is_none_or(|text| plain(text, limit))
}

/// The engine item a stopped operation's registered refusal stands for: the
/// browser, for the plain refusal that it is not usable here. Whether setup
/// can act on it is the item's row to say.
pub fn refused_item(error_detail: &serde_json::Value) -> Option<ItemId> {
    (error_detail["error_code"] == "REFUSED_BROWSER_NOT_READY").then_some(ItemId::Browser)
}

/// An operator action's identifier: `operator.` and dotted lower-case words.
pub fn is_action_id(text: &str) -> bool {
    text.len() <= 64
        && text.strip_prefix("operator.").is_some_and(|rest| {
            rest.split('.').all(|word| {
                word.bytes().next().is_some_and(|b| b.is_ascii_lowercase())
                    && word
                        .bytes()
                        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
            })
        })
}

fn unique<'a>(values: impl IntoIterator<Item = &'a String>) -> bool {
    let mut seen = BTreeSet::new();
    values.into_iter().all(|value| seen.insert(value.as_str()))
}

impl Row {
    fn valid(&self) -> bool {
        let reasons = [
            self.stale_reason.is_some(),
            self.blocked_reason.is_some(),
            self.failure.is_some(),
        ];
        is_item_id(&self.item)
            && plain_option(self.version.as_ref(), VERSION_LIMIT)
            && self.recovery.is_some() == self.recovery_action_id.is_some()
            && self.recovery_action_id.as_deref().is_none_or(is_action_id)
            && reasons.iter().filter(|present| **present).count() <= 1
            && (self.stale_reason.is_none() || self.state == State::Stale)
            && (self.blocked_reason.is_none() || self.state == State::Blocked)
            && (self.failure.is_none() || self.state == State::Failed)
            && (self.server.is_none()
                || (self.state == State::Ready && self.kind == ItemKind::LocalAi))
            && (self.awaits.is_none()
                || (self.state == State::Absent && self.kind == ItemKind::LocalAi))
            && self
                .removals
                .iter()
                .all(|removal| removal.item().as_str() == self.item)
            && self
                .removals
                .iter()
                .enumerate()
                .all(|(index, removal)| !self.removals[..index].contains(removal))
    }
}

impl PlanEntry {
    fn valid(&self) -> bool {
        is_item_id(&self.item)
            && !self.source_hosts.is_empty()
            && self.source_hosts.len() <= MAX_HOSTS
            && self.source_hosts.iter().all(|host| is_host(host))
            && unique(&self.source_hosts)
            && plain_option(self.destination.as_ref(), PATH_LIMIT)
            && (self.parts.is_empty() || self.item == "local_ai")
            && self.parts.len() <= PARTS.len()
            && unique(self.parts.iter().map(|part| &part.part))
            && self.parts.iter().all(|part| {
                PARTS.contains(&part.part.as_str())
                    && plain_option(part.destination.as_ref(), PATH_LIMIT)
                    && if part.part == "download" {
                        part.model
                            .as_deref()
                            .is_some_and(|model| ModelName::parse(model).is_ok())
                    } else {
                        part.model.is_none()
                    }
            })
            && self
                .shares_download_with
                .as_deref()
                .is_none_or(|other| is_item_id(other) && other != self.item)
    }
}

impl Check {
    fn valid(&self) -> bool {
        is_hex64(&self.operation_id)
            && (self.refusal.is_none()
                || (self.stage == CheckStage::Failed && self.failure.is_none()))
    }
}

impl Review {
    fn valid(&self) -> bool {
        is_hex64(&self.plan_digest)
            && !self.entries.is_empty()
            && self.entries.len() <= MAX_ITEMS
            && unique(self.entries.iter().map(|entry| &entry.item))
            && self.entries.iter().all(PlanEntry::valid)
            && self.space_sufficient
                == self
                    .free_bytes
                    .is_some_and(|free| free >= self.required_bytes)
    }
}

fn bytes_valid(completed: Option<u64>, total: Option<u64>) -> bool {
    completed.is_some() == total.is_some()
        && completed
            .zip(total)
            .is_none_or(|(completed, total)| total > 0 && completed <= total)
}

impl PartProgress {
    fn valid(&self) -> bool {
        PARTS.contains(&self.part.as_str())
            && bytes_valid(self.completed, self.total)
            && if self.part == "program" {
                self.model.is_none()
            } else {
                self.model
                    .as_deref()
                    .is_some_and(|model| ModelName::parse(model).is_ok())
            }
    }
}

impl ItemProgress {
    fn valid(&self) -> bool {
        is_item_id(&self.item)
            && bytes_valid(self.completed, self.total)
            && self
                .retry
                .as_ref()
                .is_none_or(|retry| retry.attempt >= 2 && retry.delay_s >= 1)
            && (self.parts.is_empty() || self.item == "local_ai")
            && self.parts.len() <= PARTS.len()
            && unique(self.parts.iter().map(|part| &part.part))
            && self.parts.iter().all(PartProgress::valid)
    }
}

impl Run {
    fn valid(&self) -> bool {
        let settled = self.stage == RunStage::Settled;
        is_item_id(&self.item)
            && is_hex64(&self.operation_id)
            && (self.stage == RunStage::Review) == self.review.is_some()
            && self.review.as_ref().is_none_or(|review| {
                review.valid() && review.entries.iter().all(|entry| entry.item == self.item)
            })
            && self.items.len() <= 1
            && self
                .items
                .iter()
                .all(|item| item.item == self.item && item.valid())
            && settled == self.outcome.is_some()
            && (self.outcome == Some(Outcome::Failed)) == self.failure.is_some()
            && !(settled && self.cancellable)
    }
}

impl Snapshot {
    /// Whether every value is inside its closed set and bound.
    pub fn valid(&self) -> bool {
        let read = self.rows_mode.is_some();
        self.rows.len() <= MAX_ITEMS
            && unique(self.rows.iter().map(|row| &row.item))
            && self.rows.iter().all(Row::valid)
            && read == self.complete.is_some()
            && (read || self.rows.is_empty())
            && self.check.as_ref().is_none_or(Check::valid)
            && self.runs.len() <= MAX_ITEMS
            && unique(self.runs.iter().map(|run| &run.item))
            && unique(self.runs.iter().map(|run| &run.operation_id))
            && self.runs.iter().all(Run::valid)
            && (self.google.stage == GoogleStage::Failed) == self.google.failure.is_some()
            && (self.google.email.is_none() || self.google.state == Some(GoogleState::SignedIn))
            && plain_option(self.google.email.as_ref(), NAME_LIMIT)
            && self.google.drive_folder_id.as_ref().is_none_or(|id| {
                self.google.state == Some(GoogleState::SignedIn)
                    && !matches!(
                        self.google.stage,
                        GoogleStage::SigningIn | GoogleStage::SigningOut
                    )
                    && is_drive_folder_id(id)
            })
            && self.details.len() <= DETAILS_LIMIT
            && !self.details.chars().any(|c| c.is_control() && c != '\n')
    }
}

pub(super) fn is_drive_folder_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 256
        && id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'_' || c == b'-')
}

/// A catalogue model the person requested without assigning a document task.
#[derive(Clone, Debug, Deserialize, PartialEq)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "SetupModelDownload")
)]
#[serde(deny_unknown_fields)]
pub struct ModelDownload {
    pub lane: String,
    pub model: String,
}

/// One setup action the window asked for, in its closed form.
#[derive(Clone, Debug, PartialEq)]
pub enum Action {
    Observe,
    Check(CheckMode),
    Verify(Option<Vec<String>>),
    /// Setting up one item; with `reinstall`, the local AI with its program installed
    /// afresh.
    Start {
        item: ItemId,
        resume: bool,
        reinstall: bool,
        download: Option<ModelDownload>,
    },
    Answer {
        operation_id: String,
        plan_digest: String,
        decision: Decision,
    },
    Cancel {
        operation_id: String,
    },
    /// Removing one local model no role selects.
    RemoveModel {
        model: String,
    },
    /// Removing the browser, or the local AI or its program, from this computer.
    Remove(Removal),
    GoogleSignIn,
    GoogleSignOut,
}

fn items(items: Option<Vec<String>>) -> Result<Option<Vec<String>>, ApplicationError> {
    match items {
        None => Ok(None),
        Some(items)
            if !items.is_empty()
                && items.len() <= MAX_ITEMS
                && items.iter().all(|item| is_item_id(item))
                && unique(&items) =>
        {
            Ok(Some(items))
        }
        Some(_) => Err(invalid()),
    }
}

/// A status read.
pub fn check_request(mode: &str) -> Result<Action, ApplicationError> {
    Ok(Action::Check(CheckMode::parse(mode).ok_or_else(invalid)?))
}

/// A full check of `items`, or of every item.
pub fn verify_request(selected: Option<Vec<String>>) -> Result<Action, ApplicationError> {
    Ok(Action::Verify(items(selected)?))
}

/// Plans the setup of one item, or one explicitly requested catalogue model download.
/// A reinstall is the local AI's alone, and is neither a resume nor a download.
pub fn start_request(
    item: &str,
    resume: bool,
    reinstall: bool,
    download: Option<ModelDownload>,
) -> Result<Action, ApplicationError> {
    let item = ItemId::parse(item).ok_or_else(invalid)?;
    if reinstall && (item != ItemId::LocalAi || resume || download.is_some()) {
        return Err(invalid());
    }
    if let Some(download) = &download
        && (item != ItemId::LocalAi
            || !plain(&download.lane, NAME_LIMIT)
            || ModelName::parse(&download.model).is_err())
    {
        return Err(invalid());
    }
    Ok(Action::Start {
        item,
        resume,
        reinstall,
        download,
    })
}

/// The answer to the plan whose digest the window showed.
pub fn answer_request(
    operation_id: &str,
    plan_digest: &str,
    decision: &str,
) -> Result<Action, ApplicationError> {
    let decision = Decision::parse(decision).ok_or_else(invalid)?;
    if !is_hex64(operation_id) || !is_hex64(plan_digest) {
        return Err(invalid());
    }
    Ok(Action::Answer {
        operation_id: operation_id.to_owned(),
        plan_digest: plan_digest.to_owned(),
        decision,
    })
}

/// Removing the local model `model`, named as a selection names it.
pub fn remove_model_request(model: &str) -> Result<Action, ApplicationError> {
    ModelName::parse(model).map_err(|_| invalid())?;
    Ok(Action::RemoveModel {
        model: model.to_owned(),
    })
}

/// Removing what `removal` names from this computer.
pub fn remove_request(removal: Removal) -> Action {
    Action::Remove(removal)
}

/// Cancelling the setup this window started.
pub fn cancel_request(operation_id: &str) -> Result<Action, ApplicationError> {
    if !is_hex64(operation_id) {
        return Err(invalid());
    }
    Ok(Action::Cancel {
        operation_id: operation_id.to_owned(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};

    /// The snapshot a document describes, when every value is inside its bounds.
    fn parsed(snapshot: Value) -> Option<Snapshot> {
        serde_json::from_value::<Snapshot>(snapshot)
            .ok()
            .filter(Snapshot::valid)
    }

    fn row() -> Value {
        json!({
            "item": "browser", "kind": "browser", "mode": "quick", "state": "absent",
            "stale_reason": null, "blocked_reason": null, "failure": null, "recovery": "set_up",
            "recovery_action_id": "operator.provision.browser",
            "version": null, "size_bytes": 180000000, "removals": [], "server": null,
            "awaits": null,
        })
    }

    fn review() -> Value {
        json!({
            "plan_digest": "a".repeat(64),
            "entries": [{
                "item": "browser", "download_bytes": 100, "source_hosts": ["cdn.playwright.dev"],
                "destination": "C:\\Cadrumo\\components\\playwright",
                "installs_outside_program": false, "shares_download_with": null,
                "parts": [],
            }],
            "known_download_bytes": 100, "has_unknown_size": false,
            "installs_outside_program": false, "required_bytes": 1073741944,
            "free_bytes": 2000000000, "space_sufficient": true,
        })
    }

    fn run(stage: &str) -> Value {
        json!({
            "item": "browser", "operation_id": "b".repeat(64), "stage": stage,
            "review": if stage == "review" { review() } else { Value::Null },
            "items": [{
                "item": "browser", "step": "download", "completed": 40, "total": 100,
                "retry": {"attempt": 2, "delay_s": 4}, "result": null, "parts": [],
            }],
            "cancellable": stage == "running", "cancel_requested": false,
            "outcome": if stage == "settled" { json!("completed") } else { Value::Null },
            "failure": null,
        })
    }

    fn snapshot() -> Value {
        json!({
            "rows": [row()], "rows_mode": "quick", "complete": false, "hardware_limited": false,
            "check": {
                "operation_id": "c".repeat(64), "kind": "status_quick", "stage": "done",
                "failure": null, "refusal": null,
            },
            "runs": [run("review")],
            "google": {"state": "signed_out", "email": null, "drive_folder_id": null, "stage": "idle", "failure": null, "effect_unknown": false},
            "details": "Cadrumo setup details\nitem: browser; state: absent; check: quick\n",
        })
    }

    /// A named change to a valid document.
    type Case = (&'static str, fn(&mut Value));

    #[test]
    fn a_snapshot_parses_into_the_closed_shapes_and_serializes_as_the_window_reads_it() {
        let shown = parsed(snapshot()).expect("a valid snapshot");
        assert_eq!(serde_json::to_value(&shown).unwrap(), snapshot());
        assert_eq!(shown.runs[0].stage, RunStage::Review);
        for stage in ["planning", "running", "settled"] {
            let mut next = snapshot();
            next["runs"] = json!([run(stage)]);
            assert!(parsed(next).is_some(), "{stage}");
        }
    }

    #[test]
    fn an_absent_local_ai_whose_program_is_set_up_carries_the_model_it_awaits() {
        let mut awaiting = snapshot();
        awaiting["rows"][0]["item"] = json!("local_ai");
        awaiting["rows"][0]["kind"] = json!("local_ai");
        awaiting["rows"][0]["recovery"] = Value::Null;
        awaiting["rows"][0]["recovery_action_id"] = Value::Null;
        awaiting["rows"][0]["awaits"] = json!("model");
        let shown = parsed(awaiting.clone()).expect("a valid snapshot");
        assert_eq!(shown.rows[0].awaits, Some(Awaits::Model));
        assert_eq!(serde_json::to_value(&shown).unwrap(), awaiting);
    }

    #[test]
    fn a_value_outside_a_closed_set_or_a_bound_is_a_host_failure() {
        let cases: [Case; 26] = [
            ("unknown state", |s| s["rows"][0]["state"] = json!("broken")),
            ("a server on another item", |s| {
                s["rows"][0]["state"] = json!("ready");
                s["rows"][0]["recovery"] = Value::Null;
                s["rows"][0]["recovery_action_id"] = Value::Null;
                s["rows"][0]["server"] = json!("dormant")
            }),
            ("unknown server", |s| {
                s["rows"][0]["server"] = json!("asleep")
            }),
            ("a model awaited on another item", |s| {
                s["rows"][0]["awaits"] = json!("model")
            }),
            ("a model awaited by a local AI that is not absent", |s| {
                s["rows"][0]["item"] = json!("local_ai");
                s["rows"][0]["kind"] = json!("local_ai");
                s["rows"][0]["state"] = json!("ready");
                s["rows"][0]["recovery"] = Value::Null;
                s["rows"][0]["recovery_action_id"] = Value::Null;
                s["rows"][0]["awaits"] = json!("model")
            }),
            ("unknown awaited part", |s| {
                s["rows"][0]["item"] = json!("local_ai");
                s["rows"][0]["kind"] = json!("local_ai");
                s["rows"][0]["awaits"] = json!("program")
            }),
            ("another item's removal", |s| {
                s["rows"][0]["removals"] = json!(["local_ai_program"])
            }),
            ("a removal twice", |s| {
                s["rows"][0]["removals"] = json!(["browser", "browser"])
            }),
            ("unknown removal", |s| {
                s["rows"][0]["removals"] = json!(["everything"])
            }),
            ("a word", |s| {
                s["rows"][0]["sentence"] = json!("Not set up yet.")
            }),
            ("bad item", |s| s["rows"][0]["item"] = json!("printer")),
            ("action without recovery", |s| {
                s["rows"][0]["recovery"] = Value::Null
            }),
            ("reason on another state", |s| {
                s["rows"][0]["failure"] = json!("offline")
            }),
            ("duplicate rows", |s| {
                let copy = s["rows"][0].clone();
                s["rows"].as_array_mut().unwrap().push(copy)
            }),
            ("bad host", |s| {
                s["runs"][0]["review"]["entries"][0]["source_hosts"] = json!(["https://x.y"])
            }),
            ("no hosts", |s| {
                s["runs"][0]["review"]["entries"][0]["source_hosts"] = json!([])
            }),
            ("bad digest", |s| {
                s["runs"][0]["review"]["plan_digest"] = json!("A".repeat(64))
            }),
            ("space mismatch", |s| {
                s["runs"][0]["review"]["space_sufficient"] = json!(false)
            }),
            ("review outside review", |s| {
                s["runs"][0]["stage"] = json!("running")
            }),
            ("progress beyond total", |s| {
                s["runs"][0]["items"][0]["completed"] = json!(101)
            }),
            ("first attempt retry", |s| {
                s["runs"][0]["items"][0]["retry"]["attempt"] = json!(1)
            }),
            ("unknown outcome", |s| {
                s["runs"][0]["outcome"] = json!("done")
            }),
            ("google failure off a failed act", |s| {
                s["google"]["failure"] = json!("offline")
            }),
            ("google address while signed out", |s| {
                s["google"]["email"] = json!("person@example.com")
            }),
            ("part outside the local AI", |s| {
                s["runs"][0]["review"]["entries"][0]["parts"] =
                    json!([{"part": "program", "download_bytes": null}])
            }),
            ("rows before a read", |s| {
                s["rows_mode"] = Value::Null;
                s["complete"] = Value::Null
            }),
        ];
        for (name, change) in cases {
            let mut changed = snapshot();
            change(&mut changed);
            assert!(parsed(changed).is_none(), "{name}");
        }
    }

    #[test]
    fn a_settled_run_carries_its_outcome_and_a_failed_one_its_failure() {
        let mut settled = snapshot();
        settled["runs"] = json!([run("settled")]);
        settled["runs"][0]["outcome"] = json!("failed");
        assert!(parsed(settled.clone()).is_none());
        settled["runs"][0]["failure"] = json!("unexpected");
        assert!(parsed(settled.clone()).is_some());
        settled["runs"][0]["cancellable"] = json!(true);
        assert!(parsed(settled).is_none());
    }

    #[test]
    fn a_model_download_requires_the_local_ai_item_and_valid_catalogue_identifiers() {
        let request = || {
            Some(ModelDownload {
                lane: "synthetic_local_api".into(),
                model: "synthetic-model:test".into(),
            })
        };
        assert!(start_request("local_ai", false, false, request()).is_ok());
        assert!(start_request("browser", false, false, request()).is_err());
        assert!(
            start_request(
                "local_ai",
                false,
                false,
                Some(ModelDownload {
                    lane: "".into(),
                    model: "synthetic-model:test".into()
                })
            )
            .is_err()
        );
        assert!(
            start_request(
                "local_ai",
                false,
                false,
                Some(ModelDownload {
                    lane: "synthetic_local_api".into(),
                    model: "../outside".into()
                })
            )
            .is_err()
        );
    }

    #[test]
    fn actions_name_only_items_and_choices_in_their_closed_forms() {
        assert_eq!(
            check_request("full").unwrap(),
            Action::Check(CheckMode::Full)
        );
        assert!(check_request("deep").is_err());
        assert_eq!(verify_request(None).unwrap(), Action::Verify(None));
        assert_eq!(
            start_request("local_ai", true, false, None).unwrap(),
            Action::Start {
                item: ItemId::LocalAi,
                resume: true,
                reinstall: false,
                download: None,
            }
        );
        assert_eq!(
            start_request("local_ai", false, true, None).unwrap(),
            Action::Start {
                item: ItemId::LocalAi,
                resume: false,
                reinstall: true,
                download: None,
            }
        );
        // A reinstall is the local AI's program alone: never the browser's, a resume or a
        // model download.
        assert!(start_request("browser", false, true, None).is_err());
        assert!(start_request("local_ai", true, true, None).is_err());
        assert!(
            start_request(
                "local_ai",
                false,
                true,
                Some(ModelDownload {
                    lane: "synthetic_local_api".into(),
                    model: "synthetic-model:test".into(),
                })
            )
            .is_err()
        );
        for item in ["", "printer", "browser,local_ai", "google"] {
            assert!(start_request(item, false, false, None).is_err(), "{item}");
        }
        for selected in [
            vec![],
            vec!["printer".to_owned()],
            vec!["browser".to_owned(), "browser".to_owned()],
            vec!["local_model.text_extraction".to_owned()],
            vec!["google".to_owned()],
        ] {
            assert!(
                verify_request(Some(selected.clone())).is_err(),
                "{selected:?}"
            );
        }
        let digest = "d".repeat(64);
        assert_eq!(
            answer_request(&"e".repeat(64), &digest, "apply").unwrap(),
            Action::Answer {
                operation_id: "e".repeat(64),
                plan_digest: digest.clone(),
                decision: Decision::Apply,
            }
        );
        assert!(answer_request(&"e".repeat(64), &digest, "approve").is_err());
        assert!(answer_request("e", &digest, "reject").is_err());
        assert!(answer_request(&"e".repeat(64), &"D".repeat(64), "reject").is_err());
        assert!(cancel_request(&"e".repeat(63)).is_err());
        assert_eq!(
            cancel_request(&"e".repeat(64)).unwrap(),
            Action::Cancel {
                operation_id: "e".repeat(64)
            }
        );
        assert_eq!(
            remove_model_request("synthetic-text:test").unwrap(),
            Action::RemoveModel {
                model: "synthetic-text:test".to_owned()
            }
        );
        assert!(remove_model_request("").is_err());
        assert!(remove_model_request("not a model").is_err());
        assert_eq!(
            remove_request(Removal::LocalAiProgram),
            Action::Remove(Removal::LocalAiProgram)
        );
    }

    fn with_parts() -> Value {
        let mut planned = snapshot();
        planned["runs"][0]["item"] = json!("local_ai");
        planned["runs"][0]["items"][0]["item"] = json!("local_ai");
        let entry = &mut planned["runs"][0]["review"]["entries"][0];
        entry["item"] = json!("local_ai");
        entry["parts"] = json!([
            {"part": "program", "download_bytes": null,
             "destination": "/state/components/ollama"},
            {"part": "text_extraction", "download_bytes": 100,
             "destination": "/state/models/ollama"},
        ]);
        planned
    }

    #[test]
    fn the_local_ais_entry_carries_its_program_and_the_roles_it_pulls_for() {
        let shown = parsed(with_parts()).expect("a valid snapshot");
        assert_eq!(serde_json::to_value(&shown).unwrap(), with_parts());
        let cases: [Case; 5] = [
            ("an entry of another item", |e| e["item"] = json!("browser")),
            ("a part folder past the path bound", |e| {
                e["parts"][0]["destination"] = json!("x".repeat(PATH_LIMIT + 1))
            }),
            ("a part outside the roles", |e| {
                e["parts"][1]["part"] = json!("weather")
            }),
            ("a part twice", |e| e["parts"][1]["part"] = json!("program")),
            ("a field the plan no longer carries", |e| {
                e["advisories"] = json!([])
            }),
        ];
        for (name, change) in cases {
            let mut changed = with_parts();
            change(&mut changed["runs"][0]["review"]["entries"][0]);
            assert!(parsed(changed).is_none(), "{name}");
        }
    }

    /// A snapshot with the browser's setup running beside the local AI's, whose program
    /// has finished downloading and whose model is on its way.
    fn side_by_side() -> Value {
        let mut both = snapshot();
        let mut local_ai = run("running");
        local_ai["item"] = json!("local_ai");
        local_ai["operation_id"] = json!("f".repeat(64));
        local_ai["items"] = json!([{
            "item": "local_ai", "step": "download", "completed": 150, "total": 300,
            "retry": null, "result": null,
            "parts": [
                {"part": "program", "step": "install", "completed": 100, "total": 100,
                 "result": null},
                {"part": "text_extraction", "model": "synthetic-text:test", "step": "download",
                 "completed": 50, "total": 200, "result": null},
            ],
        }]);
        both["runs"] = json!([run("running"), local_ai]);
        both
    }

    #[test]
    fn each_item_has_its_own_run_and_the_local_ai_its_parts() {
        let shown = parsed(side_by_side()).expect("a valid snapshot");
        assert_eq!(serde_json::to_value(&shown).unwrap(), side_by_side());
        assert_eq!(
            shown
                .runs
                .iter()
                .map(|run| run.item.as_str())
                .collect::<Vec<_>>(),
            ["browser", "local_ai"]
        );
        let cases: [Case; 10] = [
            ("two runs of one item", |s| {
                s["runs"][1]["item"] = json!("browser");
                s["runs"][1]["items"][0]["item"] = json!("browser");
                s["runs"][1]["items"][0]["parts"] = json!([]);
            }),
            ("one operation twice", |s| {
                s["runs"][1]["operation_id"] = json!("b".repeat(64))
            }),
            ("progress of another item", |s| {
                s["runs"][0]["items"][0]["item"] = json!("local_ai")
            }),
            ("parts outside the local AI", |s| {
                s["runs"][0]["items"][0]["parts"] = s["runs"][1]["items"][0]["parts"].clone()
            }),
            ("a part outside the plan's parts", |s| {
                s["runs"][1]["items"][0]["parts"][1]["part"] = json!("weather")
            }),
            ("a part twice", |s| {
                s["runs"][1]["items"][0]["parts"][1]["part"] = json!("program");
                s["runs"][1]["items"][0]["parts"][1]["model"] = Value::Null;
            }),
            ("a model on the program", |s| {
                s["runs"][1]["items"][0]["parts"][0]["model"] = json!("synthetic-text:test")
            }),
            ("a model part without its model", |s| {
                s["runs"][1]["items"][0]["parts"][1]["model"] = Value::Null
            }),
            ("a model the engine cannot pull", |s| {
                s["runs"][1]["items"][0]["parts"][1]["model"] = json!("../outside")
            }),
            ("a part beyond its total", |s| {
                s["runs"][1]["items"][0]["parts"][1]["completed"] = json!(201)
            }),
        ];
        for (name, change) in cases {
            let mut changed = side_by_side();
            change(&mut changed);
            assert!(parsed(changed).is_none(), "{name}");
        }
    }

    #[test]
    fn a_check_the_selection_refused_carries_that_refusal_and_no_failure() {
        let refused = |change: fn(&mut Value)| {
            let mut snapshot = snapshot();
            snapshot["check"]["stage"] = json!("failed");
            snapshot["check"]["refusal"] = json!("model_selection_unusable");
            change(&mut snapshot["check"]);
            parsed(snapshot)
        };
        let shown = refused(|_| ()).expect("a valid snapshot");
        assert_eq!(
            shown.check.as_ref().and_then(|check| check.refusal),
            Some(Refusal::ModelSelectionUnusable)
        );
        assert!(refused(|check| check["refusal"] = json!("not_signed_in")).is_some());
        assert!(refused(|check| check["failure"] = json!("offline")).is_none());
        assert!(refused(|check| check["stage"] = json!("running")).is_none());
        assert!(refused(|check| check["refusal"] = json!("pigeon")).is_none());
    }

    #[test]
    fn a_refusal_serializes_as_its_code_only() {
        for (refusal, code) in [
            (Refusal::NotCancellable, "not_cancellable"),
            (Refusal::ModelSelectionUnusable, "model_selection_unusable"),
            (Refusal::ModelNotRemoved, "model_not_removed"),
            (Refusal::BrowserNotRemoved, "browser_not_removed"),
            (Refusal::LocalAiNotRemoved, "local_ai_not_removed"),
        ] {
            assert_eq!(
                serde_json::to_value(CommandFailure::from(refusal)).unwrap(),
                json!({"code": code})
            );
        }
    }

    #[test]
    fn the_window_is_told_a_stops_code_and_its_cause_stays_with_diagnostics() {
        let unavailable = Stop::unavailable("setup_runtime_not_ready")
            .because(std::io::Error::from(std::io::ErrorKind::ConnectionRefused));
        assert_eq!(
            unavailable.cause().and_then(|error| error.io_kind),
            Some(std::io::ErrorKind::ConnectionRefused),
            "the cause is chained for diagnostics"
        );
        assert_eq!(
            serde_json::to_value(CommandFailure::from(unavailable)).unwrap(),
            json!({"code": "unavailable"})
        );
        let contract = Stop::Host(
            ApplicationError::new(ErrorCode::ReadFailed, Operation::Cli)
                .with_reason("setup_local_models_contract"),
        );
        assert_eq!(contract.refusal(), None);
        let shown = serde_json::to_value(CommandFailure::from(contract)).unwrap();
        assert_eq!(
            shown["code"], "read_failed",
            "a host failure crosses as its error code"
        );
    }

    #[test]
    fn a_refusal_the_person_can_act_on_has_no_failure_but_unavailable_is_never_unexplained() {
        for refusal in [
            Refusal::NotSignedIn,
            Refusal::Busy,
            Refusal::ModelSelectionUnusable,
        ] {
            let stop = Stop::from(refusal);
            assert!(stop.cause().is_none(), "{refusal:?}");
            assert_eq!(stop.refusal(), Some(refusal));
        }
        let stop = Stop::from(Refusal::Unavailable);
        assert_eq!(stop.refusal(), Some(Refusal::Unavailable));
        assert_eq!(
            stop.cause().and_then(|error| error.reason.as_deref()),
            Some("setup_unavailable_unnamed")
        );
    }
}
