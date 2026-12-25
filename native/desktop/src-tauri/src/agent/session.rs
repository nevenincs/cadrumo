//! The agent session the column is served: the closed list of commands
//! behind `AgentSession` and `AgentViews`, each answered from the gateway or
//! refused with a typed code where nothing honest can answer.
//!
//! A conversation is a chain of runs, each continuing the one before, named by its
//! first run's id. Every run starts in the profile's one agent workspace,
//! which the launcher reports when it is ready, and the provider catalog is
//! read for it. A reply is one run.

use super::{
    Refused,
    gateway::{self, Client},
    records::{
        AgentKind, AgentRecord, DocumentReference, Pending, PersonKind, PersonRecord, RanWith,
        ReplyKind, ReplyRecord, Snapshot, ToolKindTag, ToolRecord, TurnRecord, Usage,
    },
    sse,
    stream::{Approval, Mapping, Questionnaire, Step, StreamEvent, failure_of, reach_of},
    supervisor::{Supervisor, protocol::Gateway, protocol::State},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    io::Read,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    thread,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tauri::ipc::Channel;

/// How often a stream that broke is reopened from its cursor before it is
/// reported lost.
const RECONNECTS: usize = 3;
/// `MAX_RUN_MESSAGE_CHARS`.
const MESSAGE_LIMIT: usize = 65_536;
/// `MAX_RUN_TITLE_CHARS`.
const TITLE_LIMIT: usize = 200;
/// The largest page the run listing serves, and how many runs are read.
const PAGE: usize = 100;
const LISTED: usize = 2_000;
/// How many messages a continuing run is seeded with, at most.
const SEEDED: usize = 20;
/// `MAX_RUN_ATTACHMENTS`: the most stored documents one message names.
const REFERENCE_LIMIT: usize = 32;
/// `MAX_ATTACHMENT_NAME_LENGTH`.
const NAME_LIMIT: usize = 255;
/// How many documents one listing page asks for.
const DOCUMENT_PAGE: usize = 500;
/// The run statuses a run does not leave.
const SETTLED: &[&str] = &["completed", "failed", "cancelled", "paused", "archived"];

fn lock<T>(mutex: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

fn refused(code: &str) -> Refused {
    Refused::new(code.to_owned())
}

fn text<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value.get(key).and_then(Value::as_str)
}

/// A composed answer as the command serves it: the JSON document it
/// serializes to, whose objects order their keys as every other answer the
/// column reads does.
fn answer(composed: &impl serde::Serialize) -> Result<Value, Refused> {
    serde_json::to_value(composed).map_err(|_| refused("agent_host_failed"))
}

/// The selection a send names: a catalog lane, by provider and transport,
/// and one of its models, as a run start takes them.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Selection {
    pub provider: String,
    pub transport: String,
    pub model: String,
    pub effort: Option<String>,
}

/// A stored document a message names: a file stored for its conversation, by
/// its name and the digest it was listed with. Its bytes stay
/// where they are; the agent reads them there.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DocumentRef {
    pub name: String,
    pub sha256: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SendRequest {
    pub conversation_id: String,
    pub text: String,
    pub selection: Selection,
    #[serde(default)]
    pub attachments: Vec<DocumentRef>,
    /// The agent's skills the message names, which the run loads before it
    /// answers.
    #[serde(default)]
    pub skills: Vec<String>,
    /// Accepts the model change the agent refused to make unasked, for this
    /// one run of a continued conversation.
    #[serde(default)]
    pub acknowledge_selection_change: bool,
    /// The conversation, by its first run's id, a new conversation starts from
    /// the history of.
    #[serde(default)]
    pub carries_from: Option<String>,
}

/// The most skills one message may load.
const SKILL_LIMIT: usize = 8;
/// The most of a tool call's details the transcript previews, and the
/// characters of each.
const DETAIL_BLOCKS: usize = 8;
const DETAIL_LIMIT: usize = 4_000;

/// A bundled skill's name as the agent writes one: `cadrumo-`, then a
/// lowercase letter or digit and up to 118 more of those or hyphens.
pub fn skill_name(name: &str) -> bool {
    name.strip_prefix("cadrumo-").is_some_and(|rest| {
        let bytes = rest.as_bytes();
        (1..=119).contains(&bytes.len())
            && (bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit())
            && bytes
                .iter()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'-')
    })
}

/// Which page of a conversation's stored documents a listing asks for: those
/// after a name, whose names hold some text. A conversation reserved here and
/// not sent yet has its own storage too.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DocumentsQuery {
    pub conversation_id: String,
    pub after: Option<String>,
    pub q: Option<String>,
}

/// `_is_plain_name`, as far as the host can tell: one file name, never a path.
pub fn plain_name(name: &str) -> bool {
    !name.is_empty()
        && name.chars().count() <= NAME_LIMIT
        && name != "."
        && name != ".."
        && !name.chars().any(|c| {
            c.is_control() || matches!(c, '/' | '\\' | '<' | '>' | ':' | '"' | '|' | '?' | '*')
        })
}

/// A SHA-256 digest as the agent writes one: 64 lowercase hex digits.
fn digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// A listing's checks before anything is asked of the gateway: the name the
/// page starts after and the text names are filtered by, if any.
pub fn admit_documents(query: &DocumentsQuery) -> Result<(Option<&str>, Option<&str>), Refused> {
    if !gateway::run_id(&query.conversation_id) {
        return Err(refused("agent_invalid_request"));
    }
    let after = query.after.as_deref();
    if after.is_some_and(|after| !plain_name(after)) {
        return Err(refused("agent_invalid_request"));
    }
    let q = query.q.as_deref().filter(|q| !q.is_empty());
    if q.is_some_and(|q| q.chars().count() > NAME_LIMIT || q.chars().any(char::is_control)) {
        return Err(refused("agent_invalid_request"));
    }
    Ok((after, q))
}

pub fn admit_document_removal(conversation: &str, name: Option<&str>) -> Result<(), Refused> {
    if !gateway::run_id(conversation)
        || name.is_some_and(|name| !plain_name(name) || name.starts_with('.'))
    {
        return Err(refused("agent_invalid_request"));
    }
    Ok(())
}

/// One stored document as the column reads it: its name, size, time, digest
/// and type, and nothing else the agent says of it. The agent states each of
/// them for every stored document; one without its type is not read as one.
pub fn document_record(item: &Value) -> Result<Value, Refused> {
    let name = text(item, "name").filter(|name| plain_name(name));
    let sha256 = text(item, "sha256").filter(|sha| digest(sha));
    let size = item.get("size_bytes").and_then(Value::as_u64);
    let modified = text(item, "modified_at");
    let media_type = text(item, "media_type").filter(|media| !media.is_empty());
    match (name, sha256, size, modified, media_type) {
        (Some(name), Some(sha256), Some(size), Some(modified), Some(media_type)) => Ok(json!({
            "name": name,
            "size_bytes": size,
            "modified_at": modified,
            "sha256": sha256,
            "media_type": media_type,
        })),
        _ => Err(refused("agent_gateway_unreadable")),
    }
}

/// The agent's answer to a clarification, passed on as it states it once it
/// reads as the answer for this very request: whether it was accepted and
/// what became of the action it asked about.
pub fn clarification_reply(reply: Value, target: &RequestRef) -> Result<Value, Refused> {
    let answers_this = text(&reply, "run_id") == Some(target.reply_id.as_str())
        && text(&reply, "request_id") == Some(target.request_id.as_str())
        && reply.get("accepted").is_some_and(Value::is_boolean)
        && text(&reply, "action_status").is_some();
    if answers_this {
        Ok(reply)
    } else {
        Err(refused("agent_gateway_unreadable"))
    }
}

/// One listing page as the column reads it: each document by its name, size,
/// time, digest and type, and the name the next page starts after, or null
/// at the end. An entry that does not read as a document refuses the page.
pub fn documents_page(page: &Value) -> Result<Value, Refused> {
    let unreadable = || refused("agent_gateway_unreadable");
    let documents = page
        .get("attachments")
        .and_then(Value::as_array)
        .ok_or_else(unreadable)?
        .iter()
        .map(document_record)
        .collect::<Result<Vec<_>, _>>()?;
    let next_after = match page.get("next_after") {
        None | Some(Value::Null) => Value::Null,
        Some(Value::String(name)) if plain_name(name) => json!(name),
        Some(_) => return Err(unreadable()),
    };
    Ok(json!({ "documents": documents, "next_after": next_after }))
}

/// The stored documents a user message names, as its history echoes them.
fn echoed_documents(message: &Value) -> Vec<DocumentReference> {
    message
        .get("attachments")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|item| {
            let name = text(item, "name").filter(|name| plain_name(name))?;
            Some(DocumentReference {
                name: name.to_owned(),
                sha256: text(item, "sha256")
                    .filter(|sha| digest(sha))
                    .map(str::to_owned),
                media_type: text(item, "media_type").map(str::to_owned),
            })
        })
        .collect()
}

/// The skills a user message loaded, as its history echoes them: names of
/// the skill grammar only.
fn echoed_skills(message: &Value) -> Vec<String> {
    message
        .get("skills")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .filter(|name| skill_name(name))
        .map(str::to_owned)
        .collect()
}

/// What a tool call's history says of it, as text to preview: its text
/// blocks, the call's input and its result as the agent worded them, each cut
/// to `DETAIL_LIMIT` characters, then the places it touched. Diffs and
/// terminals are named by their path only.
fn tool_details(call: &Value) -> Vec<String> {
    let blocks = call
        .get("content")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|block| match text(block, "content_type") {
            Some("text") => text(block, "text").filter(|text| !text.trim().is_empty()),
            Some("diff") => text(block, "path"),
            _ => None,
        });
    let places = call
        .get("locations")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|place| {
            let path = text(place, "path").filter(|path| !path.is_empty())?;
            Some(match place.get("line").and_then(Value::as_u64) {
                Some(line) => format!("{path}:{line}"),
                None => path.to_owned(),
            })
        });
    blocks
        .map(str::to_owned)
        .chain(places)
        .take(DETAIL_BLOCKS)
        .map(|detail| match detail.char_indices().nth(DETAIL_LIMIT) {
            Some((cut, _)) => format!("{}…", &detail[..cut]),
            None => detail,
        })
        .collect()
}

/// Which pending request of which reply an answer is for.
#[derive(Deserialize)]
pub struct RequestRef {
    pub reply_id: String,
    pub request_id: String,
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Answer {
    Answers { answers: HashMap<String, String> },
    Message { text: String },
    Decline,
}

/// The body `clarifications/{id}/respond` takes: the answers, a message
/// that continues the run as the continuation's prompt, or a decline.
pub fn clarification_body(answer: &Answer) -> Result<Value, Refused> {
    match answer {
        Answer::Answers { answers } => Ok(json!({ "answers": answers })),
        Answer::Decline => Ok(json!({ "decline": true })),
        Answer::Message { text } => {
            if text.trim().is_empty() || text.chars().count() > MESSAGE_LIMIT {
                return Err(refused("agent_invalid_request"));
            }
            Ok(json!({ "prompt": text }))
        }
    }
}

/// A send's checks before anything is asked of the gateway.
pub fn admit_send(request: &SendRequest) -> Result<(), Refused> {
    let invalid = || refused("agent_invalid_request");
    let text_len = request.text.chars().count();
    if request.text.trim().is_empty() || text_len > MESSAGE_LIMIT {
        return Err(invalid());
    }
    if !gateway::run_id(&request.conversation_id) {
        return Err(invalid());
    }
    let selection = &request.selection;
    if !matches!(selection.transport.as_str(), "api" | "cli") {
        return Err(invalid());
    }
    for field in [&selection.provider, &selection.model] {
        if field.is_empty() || field.len() > 512 || field.chars().any(char::is_control) {
            return Err(invalid());
        }
    }
    if selection
        .effort
        .as_deref()
        .is_some_and(|effort| !gateway::effort(effort))
    {
        return Err(invalid());
    }
    if let Some(source) = &request.carries_from
        && (!gateway::run_id(source)
            || *source == request.conversation_id
            || request.acknowledge_selection_change)
    {
        return Err(invalid());
    }
    let mut named = HashSet::new();
    if request.attachments.len() > REFERENCE_LIMIT
        || !request.attachments.iter().all(|reference| {
            plain_name(&reference.name)
                && digest(&reference.sha256)
                && named.insert(reference.name.as_str())
        })
    {
        return Err(invalid());
    }
    let mut skills = HashSet::new();
    if request.skills.len() > SKILL_LIMIT
        || !request
            .skills
            .iter()
            .all(|name| skill_name(name) && skills.insert(name.as_str()))
    {
        return Err(invalid());
    }
    Ok(())
}

/// The run start a send makes: its run, its message, its agent in the
/// profile's workspace, the predecessor it continues, and for a
/// conversation's first run the title the person gave it, else one from the
/// message's first line. A continued run carries the person's acknowledgement
/// of a model change; a first run may carry the settled run whose history it
/// starts from.
pub fn start_body(
    run_id: &str,
    request: &SendRequest,
    workspace_root: &str,
    continues: Option<&str>,
    named: Option<&str>,
    carries_from_run_id: Option<&str>,
) -> Value {
    let selection = &request.selection;
    let mut agent = json!({
        "provider": selection.provider,
        "transport": selection.transport,
        "model": selection.model,
        "workspace_root": workspace_root,
    });
    if let Some(effort) = &selection.effort {
        agent["effort"] = json!(effort);
    }
    let mut body = json!({ "run_id": run_id, "message": request.text, "agent": agent });
    if !request.attachments.is_empty() {
        body["attachments"] = request
            .attachments
            .iter()
            .map(|reference| json!({ "name": reference.name, "sha256": reference.sha256 }))
            .collect();
    }
    if !request.skills.is_empty() {
        body["skills"] = json!(request.skills);
    }
    match continues {
        Some(predecessor) => {
            body["continues_run_id"] = json!(predecessor);
            if request.acknowledge_selection_change {
                body["acknowledge_selection_change"] = json!(true);
            }
        }
        None => {
            if let Some(source) = carries_from_run_id {
                body["carries_from_run_id"] = json!(source);
            }
            let title: String = named
                .or_else(|| {
                    request
                        .text
                        .lines()
                        .map(str::trim)
                        .find(|line| !line.is_empty())
                })
                .unwrap_or_default()
                .chars()
                .take(TITLE_LIMIT)
                .collect();
            if !title.is_empty() {
                body["title"] = json!(title);
            }
        }
    }
    body
}

/// What the agent says of the history a new conversation carried over, as the
/// column reads it, or `None` where it states none or states it malformed.
pub fn carry_facts(started: &Value) -> Option<Value> {
    let carry = started.get("carry")?.as_object()?;
    let source = carry.get("source_run_id")?.as_str()?;
    let lane = match carry.get("source_lane")? {
        Value::Null => Value::Null,
        Value::String(lane)
            if (1..=64).contains(&lane.chars().count()) && !lane.chars().any(char::is_control) =>
        {
            json!(lane)
        }
        _ => return None,
    };
    let limit = match carry.get("limit")? {
        Value::Null => Value::Null,
        Value::String(limit) if matches!(limit.as_str(), "receipts" | "cut") => json!(limit),
        _ => return None,
    };
    let count = |name: &str| carry.get(name)?.as_u64();
    gateway::run_id(source).then_some(())?;
    Some(json!({
        "source_run_id": source,
        "source_lane": lane,
        "carried_turns": count("carried_turns")?,
        "omitted_turns": count("omitted_turns")?,
        "carried_tokens": count("carried_tokens")?,
        "omitted_tokens": count("omitted_tokens")?,
        "limit": limit,
    }))
}

/// The answer to a send: the reply it started, and the carry where the agent
/// states a well-formed one.
pub fn send_answer(run_id: &str, started: &Value) -> Value {
    let mut answer = json!({ "reply_id": run_id });
    if let Some(carry) = carry_facts(started) {
        answer["carry"] = carry;
    }
    answer
}

/// A title the person gave a conversation: one line of 1 to `TITLE_LIMIT`
/// characters once trimmed, with no control characters in it.
pub fn admit_title(title: &str) -> Result<String, Refused> {
    let title = title.trim();
    let length = title.chars().count();
    if length == 0 || length > TITLE_LIMIT || title.chars().any(char::is_control) {
        return Err(refused("agent_invalid_request"));
    }
    Ok(title.to_owned())
}

/// Whether the agent's answer to a conversation's deletion says every run of
/// it is gone. A partial deletion is finished by asking again.
pub fn deletion_complete(answer: &Value) -> Result<(), Refused> {
    match answer.get("complete").and_then(Value::as_bool) {
        Some(true) => Ok(()),
        Some(false) => Err(refused("agent_conversation_delete_incomplete")),
        None => Err(refused("agent_gateway_unreadable")),
    }
}

/// The questionnaires and approvals a run waits on, from its status and its
/// history, which alone lists pending permissions.
pub fn pending_of(run: &str, status: &Value, history: &Value) -> Pending {
    let mut mapping = Mapping::new(run);
    let questionnaires: Vec<Questionnaire> = status
        .get("pending_clarification")
        .and_then(|pending| pending.get("request_id"))
        .and_then(Value::as_str)
        .map(str::to_owned)
        .and_then(|request| mapping.questionnaire(&request, status))
        .and_then(|event| match event {
            StreamEvent::Questions { questionnaire, .. } => Some(questionnaire),
            _ => None,
        })
        .into_iter()
        .collect();
    let approvals: Vec<Approval> = history
        .get("state")
        .and_then(|state| state.get("pending_permissions"))
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|permission| {
            let mut frame = permission.clone();
            frame["api_version"] = json!("v1");
            frame["type"] = json!("permission_request");
            let mut fresh = Mapping::new(run);
            fresh
                .frame(&frame.to_string())
                .into_iter()
                .find_map(|step| match step {
                    Step::Emit(event) => match *event {
                        StreamEvent::Approval { approval, .. } => Some(approval),
                        _ => None,
                    },
                    _ => None,
                })
        })
        .collect();
    Pending {
        questionnaires,
        approvals,
    }
}

/// One run as the listing names it, with the run it continues.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Run {
    pub id: String,
    pub status: String,
    pub title: Option<String>,
    pub created_at: String,
    pub updated_at: String,
    pub predecessor: Option<String>,
}

impl Run {
    fn live(&self) -> bool {
        !SETTLED.contains(&self.status.as_str())
    }
}

/// The runs grouped into chains, each from its first run to its last.
pub fn chains(runs: &[Run]) -> Vec<Vec<Run>> {
    let by_id: HashMap<&str, usize> = runs
        .iter()
        .enumerate()
        .map(|(index, run)| (run.id.as_str(), index))
        .collect();
    let mut roots = vec![None; runs.len()];
    for index in 0..runs.len() {
        if roots[index].is_some() {
            continue;
        }
        let mut path: Vec<usize> = Vec::new();
        let mut positions: HashMap<usize, usize> = HashMap::new();
        let mut current = index;
        let root = loop {
            if let Some(root) = roots[current] {
                break root;
            }
            if let Some(&at) = positions.get(&current) {
                // Malformed cycles still have one deterministic group and
                // cannot turn a listing into an unbounded walk.
                break *path[at..].iter().min_by_key(|&&i| &runs[i].id).unwrap();
            }
            positions.insert(current, path.len());
            path.push(current);
            match runs[current]
                .predecessor
                .as_deref()
                .and_then(|id| by_id.get(id))
            {
                Some(&parent) => current = parent,
                None => break current,
            }
        };
        for index in path {
            roots[index] = Some(root);
        }
    }
    let mut positions = HashMap::new();
    let mut grouped: Vec<(String, Vec<Run>)> = Vec::new();
    for (index, run) in runs.iter().enumerate() {
        let root = roots[index].unwrap();
        let position = *positions.entry(root).or_insert_with(|| {
            grouped.push((runs[root].id.clone(), Vec::new()));
            grouped.len() - 1
        });
        grouped[position].1.push(run.clone());
    }
    grouped
        .into_iter()
        .map(|(head, mut chain)| {
            // The head first, then by creation: ISO instants of one format
            // order as text.
            chain.sort_by(|a, b| {
                (a.id != head)
                    .cmp(&(b.id != head))
                    .then_with(|| a.created_at.cmp(&b.created_at))
            });
            chain
        })
        .collect()
}

/// A conversation as the column lists it.
pub fn conversation_record(chain: &[Run]) -> Value {
    json!({
        "id": chain[0].id,
        "title": chain[0].title.clone().unwrap_or_default(),
        "last_active_at": chain.iter().map(|run| run.updated_at.as_str()).max().unwrap_or_default(),
        "archived": chain.iter().all(|run| run.status == "archived"),
    })
}

/// How many of a continuing run's first messages repeat the end of the run
/// it continues: the seed it was started with.
pub fn seeded(previous: &[(String, String)], messages: &[(String, String)]) -> usize {
    (1..=SEEDED.min(messages.len()).min(previous.len()))
        .rev()
        .find(|&count| messages[..count] == previous[previous.len() - count..])
        .unwrap_or(0)
}

fn ran_with(status: &Value) -> Option<RanWith> {
    let (Some(agent), selection) = (status.get("agent"), status.get("selection")) else {
        return None;
    };
    let field = |key: &str| {
        agent
            .get(key)
            .filter(|value| !value.is_null())
            .or_else(|| selection.and_then(|selection| selection.get(key)))
            .cloned()
            .unwrap_or(Value::Null)
    };
    let transport = field("transport");
    if !transport.is_string() {
        return None;
    }
    let shown = |key: &str| {
        selection
            .and_then(|selection| selection.get(key))
            .cloned()
            .unwrap_or(Value::Null)
    };
    Some(RanWith {
        provider: field("provider"),
        transport,
        provider_display_name: shown("provider_display_name"),
        model: field("model"),
        model_display_name: shown("model_display_name"),
        effort: field("effort"),
    })
}

/// The run a message was carried from, where the agent names one.
fn carried_from(message: &Value) -> Option<String> {
    text(message, "carried_from_run_id")
        .filter(|run| !run.is_empty())
        .map(str::to_owned)
}

/// A conversation's records, oldest first: per run, the person's messages,
/// its tool calls, the agent's messages, and the run's own record. Each
/// message is listed once: a continuing run's seed is left out. Messages are
/// listed under the ids cadrumo-agent gives them.
pub fn history_records(runs: &[(String, Value, Value)]) -> Vec<TurnRecord> {
    let mut records = Vec::new();
    let mut previous: Vec<(String, String)> = Vec::new();
    for (run, status, history) in runs {
        let state = history.get("state").cloned().unwrap_or(Value::Null);
        let messages: Vec<&Value> = state
            .get("messages")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter(|message| matches!(text(message, "role"), Some("user" | "assistant")))
            .collect();
        let transcript: Vec<(String, String)> = messages
            .iter()
            .map(|message| {
                (
                    text(message, "role").unwrap_or_default().to_owned(),
                    text(message, "content").unwrap_or_default().to_owned(),
                )
            })
            .collect();
        let skip = seeded(&previous, &transcript);
        let own = &messages[skip..];
        for message in own.iter().filter(|m| text(m, "role") == Some("user")) {
            records.push(TurnRecord::Person(PersonRecord {
                kind: PersonKind::Only,
                id: text(message, "message_id").map(str::to_owned),
                reply_id: run.clone(),
                text: text(message, "content").unwrap_or_default().to_owned(),
                sent_at: message.get("timestamp").cloned().unwrap_or(Value::Null),
                attachments: echoed_documents(message),
                skills: echoed_skills(message),
                carried_from_run_id: carried_from(message),
            }));
        }
        for call in state
            .get("tool_calls")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            records.push(TurnRecord::Tool(ToolRecord {
                kind: ToolKindTag::Only,
                reply_id: run.clone(),
                id: text(call, "tool_call_id").map(str::to_owned),
                title: text(call, "title").map(str::to_owned),
                tool_kind: text(call, "kind").map(str::to_owned),
                status: text(call, "status").map(str::to_owned),
                tool_server: text(call, "tool_server").map(str::to_owned),
                tool_name: text(call, "tool_name").map(str::to_owned),
                tool_reach: reach_of(text(call, "tool_reach")),
                failure: failure_of(call.get("failure")),
                details: tool_details(call),
            }));
        }
        for message in own.iter().filter(|m| text(m, "role") == Some("assistant")) {
            records.push(TurnRecord::Agent(AgentRecord {
                kind: AgentKind::Only,
                id: text(message, "message_id").map(str::to_owned),
                reply_id: run.clone(),
                text: text(message, "content").unwrap_or_default().to_owned(),
                carried_from_run_id: carried_from(message),
            }));
        }
        let usage = history
            .get("usage")
            .and_then(|usage| usage.get("total"))
            .map(|total| {
                let count = |key: &str| total.get(key).cloned().unwrap_or(Value::Null);
                Usage {
                    input_tokens: count("input_tokens"),
                    output_tokens: count("output_tokens"),
                }
            });
        let copied = |key: &str| status.get(key).cloned().unwrap_or(Value::Null);
        records.push(TurnRecord::Reply(Box::new(ReplyRecord {
            kind: ReplyKind::Only,
            id: run.clone(),
            status: status
                .get("status")
                .or_else(|| state.get("status"))
                .cloned()
                .unwrap_or(Value::Null),
            provider_condition: copied("provider_condition"),
            failure_reason: copied("failure_reason"),
            queued_messages: status.get("queued_messages").cloned().unwrap_or(json!(0)),
            selection: ran_with(status),
            usage,
        })));
        previous = transcript;
    }
    records
}

/// Now, as an ISO instant in UTC.
fn now() -> String {
    let seconds = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_secs());
    let days = i64::try_from(seconds / 86_400).unwrap_or_default();
    let rest = seconds % 86_400;
    // Days to a civil date (Howard Hinnant's algorithm).
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}Z",
        rest / 3_600,
        rest % 3_600 / 60,
        rest % 60
    )
}

/// A fresh run id, in the gateway's grammar.
fn mint_run_id() -> Result<String, Refused> {
    let mut bytes = [0u8; 12];
    getrandom::fill(&mut bytes).map_err(|_| refused("agent_host_failed"))?;
    Ok(bytes
        .iter()
        .fold(String::from("r"), |id, byte| id + &format!("{byte:02x}")))
}

struct Pump {
    run: String,
    mapping: Arc<Mutex<Mapping>>,
    stopped: Arc<AtomicBool>,
}

struct Watch {
    conversation: String,
    channel: Channel<StreamEvent>,
    pumps: Vec<Pump>,
}

/// Completed run reads are reused only while the fresh listing still names
/// the same revision. Bound both retained payload and entry count.
const HISTORY_CACHE_BYTES: usize = 8 * 1024 * 1024;
const HISTORY_CACHE_RUNS: usize = 64;
const HISTORY_READERS: usize = 4;

type RunRead = (String, Value, Value);

#[derive(Default)]
struct HistoryCache {
    gateway: Option<Gateway>,
    entries: std::collections::VecDeque<(Run, Value, Value, usize)>,
    bytes: usize,
}

impl HistoryCache {
    fn get(&mut self, run: &Run) -> Option<RunRead> {
        let at = self
            .entries
            .iter()
            .position(|(held, _, _, _)| held == run)?;
        let entry = self.entries.remove(at)?;
        let answer = (run.id.clone(), entry.1.clone(), entry.2.clone());
        self.entries.push_back(entry);
        Some(answer)
    }

    fn insert(&mut self, run: &Run, status: &Value, history: &Value) {
        if run.live()
            || run.updated_at.is_empty()
            || text(status, "status") != Some(run.status.as_str())
        {
            return;
        }
        let bytes = serde_json::to_vec(&(status, history))
            .map(|bytes| bytes.len())
            .unwrap_or(usize::MAX);
        if bytes > HISTORY_CACHE_BYTES {
            return;
        }
        self.entries.retain(|(held, _, _, size)| {
            if held.id == run.id {
                self.bytes -= size;
                false
            } else {
                true
            }
        });
        while self.bytes + bytes > HISTORY_CACHE_BYTES || self.entries.len() >= HISTORY_CACHE_RUNS {
            if let Some((_, _, _, size)) = self.entries.pop_front() {
                self.bytes -= size;
            }
        }
        self.entries
            .push_back((run.clone(), status.clone(), history.clone(), bytes));
        self.bytes += bytes;
    }
}

/// The session state one host holds.
#[derive(Default)]
pub struct Session {
    history_cache: Mutex<HistoryCache>,
    watches: Mutex<HashMap<u32, Watch>>,
    /// Every run the host has seen, and the run it continues.
    known: Mutex<HashMap<String, Option<String>>>,
    /// Conversations started here whose first run has not been sent yet.
    reserved: Mutex<Vec<(String, String)>>,
    /// Titles given to reserved conversations, sent with their first run.
    named: Mutex<HashMap<String, String>>,
}

impl Session {
    /// The gateway, while the service is ready.
    pub fn gateway(supervisor: &Supervisor) -> Result<Gateway, Refused> {
        match (supervisor.gateway(), supervisor.status().state) {
            (Some(gateway), State::Ready { .. }) => Ok(gateway),
            (_, State::Refused { code }) => Err(Refused::new(
                serde_json::to_value(code)
                    .ok()
                    .and_then(|code| code.as_str().map(str::to_owned))
                    .unwrap_or_else(|| "agent_service_failed".to_owned()),
            )),
            _ => Err(refused("agent_service_not_ready")),
        }
    }

    fn known(&self, reply: &str) -> Result<(), Refused> {
        if lock(&self.known).contains_key(reply) {
            Ok(())
        } else {
            Err(refused("agent_reply_unknown"))
        }
    }

    /// Every run, with the run each continues, read once per run.
    fn runs(&self, client: &Client) -> Result<Vec<Run>, Refused> {
        let mut runs = Vec::new();
        let mut offset = 0;
        while offset < LISTED {
            let page = client.runs(offset, PAGE)?;
            let listed = page
                .get("runs")
                .and_then(Value::as_array)
                .ok_or_else(|| refused("agent_gateway_unreadable"))?;
            let ids = listed
                .iter()
                .map(|run| {
                    text(run, "run_id")
                        .filter(|id| gateway::run_id(id))
                        .ok_or_else(|| refused("agent_gateway_unreadable"))
                })
                .collect::<Result<Vec<_>, _>>()?;
            let mut known = lock(&self.known).clone();
            let missing: Vec<&str> = ids
                .iter()
                .copied()
                .filter(|id| !known.contains_key(*id))
                .collect();
            for batch in missing.chunks(HISTORY_READERS) {
                let predecessors = thread::scope(|scope| {
                    let jobs = batch
                        .iter()
                        .map(|&id| (id, scope.spawn(move || client.run_status(id))))
                        .collect::<Vec<_>>();
                    jobs.into_iter()
                        .map(|(id, job)| {
                            let status =
                                job.join().map_err(|_| refused("agent_service_failed"))??;
                            let predecessor = text(&status, "continues_run_id")
                                .filter(|id| gateway::run_id(id))
                                .map(str::to_owned);
                            Ok((id.to_owned(), predecessor))
                        })
                        .collect::<Result<Vec<_>, Refused>>()
                })?;
                lock(&self.known).extend(predecessors.iter().cloned());
                known.extend(predecessors);
            }
            for (run, id) in listed.iter().zip(ids) {
                let predecessor = known.get(id).cloned().flatten();
                runs.push(Run {
                    id: id.to_owned(),
                    status: text(run, "status").unwrap_or_default().to_owned(),
                    title: text(run, "title").map(str::to_owned),
                    created_at: text(run, "created_at").unwrap_or_default().to_owned(),
                    updated_at: text(run, "updated_at").unwrap_or_default().to_owned(),
                    predecessor,
                });
            }
            offset += listed.len();
            if listed.is_empty() || page.get("truncated").and_then(Value::as_bool) != Some(true) {
                break;
            }
        }
        Ok(runs)
    }

    /// The runs of one conversation, first to last; none for one started
    /// here and not sent yet.
    fn chain(&self, client: &Client, conversation: &str) -> Result<Vec<Run>, Refused> {
        if !gateway::run_id(conversation) {
            return Err(refused("agent_invalid_request"));
        }
        let chain = chains(&self.runs(client)?)
            .into_iter()
            .find(|chain| chain[0].id == conversation);
        match chain {
            Some(chain) => Ok(chain),
            None if lock(&self.reserved)
                .iter()
                .any(|(id, _)| id == conversation) =>
            {
                Ok(Vec::new())
            }
            None => Err(refused("agent_conversation_unknown")),
        }
    }

    /// Reserves the id the conversation's first run will have.
    pub fn start_conversation(&self, supervisor: &Supervisor) -> Result<Value, Refused> {
        Self::gateway(supervisor)?;
        let id = mint_run_id()?;
        let at = now();
        lock(&self.reserved).push((id.clone(), at.clone()));
        Ok(json!({ "id": id, "title": "", "last_active_at": at, "archived": false }))
    }

    pub fn conversations(&self, supervisor: &Supervisor) -> Result<Value, Refused> {
        let client = Client::new(&Self::gateway(supervisor)?);
        let chains = chains(&self.runs(&client)?);
        let mut records: Vec<Value> = chains
            .iter()
            .map(|chain| conversation_record(chain))
            .collect();
        let started: HashSet<&str> = chains.iter().map(|chain| chain[0].id.as_str()).collect();
        let named = lock(&self.named);
        for (id, at) in lock(&self.reserved).iter() {
            if !started.contains(id.as_str()) {
                let title = named.get(id).map(String::as_str).unwrap_or_default();
                records.push(
                    json!({ "id": id, "title": title, "last_active_at": at, "archived": false }),
                );
            }
        }
        Ok(Value::Array(records))
    }

    /// Gives the conversation the person's title. One not sent yet keeps it
    /// here until its first run carries it; one the agent holds is renamed
    /// there, on its first run.
    pub fn rename(
        &self,
        supervisor: &Supervisor,
        conversation: &str,
        title: &str,
    ) -> Result<(), Refused> {
        let title = admit_title(title)?;
        let client = Client::new(&Self::gateway(supervisor)?);
        if self.chain(&client, conversation)?.is_empty() {
            lock(&self.named).insert(conversation.to_owned(), title);
            return Ok(());
        }
        client.rename_conversation(conversation, &title).map(|_| ())
    }

    /// Deletes the conversation: every run of it and the documents stored for
    /// it, which the agent removes. One not sent yet is only forgotten here.
    pub fn delete(&self, supervisor: &Supervisor, conversation: &str) -> Result<(), Refused> {
        let client = Client::new(&Self::gateway(supervisor)?);
        let chain = self.chain(&client, conversation)?;
        lock(&self.reserved).retain(|(id, _)| id != conversation);
        lock(&self.named).remove(conversation);
        if chain.is_empty() {
            return Ok(());
        }
        let answer = client.delete_conversation(conversation)?;
        {
            let mut known = lock(&self.known);
            for run in &chain {
                known.remove(&run.id);
            }
        }
        lock(&self.watches).retain(|_, watch| {
            if watch.conversation != conversation {
                return true;
            }
            for pump in &watch.pumps {
                pump.stopped.store(true, Ordering::Release);
            }
            false
        });
        deletion_complete(&answer)
    }

    /// Archive every settled run together; the gateway owns the final guard.
    pub fn archive(&self, supervisor: &Supervisor, conversation: &str) -> Result<(), Refused> {
        let client = Client::new(&Self::gateway(supervisor)?);
        let chain = self.chain(&client, conversation)?;
        if chain.is_empty() {
            return Err(refused("agent_conversation_unavailable"));
        }
        if chain
            .iter()
            .any(|run| !SETTLED.contains(&run.status.as_str()))
        {
            return Err(refused("agent_reply_in_progress"));
        }
        let answer = client.archive_conversation(conversation)?;
        if text(&answer, "run_id") != Some(conversation)
            || text(&answer, "status") != Some("archived")
        {
            return Err(refused("agent_gateway_unreadable"));
        }
        Ok(())
    }

    /// Read one fresh run listing, then fetch only changed runs, with bounded
    /// parallelism. Never hold the cache mutex while waiting on the gateway.
    fn read_history(
        &self,
        supervisor: &Supervisor,
        conversation: &str,
    ) -> Result<Vec<RunRead>, Refused> {
        let gateway = Self::gateway(supervisor)?;
        let client = Client::new(&gateway);
        let runs = self.chain(&client, conversation)?;
        let mut answers = {
            let mut cache = lock(&self.history_cache);
            if !cache
                .gateway
                .as_ref()
                .is_some_and(|held| held.same_instance(&gateway))
            {
                *cache = HistoryCache {
                    gateway: Some(gateway.clone()),
                    ..HistoryCache::default()
                };
            }
            runs.iter().map(|run| cache.get(run)).collect::<Vec<_>>()
        };
        let missing: Vec<usize> = answers
            .iter()
            .enumerate()
            .filter_map(|(index, answer)| answer.is_none().then_some(index))
            .collect();
        for batch in missing.chunks(HISTORY_READERS) {
            let fetched = thread::scope(|scope| {
                let jobs = batch
                    .iter()
                    .map(|&index| {
                        let run = &runs[index];
                        let client = &client;
                        (
                            index,
                            scope.spawn(move || -> Result<RunRead, Refused> {
                                Ok((
                                    run.id.clone(),
                                    client.run_status(&run.id)?,
                                    client.history(&run.id)?,
                                ))
                            }),
                        )
                    })
                    .collect::<Vec<_>>();
                jobs.into_iter()
                    .map(|(index, job)| {
                        job.join()
                            .map_err(|_| refused("agent_service_failed"))?
                            .map(|answer| (index, answer))
                    })
                    .collect::<Result<Vec<_>, Refused>>()
            })?;
            if !Self::gateway(supervisor)?.same_instance(&gateway) {
                return Err(refused("agent_service_not_ready"));
            }
            let mut cache = lock(&self.history_cache);
            for (index, answer) in fetched {
                if cache
                    .gateway
                    .as_ref()
                    .is_some_and(|held| held.same_instance(&gateway))
                {
                    cache.insert(&runs[index], &answer.1, &answer.2);
                }
                answers[index] = Some(answer);
            }
        }
        if !Self::gateway(supervisor)?.same_instance(&gateway) {
            return Err(refused("agent_service_not_ready"));
        }
        answers
            .into_iter()
            .map(|answer| answer.ok_or_else(|| refused("agent_gateway_unreadable")))
            .collect()
    }

    pub fn history(&self, supervisor: &Supervisor, conversation: &str) -> Result<Value, Refused> {
        answer(&history_records(
            &self.read_history(supervisor, conversation)?,
        ))
    }

    /// History and pending questions share the same reads of the newest run.
    pub fn snapshot(&self, supervisor: &Supervisor, conversation: &str) -> Result<Value, Refused> {
        let runs = self.read_history(supervisor, conversation)?;
        let pending = runs
            .last()
            .filter(|(_, status, _)| {
                !text(status, "status").is_some_and(|status| SETTLED.contains(&status))
            })
            .map(|(id, status, history)| pending_of(id, status, history))
            .unwrap_or_default();
        answer(&Snapshot {
            history: history_records(&runs),
            pending,
        })
    }

    /// One page of the documents stored for one conversation: its own
    /// storage, which only its messages name.
    pub fn documents(
        &self,
        supervisor: &Supervisor,
        query: &DocumentsQuery,
    ) -> Result<Value, Refused> {
        let (after, q) = admit_documents(query)?;
        let gateway = Self::gateway(supervisor)?;
        let page =
            Client::new(&gateway).attachments(&query.conversation_id, after, q, DOCUMENT_PAGE)?;
        documents_page(&page)
    }

    pub fn remove_documents(
        &self,
        supervisor: &Supervisor,
        conversation: &str,
        name: Option<&str>,
    ) -> Result<(), Refused> {
        admit_document_removal(conversation, name)?;
        let gateway = Self::gateway(supervisor)?;
        Client::new(&gateway).remove_attachments(conversation, name)
    }

    /// Starts the conversation's next run with the person's message. A
    /// conversation whose last run is live takes no message: nothing is
    /// queued behind it.
    pub fn send(
        &self,
        supervisor: &Supervisor,
        request: &SendRequest,
        admitted_gateway: &Gateway,
    ) -> Result<Value, Refused> {
        admit_send(request)?;
        let gateway = Self::gateway(supervisor)?;
        if !gateway.same_instance(admitted_gateway) {
            return Err(refused("agent_service_not_ready"));
        }
        let client = Client::new(&gateway);
        let chain = self.chain(&client, &request.conversation_id)?;
        let settled = |run: &Run| -> Result<(), Refused> {
            let status = client.run_status(&run.id)?;
            let current = text(&status, "status").unwrap_or(&run.status);
            if SETTLED.contains(&current) {
                Ok(())
            } else {
                Err(refused("agent_reply_in_progress"))
            }
        };
        let mut carry_source = None;
        let (run_id, continues) = match chain.last() {
            None => {
                if request.acknowledge_selection_change {
                    return Err(refused("agent_invalid_request"));
                }
                if let Some(source) = &request.carries_from {
                    let last = match self.chain(&client, source) {
                        Ok(source_chain) => source_chain.into_iter().next_back(),
                        Err(error) if error.code == "agent_conversation_unknown" => None,
                        Err(error) => return Err(error),
                    }
                    .ok_or_else(|| refused("agent_gateway_carry_source_not_found"))?;
                    settled(&last)?;
                    carry_source = Some(last.id);
                }
                (request.conversation_id.clone(), None)
            }
            Some(last) => {
                if request.carries_from.is_some() {
                    return Err(refused("agent_invalid_request"));
                }
                settled(last)?;
                (mint_run_id()?, Some(last.id.clone()))
            }
        };
        if !Self::gateway(supervisor)?.same_instance(admitted_gateway) {
            return Err(refused("agent_service_not_ready"));
        }
        let named = lock(&self.named).get(&request.conversation_id).cloned();
        let started = client.start_run(&start_body(
            &run_id,
            request,
            &gateway.workspace_root,
            continues.as_deref(),
            named.as_deref(),
            carry_source.as_deref(),
        ))?;
        if text(&started, "run_id") != Some(run_id.as_str()) {
            return Err(refused("agent_gateway_unreadable"));
        }
        lock(&self.known).insert(run_id.clone(), continues);
        lock(&self.reserved).retain(|(id, _)| *id != request.conversation_id);
        lock(&self.named).remove(&request.conversation_id);
        // Every watch of the conversation follows the new reply.
        let mut watches = lock(&self.watches);
        for watch in watches
            .values_mut()
            .filter(|watch| watch.conversation == request.conversation_id)
        {
            watch
                .pumps
                .push(pump_run(&gateway, &run_id, watch.channel.clone()));
        }
        Ok(send_answer(&run_id, &started))
    }

    pub fn pending(&self, supervisor: &Supervisor, conversation: &str) -> Result<Value, Refused> {
        let client = Client::new(&Self::gateway(supervisor)?);
        let Some(last) = self
            .chain(&client, conversation)?
            .into_iter()
            .last()
            .filter(Run::live)
        else {
            return answer(&Pending::default());
        };
        answer(&pending_of(
            &last.id,
            &client.run_status(&last.id)?,
            &client.history(&last.id)?,
        ))
    }

    pub fn cancel(&self, supervisor: &Supervisor, reply: &str) -> Result<(), Refused> {
        let gateway = Self::gateway(supervisor)?;
        self.known(reply)?;
        Client::new(&gateway).cancel(reply).map(|_| ())
    }

    fn resolved(&self, reply: &str, request: &str) {
        for watch in lock(&self.watches).values() {
            for pump in watch.pumps.iter().filter(|pump| pump.run == reply) {
                let event = lock(&pump.mapping).resolve(request);
                if let Some(event) = event {
                    let _ = watch.channel.send(event);
                }
            }
        }
    }

    pub fn answer(
        &self,
        supervisor: &Supervisor,
        target: &RequestRef,
        answer: &Answer,
    ) -> Result<Value, Refused> {
        let gateway = Self::gateway(supervisor)?;
        self.known(&target.reply_id)?;
        if !gateway::request_id(&target.request_id) {
            return Err(refused("agent_invalid_request"));
        }
        let body = clarification_body(answer)?;
        let reply =
            Client::new(&gateway).clarification(&target.reply_id, &target.request_id, &body)?;
        let reply = clarification_reply(reply, target)?;
        self.resolved(&target.reply_id, &target.request_id);
        Ok(reply)
    }

    pub fn decide(
        &self,
        supervisor: &Supervisor,
        target: &RequestRef,
        option: &str,
    ) -> Result<(), Refused> {
        let gateway = Self::gateway(supervisor)?;
        self.known(&target.reply_id)?;
        if target.request_id.is_empty()
            || target.request_id.len() > 256
            || option.is_empty()
            || option.len() > 64
        {
            return Err(refused("agent_invalid_request"));
        }
        Client::new(&gateway).permission(&target.reply_id, &target.request_id, option)?;
        self.resolved(&target.reply_id, &target.request_id);
        Ok(())
    }

    /// Watches the conversation on `channel`: its live run now, and every
    /// run a later send starts.
    pub fn observe(
        &self,
        supervisor: &Supervisor,
        conversation: &str,
        channel: Channel<StreamEvent>,
    ) -> Result<u32, Refused> {
        let gateway = Self::gateway(supervisor)?;
        let chain = self.chain(&Client::new(&gateway), conversation)?;
        let id = channel.id();
        let pumps = chain
            .last()
            .filter(|run| run.live())
            .map(|run| pump_run(&gateway, &run.id, channel.clone()))
            .into_iter()
            .collect();
        lock(&self.watches).insert(
            id,
            Watch {
                conversation: conversation.to_owned(),
                channel,
                pumps,
            },
        );
        Ok(id)
    }

    /// Ends the watch `subscription`, never a newer one.
    pub fn unobserve(&self, subscription: u32) {
        if let Some(watch) = lock(&self.watches).remove(&subscription) {
            for pump in watch.pumps {
                pump.stopped.store(true, Ordering::Release);
            }
        }
    }

    /// Ends every watch, as the service stops or the window closes.
    pub fn close(&self) {
        *lock(&self.history_cache) = HistoryCache::default();
        for (_, watch) in lock(&self.watches).drain() {
            for pump in watch.pumps {
                pump.stopped.store(true, Ordering::Release);
            }
        }
    }
}

/// Streams one run onto `channel` from a thread of its own.
fn pump_run(gateway: &Gateway, run: &str, channel: Channel<StreamEvent>) -> Pump {
    let mapping = Arc::new(Mutex::new(Mapping::new(run)));
    let stopped = Arc::new(AtomicBool::new(false));
    let client = Client::new(gateway);
    let (thread_run, thread_mapping, thread_stopped) =
        (run.to_owned(), mapping.clone(), stopped.clone());
    thread::spawn(move || {
        pump(
            &client,
            &thread_run,
            &thread_mapping,
            &channel,
            &thread_stopped,
        );
    });
    Pump {
        run: run.to_owned(),
        mapping,
        stopped,
    }
}

/// Reads one run's stream onto `channel` until it settles, is lost, or the
/// watch ends. A broken connection is reopened after the last numbered frame.
fn pump(
    client: &Client,
    run: &str,
    mapping: &Mutex<Mapping>,
    channel: &Channel<StreamEvent>,
    stopped: &AtomicBool,
) {
    let mut attempts = 0;
    while !stopped.load(Ordering::Acquire) && !lock(mapping).ended() {
        let cursor = lock(mapping).resume_cursor();
        let Ok(mut body) = client.stream(run, cursor.as_deref()) else {
            attempts += 1;
            if attempts > RECONNECTS {
                break;
            }
            thread::sleep(Duration::from_millis(500));
            continue;
        };
        let mut decoder = sse::Decoder::default();
        let mut buffer = vec![0u8; 16 * 1024];
        loop {
            if stopped.load(Ordering::Acquire) {
                return;
            }
            let count = match body.read(&mut buffer) {
                Ok(0) | Err(_) => break,
                Ok(count) => count,
            };
            let Ok(events) = decoder.feed(&buffer[..count]) else {
                emit(channel, lock(mapping).interrupted());
                return;
            };
            let mut resume = false;
            for event in events {
                if resume {
                    break;
                }
                let steps = lock(mapping).frame(&event.data);
                for step in steps {
                    match step {
                        Step::Emit(event) => {
                            let _ = channel.send(*event);
                        }
                        Step::ReadQuestionnaire(request) => {
                            let event = client
                                .run_status(run)
                                .ok()
                                .and_then(|status| lock(mapping).questionnaire(&request, &status));
                            if let Some(event) = event {
                                let _ = channel.send(event);
                            }
                        }
                        Step::Settle(end) => {
                            let status = client.run_status(run).ok();
                            let _ = channel.send(lock(mapping).settled(end, status.as_ref()));
                        }
                        Step::End => return,
                        Step::Resume => resume = true,
                    }
                }
            }
            if resume {
                break;
            }
            attempts = 0;
        }
        attempts += 1;
        if attempts > RECONNECTS {
            break;
        }
    }
    if !stopped.load(Ordering::Acquire) {
        emit(channel, lock(mapping).interrupted());
    }
}

fn emit(channel: &Channel<StreamEvent>, steps: Vec<Step>) {
    for step in steps {
        if let Step::Emit(event) = step {
            let _ = channel.send(*event);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn send(value: Value) -> SendRequest {
        serde_json::from_value(value).unwrap()
    }

    fn request() -> Value {
        json!({
            "conversation_id": "r00ff",
            "text": "\n  ¿Cuánto IVA declaré?\nen 2025",
            "selection": {"provider": "claude", "transport": "api", "model": "m1", "effort": "high"}
        })
    }

    #[test]
    fn a_deletion_is_done_only_once_every_run_is_gone() {
        assert!(deletion_complete(&json!({"complete": true, "runs_removed": 2})).is_ok());
        let partial = deletion_complete(&json!({"complete": false, "runs_remaining": 1}));
        assert_eq!(
            partial.unwrap_err().code,
            "agent_conversation_delete_incomplete"
        );
        for answer in [json!({}), json!({"complete": "yes"}), Value::Null] {
            assert_eq!(
                deletion_complete(&answer).unwrap_err().code,
                "agent_gateway_unreadable"
            );
        }
    }

    #[test]
    fn a_send_is_checked_before_anything_reaches_the_gateway() {
        assert!(admit_send(&send(request())).is_ok());
        let mut transport = request();
        transport["selection"]["transport"] = json!("web");
        assert_eq!(
            admit_send(&send(transport)).unwrap_err().code,
            "agent_invalid_request"
        );
        // Native controls and documents are no part of a send.
        for (key, value) in [
            (
                "controls",
                json!([{"control_id": "tier", "option_id": "fast"}]),
            ),
            ("entry_id", json!("e1")),
        ] {
            let mut extra = request();
            extra["selection"][key] = value;
            assert!(
                serde_json::from_value::<SendRequest>(extra).is_err(),
                "{key}"
            );
        }
        let mut documents = request();
        documents["document_ids"] = json!(["d1"]);
        assert!(serde_json::from_value::<SendRequest>(documents).is_err());
        for (field, value) in [
            ("text", json!("   ")),
            ("text", json!("x".repeat(MESSAGE_LIMIT + 1))),
            ("conversation_id", json!("../x")),
        ] {
            let mut bad = request();
            bad[field] = value;
            assert_eq!(
                admit_send(&send(bad)).unwrap_err().code,
                "agent_invalid_request"
            );
        }
        let mut effort = request();
        effort["selection"]["effort"] = json!("extreme");
        assert_eq!(
            admit_send(&send(effort)).unwrap_err().code,
            "agent_invalid_request"
        );
    }

    #[test]
    fn a_send_starts_its_run_as_the_gateway_takes_one() {
        let first = start_body(
            "r00ff",
            &send(request()),
            r"C:\agent\ws\main",
            None,
            None,
            None,
        );
        assert_eq!(
            first,
            json!({
                "run_id": "r00ff",
                "message": "\n  ¿Cuánto IVA declaré?\nen 2025",
                "agent": {"provider": "claude", "transport": "api", "model": "m1", "effort": "high",
                          "workspace_root": r"C:\agent\ws\main"},
                "title": "¿Cuánto IVA declaré?"
            })
        );
        let mut plain = request();
        plain["selection"].as_object_mut().unwrap().remove("effort");
        let next = start_body(
            "r0100",
            &send(plain),
            r"C:\ws",
            Some("r00ff"),
            Some("Renta"),
            None,
        );
        assert_eq!(next["continues_run_id"], "r00ff");
        assert!(next.get("title").is_none());
        assert!(next["agent"].get("effort").is_none());
    }

    #[test]
    fn a_paused_run_is_settled_so_the_next_message_continues_it() {
        let listed = |status: &str| Run {
            id: "r00ff".into(),
            status: status.into(),
            title: None,
            created_at: String::new(),
            updated_at: String::new(),
            predecessor: None,
        };
        assert!(!listed("paused").live());
        for unsettled in ["submitted", "running", "input_required", "cancelling"] {
            assert!(listed(unsettled).live(), "{unsettled}");
        }
    }

    #[test]
    fn a_title_given_before_the_first_send_names_the_first_run() {
        let first = start_body(
            "r00ff",
            &send(request()),
            r"C:\ws",
            None,
            Some("Renta 2025"),
            None,
        );
        assert_eq!(first["title"], "Renta 2025");
    }

    #[test]
    fn an_acknowledgement_rides_only_a_continued_run_and_a_carry_only_a_first_one() {
        let mut acknowledged = request();
        acknowledged["acknowledge_selection_change"] = json!(true);
        assert!(admit_send(&send(acknowledged.clone())).is_ok());
        let continued = start_body(
            "r0100",
            &send(acknowledged.clone()),
            r"C:\ws",
            Some("r00ff"),
            None,
            None,
        );
        assert_eq!(continued["acknowledge_selection_change"], true);
        assert!(continued.get("carries_from_run_id").is_none());
        // Never sent unasked, and never on a first run.
        let unasked = start_body(
            "r0100",
            &send(request()),
            r"C:\ws",
            Some("r00ff"),
            None,
            None,
        );
        assert!(unasked.get("acknowledge_selection_change").is_none());
        let first = start_body("r00ff", &send(acknowledged), r"C:\ws", None, None, None);
        assert!(first.get("acknowledge_selection_change").is_none());

        let mut carrying = request();
        carrying["carries_from"] = json!("r0abc");
        assert!(admit_send(&send(carrying.clone())).is_ok());
        let carried = start_body(
            "r00ff",
            &send(carrying.clone()),
            r"C:\ws",
            None,
            None,
            Some("r0abd"),
        );
        assert_eq!(carried["carries_from_run_id"], "r0abd");
        assert_eq!(carried["title"], "¿Cuánto IVA declaré?");
        assert!(carried.get("continues_run_id").is_none());
        let continuing = start_body(
            "r0100",
            &send(carrying),
            r"C:\ws",
            Some("r00ff"),
            None,
            Some("r0abd"),
        );
        assert!(continuing.get("carries_from_run_id").is_none());
        assert!(
            start_body("r00ff", &send(request()), r"C:\ws", None, None, None)
                .get("carries_from_run_id")
                .is_none()
        );
    }

    #[test]
    fn a_carry_source_must_be_another_conversation_and_exclude_an_acknowledgement() {
        for source in [json!("../x"), json!(""), json!("r00ff"), json!("a b")] {
            let mut bad = request();
            bad["carries_from"] = source.clone();
            assert_eq!(
                admit_send(&send(bad)).unwrap_err().code,
                "agent_invalid_request",
                "{source}"
            );
        }
        let mut both = request();
        both["carries_from"] = json!("r0abc");
        both["acknowledge_selection_change"] = json!(true);
        assert_eq!(
            admit_send(&send(both)).unwrap_err().code,
            "agent_invalid_request"
        );
    }

    #[test]
    fn a_send_answer_carries_the_agents_carry_only_when_well_typed() {
        let carry = json!({
            "source_run_id": "r0abc", "source_lane": "claude", "carried_turns": 4,
            "omitted_turns": 1, "carried_tokens": 9000, "omitted_tokens": 1200, "limit": "cut"
        });
        let started = json!({"run_id": "r00ff", "carry": carry});
        assert_eq!(
            send_answer("r00ff", &started),
            json!({"reply_id": "r00ff", "carry": carry})
        );
        let mut open = carry.clone();
        open["source_lane"] = Value::Null;
        open["limit"] = Value::Null;
        assert_eq!(send_answer("r00ff", &json!({"carry": open}))["carry"], open);
        // Facts the agent did not state are not made up from its extra fields.
        let mut extra = carry.clone();
        extra["prose"] = json!("private words");
        assert_eq!(
            send_answer("r00ff", &json!({"carry": extra}))["carry"],
            carry
        );
        let mut malformed = vec![json!(null), json!("carry"), json!({})];
        for (field, value) in [
            ("source_run_id", json!("../x")),
            ("source_run_id", json!(7)),
            ("source_lane", json!("")),
            ("source_lane", json!("x".repeat(65))),
            ("source_lane", json!(3)),
            ("carried_turns", json!(-1)),
            ("omitted_turns", json!(1.5)),
            ("carried_tokens", json!("9000")),
            ("omitted_tokens", Value::Null),
            ("limit", json!("everything")),
        ] {
            let mut bad = carry.clone();
            bad[field] = value;
            malformed.push(bad);
        }
        let mut missing = carry.clone();
        missing.as_object_mut().unwrap().remove("limit");
        malformed.push(missing);
        for bad in malformed {
            assert_eq!(
                send_answer("r00ff", &json!({"carry": bad})),
                json!({"reply_id": "r00ff"}),
                "{bad}"
            );
        }
        assert_eq!(
            send_answer("r00ff", &json!({"run_id": "r00ff"})),
            json!({"reply_id": "r00ff"})
        );
    }

    const SHA: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    #[test]
    fn a_send_names_stored_documents_by_name_and_digest_only() {
        let mut named = request();
        named["attachments"] = json!([{"name": "factura.pdf", "sha256": SHA}]);
        assert!(admit_send(&send(named.clone())).is_ok());
        let body = start_body("r00ff", &send(named), r"C:\ws", None, None, None);
        assert_eq!(
            body["attachments"],
            json!([{"name": "factura.pdf", "sha256": SHA}])
        );
        // A message naming none sends no field at all.
        assert!(
            start_body("r00ff", &send(request()), r"C:\ws", None, None, None)
                .get("attachments")
                .is_none()
        );
        let mut extra = request();
        extra["attachments"] = json!([{"name": "a", "sha256": SHA, "path": "C:\\a"}]);
        assert!(serde_json::from_value::<SendRequest>(extra).is_err());
        let many: Vec<Value> = (0..=REFERENCE_LIMIT)
            .map(|i| json!({"name": format!("d{i}"), "sha256": SHA}))
            .collect();
        for refs in [
            json!([{"name": "../x", "sha256": SHA}]),
            json!([{"name": "a\\b", "sha256": SHA}]),
            json!([{"name": "..", "sha256": SHA}]),
            json!([{"name": "", "sha256": SHA}]),
            json!([{"name": "a", "sha256": SHA.to_uppercase()}]),
            json!([{"name": "a", "sha256": "abc"}]),
            json!([{"name": "a", "sha256": SHA}, {"name": "a", "sha256": SHA}]),
            Value::Array(many),
        ] {
            let mut bad = request();
            bad["attachments"] = refs.clone();
            assert_eq!(
                admit_send(&send(bad)).unwrap_err().code,
                "agent_invalid_request",
                "{refs}"
            );
        }
    }

    #[test]
    fn a_send_names_skills_by_their_grammar_once_each() {
        let mut named = request();
        named["skills"] = json!(["cadrumo-iva-303", "cadrumo-0"]);
        assert!(admit_send(&send(named.clone())).is_ok());
        let body = start_body("r00ff", &send(named), r"C:\ws", Some("r0"), None, None);
        assert_eq!(body["skills"], json!(["cadrumo-iva-303", "cadrumo-0"]));
        assert!(
            start_body("r00ff", &send(request()), r"C:\ws", None, None, None)
                .get("skills")
                .is_none()
        );
        let longest = format!("cadrumo-{}", "a".repeat(119));
        assert!(skill_name(&longest));
        let many: Vec<Value> = (0..=SKILL_LIMIT)
            .map(|i| json!(format!("cadrumo-s{i}")))
            .collect();
        for skills in [
            json!(["iva"]),
            json!(["cadrumo-"]),
            json!(["cadrumo--x"]),
            json!(["cadrumo-IVA"]),
            json!(["cadrumo-a/b"]),
            json!(["/cadrumo-a"]),
            json!([format!("{longest}a")]),
            json!(["cadrumo-a", "cadrumo-a"]),
            Value::Array(many),
        ] {
            let mut bad = request();
            bad["skills"] = skills.clone();
            assert_eq!(
                admit_send(&send(bad)).unwrap_err().code,
                "agent_invalid_request",
                "{skills}"
            );
        }
    }

    #[test]
    fn a_clarification_answer_is_the_agents_own_reply_for_that_request() {
        let target = RequestRef {
            reply_id: "run-1".into(),
            request_id: "q1".into(),
        };
        let reply = json!({"api_version": "v1", "run_id": "run-1", "request_id": "q1",
            "accepted": false, "applied": false, "action_status": "superseded",
            "idempotency_key": null});
        assert_eq!(clarification_reply(reply.clone(), &target).unwrap(), reply);
        for bad in [
            json!({}),
            json!({"run_id": "run-2", "request_id": "q1", "accepted": true, "action_status": "applied"}),
            json!({"run_id": "run-1", "request_id": "q2", "accepted": true, "action_status": "applied"}),
            json!({"run_id": "run-1", "request_id": "q1", "accepted": "yes", "action_status": "applied"}),
            json!({"run_id": "run-1", "request_id": "q1", "accepted": true}),
        ] {
            assert_eq!(
                clarification_reply(bad.clone(), &target).unwrap_err().code,
                "agent_gateway_unreadable",
                "{bad}"
            );
        }
    }

    #[test]
    fn a_document_page_reads_only_whole_documents() {
        let page = json!({"workspace_root": "C:\\private\\ws", "attachments": [
            {"name": "a.pdf", "size_bytes": 10, "modified_at": "2026-10-18T10:00:00Z",
             "sha256": SHA, "media_type": "application/pdf"},
            {"name": "b", "size_bytes": 0, "modified_at": "2026-10-18T10:00:00Z", "sha256": SHA,
             "media_type": "application/octet-stream"}],
            "skipped": [{"name": "link", "reason": "link"}], "truncated": true, "next_after": "b"});
        // The workspace's path and what was skipped never reach the column.
        assert_eq!(
            documents_page(&page).unwrap(),
            json!({"documents": [
                {"name": "a.pdf", "size_bytes": 10, "modified_at": "2026-10-18T10:00:00Z",
                 "sha256": SHA, "media_type": "application/pdf"},
                {"name": "b", "size_bytes": 0, "modified_at": "2026-10-18T10:00:00Z",
                 "sha256": SHA, "media_type": "application/octet-stream"}],
                "next_after": "b"})
        );
        assert_eq!(
            documents_page(&json!({"attachments": []})).unwrap()["next_after"],
            Value::Null
        );
        for bad in [
            json!({}),
            json!({"attachments": [{"name": "a", "size_bytes": 1, "modified_at": "t"}]}),
            json!({"attachments": [{"name": "a", "size_bytes": 1, "modified_at": "t", "sha256": SHA}]}),
            json!({"attachments": [{"name": "a", "size_bytes": 1, "modified_at": "t", "sha256": SHA,
                                    "media_type": ""}]}),
            json!({"attachments": [{"name": "a", "size_bytes": 1, "modified_at": "t", "sha256": SHA,
                                    "media_type": null}]}),
            json!({"attachments": [{"name": "a/b", "size_bytes": 1, "modified_at": "t", "sha256": SHA}]}),
            json!({"attachments": [{"name": "a", "size_bytes": -1, "modified_at": "t", "sha256": SHA}]}),
            json!({"attachments": [], "next_after": "../x"}),
            json!({"attachments": [], "next_after": 3}),
        ] {
            assert_eq!(
                documents_page(&bad).unwrap_err().code,
                "agent_gateway_unreadable",
                "{bad}"
            );
        }
    }

    #[test]
    fn a_document_listing_is_checked_before_it_is_asked() {
        let query = |after: Option<&str>, q: Option<&str>| DocumentsQuery {
            conversation_id: "r00ff".to_owned(),
            after: after.map(str::to_owned),
            q: q.map(str::to_owned),
        };
        let mut foreign = query(None, None);
        foreign.conversation_id = "../r00ff".to_owned();
        assert!(admit_documents(&foreign).is_err());
        assert_eq!(
            admit_documents(&query(None, Some(""))).unwrap(),
            (None, None)
        );
        assert_eq!(
            admit_documents(&query(Some("b.pdf"), Some("fact"))).unwrap(),
            (Some("b.pdf"), Some("fact"))
        );
        for bad in [
            query(Some("../b"), None),
            query(None, Some("a\nb")),
            query(None, Some(&"x".repeat(NAME_LIMIT + 1))),
        ] {
            assert!(admit_documents(&bad).is_err());
        }
    }

    #[test]
    fn document_removal_refuses_paths_and_unadmitted_conversation_ids() {
        assert!(admit_document_removal("run-1", None).is_ok());
        assert!(admit_document_removal("run-1", Some("factura ñ.pdf")).is_ok());
        for name in [
            "",
            ".hidden",
            "../a.pdf",
            "C:\\a.pdf",
            "a/b.pdf",
            "a\nb.pdf",
        ] {
            assert_eq!(
                admit_document_removal("run-1", Some(name))
                    .unwrap_err()
                    .code,
                "agent_invalid_request"
            );
        }
        for conversation in ["", "../run", "a/b"] {
            assert!(admit_document_removal(conversation, None).is_err());
        }
    }

    #[test]
    fn a_title_is_one_trimmed_line_of_at_most_the_gateway_limit() {
        assert_eq!(
            admit_title("  IVA del trimestre ").unwrap(),
            "IVA del trimestre"
        );
        assert_eq!(
            admit_title(&"ñ".repeat(TITLE_LIMIT))
                .unwrap()
                .chars()
                .count(),
            TITLE_LIMIT
        );
        for refused_title in ["", "   ", "dos\nlíneas", "tab\there"] {
            assert_eq!(
                admit_title(refused_title).unwrap_err().code,
                "agent_invalid_request"
            );
        }
        assert!(admit_title(&"a".repeat(TITLE_LIMIT + 1)).is_err());
    }

    #[test]
    fn questionnaire_answers_map_onto_the_respond_body() {
        let answers: Answer =
            serde_json::from_value(json!({"kind": "answers", "answers": {"year": "2025"}}))
                .unwrap();
        assert_eq!(
            clarification_body(&answers).unwrap(),
            json!({"answers": {"year": "2025"}})
        );
        let decline: Answer = serde_json::from_value(json!({"kind": "decline"})).unwrap();
        assert_eq!(
            clarification_body(&decline).unwrap(),
            json!({"decline": true})
        );
        let message: Answer =
            serde_json::from_value(json!({"kind": "message", "text": "otra cosa"})).unwrap();
        assert_eq!(
            clarification_body(&message).unwrap(),
            json!({"prompt": "otra cosa"})
        );
        for text in [json!("  \n "), json!("x".repeat(MESSAGE_LIMIT + 1))] {
            let message: Answer =
                serde_json::from_value(json!({"kind": "message", "text": text})).unwrap();
            assert_eq!(
                clarification_body(&message).unwrap_err().code,
                "agent_invalid_request"
            );
        }
    }

    fn run(id: &str, predecessor: Option<&str>, created: &str, status: &str) -> Run {
        Run {
            id: id.into(),
            status: status.into(),
            title: (predecessor.is_none()).then(|| format!("title {id}")),
            created_at: created.into(),
            updated_at: created.into(),
            predecessor: predecessor.map(str::to_owned),
        }
    }

    #[test]
    fn runs_chain_into_conversations_named_by_their_first_run() {
        // Newest created first, as the listing serves them.
        let runs = [
            run("c3", Some("c2"), "2026-10-13T12:03:00Z", "running"),
            run("x1", None, "2026-10-13T12:02:30Z", "archived"),
            run("c2", Some("c1"), "2026-10-13T12:02:00Z", "completed"),
            run("c1", None, "2026-10-13T12:01:00Z", "completed"),
        ];
        let chains = chains(&runs);
        let ids: Vec<Vec<&str>> = chains
            .iter()
            .map(|chain| chain.iter().map(|run| run.id.as_str()).collect())
            .collect();
        assert_eq!(ids, [vec!["c1", "c2", "c3"], vec!["x1"]]);
        assert_eq!(
            conversation_record(&chains[0]),
            json!({"id": "c1", "title": "title c1", "last_active_at": "2026-10-13T12:03:00Z", "archived": false})
        );
        assert_eq!(conversation_record(&chains[1])["archived"], true);
        assert!(chains[0][2].live() && !chains[0][1].live());
    }

    #[test]
    fn long_chains_branches_missing_parents_and_cycles_are_bounded() {
        let runs: Vec<Run> = (0..2_000)
            .rev()
            .map(|i| {
                run(
                    &format!("r{i:04}"),
                    (i > 0).then(|| format!("r{:04}", i - 1)).as_deref(),
                    &format!("{i:04}"),
                    "completed",
                )
            })
            .collect();
        let grouped = chains(&runs);
        assert_eq!(grouped.len(), 1);
        assert_eq!(grouped[0].len(), 2_000);
        assert_eq!(grouped[0][0].id, "r0000");
        assert_eq!(grouped[0][1_999].id, "r1999");
        let malformed = [
            run("b", Some("a"), "2", "completed"),
            run("a", Some("b"), "1", "completed"),
            run("branch", Some("b"), "3", "completed"),
            run("orphan", Some("missing"), "4", "completed"),
            run("self", Some("self"), "5", "completed"),
        ];
        let groups = chains(&malformed);
        let ids: Vec<Vec<&str>> = groups
            .iter()
            .map(|group| group.iter().map(|run| run.id.as_str()).collect())
            .collect();
        assert_eq!(
            ids,
            [vec!["a", "b", "branch"], vec!["orphan"], vec!["self"]]
        );
    }

    #[test]
    fn history_cache_reuses_only_unchanged_settled_runs() {
        let mut cache = HistoryCache::default();
        let completed = run("r1", None, "revision-1", "completed");
        let status = json!({"status": "completed"});
        let history = json!({"state": {"messages": [{"content": "answer"}]}});
        cache.insert(&completed, &status, &history);
        assert_eq!(
            cache.get(&completed),
            Some(("r1".into(), status.clone(), history.clone()))
        );
        let mut changed = completed.clone();
        changed.updated_at = "revision-2".into();
        assert!(cache.get(&changed).is_none());
        changed = completed.clone();
        changed.status = "repair_needed".into();
        assert!(cache.get(&changed).is_none());
        let running = run("r2", None, "revision-1", "running");
        cache.insert(&running, &json!({"status": "running"}), &history);
        assert!(cache.get(&running).is_none());
        let unknown_revision = run("r3", None, "", "completed");
        cache.insert(&unknown_revision, &status, &history);
        assert!(cache.get(&unknown_revision).is_none());
        cache.insert(&completed, &json!({"status": "running"}), &history);
        assert_eq!(cache.entries.len(), 1);
    }

    #[test]
    fn history_cache_evicts_old_reads_and_bounds_retained_bytes() {
        let mut cache = HistoryCache::default();
        let status = json!({"status": "completed"});
        for i in 0..HISTORY_CACHE_RUNS + 1 {
            cache.insert(
                &run(&format!("r{i}"), None, "1", "completed"),
                &status,
                &json!({}),
            );
        }
        assert_eq!(cache.entries.len(), HISTORY_CACHE_RUNS);
        assert!(cache.get(&run("r0", None, "1", "completed")).is_none());
        let huge = json!({"text": "x".repeat(HISTORY_CACHE_BYTES)});
        cache.insert(&run("huge", None, "1", "completed"), &status, &huge);
        assert!(cache.get(&run("huge", None, "1", "completed")).is_none());
        let large = json!({"text": "x".repeat(HISTORY_CACHE_BYTES / 2)});
        cache.insert(&run("large1", None, "1", "completed"), &status, &large);
        cache.insert(&run("large2", None, "1", "completed"), &status, &large);
        assert!(cache.bytes <= HISTORY_CACHE_BYTES);
        assert!(cache.get(&run("large1", None, "1", "completed")).is_none());
        assert!(cache.get(&run("large2", None, "1", "completed")).is_some());
    }

    #[test]
    fn history_lists_each_message_once_in_reply_order() {
        let message = |id: &str, role: &str, content: &str| {
            json!({"message_id": id, "role": role, "content": content, "agent_id": null,
                   "timestamp": if role == "user" { json!("2026-10-13T12:00:00Z") } else { Value::Null }})
        };
        let first = json!({"state": {"status": "completed",
            "messages": [message("u1", "user", "Hola"), message("a1", "assistant", "¿Qué tal?")],
            "tool_calls": [{"tool_call_id": "t1", "title": "ledger_list", "kind": "read", "status": "completed",
                            "locations": [{"path": "libro.csv", "line": 3}, {"path": ""}],
                            "content": [{"content_type": "text", "text": "{\"year\":2026}"},
                                        {"content_type": "text", "text": "  "},
                                        {"content_type": "terminal", "terminal_id": "term-1"},
                                        {"content_type": "diff", "path": "notas.md", "new_text": "x"},
                                        {"content_type": "text", "text": "r".repeat(DETAIL_LIMIT + 1)}]}]},
            "usage": {"total": {"input_tokens": 10, "output_tokens": 4}}});
        // The successor is seeded with the predecessor's messages under new ids.
        let second = json!({"state": {"status": "failed",
            "messages": [message("s1", "user", "Hola"), message("s2", "assistant", "¿Qué tal?"),
                         message("tool", "tool", "private result"),
                         {"message_id": "u2", "role": "user", "content": "Otra",
                          "timestamp": "2026-10-13T12:00:00Z",
                          "attachments": [{"name": "factura.pdf", "sha256": SHA, "media_type": "application/pdf"},
                                          {"name": "notas.txt"}, {"name": "../escape"}, "x"],
                          "skills": ["cadrumo-facturas", "../escape", 7, "cadrumo-IVA"]}],
            "tool_calls": []},
            "usage": null});
        let status = json!({"status": "completed", "queued_messages": 0,
            "agent": {"provider": "claude", "model": "m1", "effort": null, "transport": "api"},
            "selection": {"provider_display_name": "Claude", "model_display_name": "Model One"}});
        let failed = json!({"status": "failed", "provider_condition": "throttled",
            "failure_reason": "rate limited", "agent": null});
        let records =
            history_records(&[("c1".into(), status, first), ("c2".into(), failed, second)]);
        assert_eq!(
            serde_json::to_value(records).unwrap(),
            json!([
                {"kind": "person", "id": "u1", "reply_id": "c1", "text": "Hola", "sent_at": "2026-10-13T12:00:00Z",
                 "attachments": [], "skills": []},
                {"kind": "tool", "reply_id": "c1", "id": "t1", "title": "ledger_list", "tool_kind": "read", "status": "completed",
                 "details": ["{\"year\":2026}", "notas.md", format!("{}…", "r".repeat(DETAIL_LIMIT)), "libro.csv:3"]},
                {"kind": "agent", "id": "a1", "reply_id": "c1", "text": "¿Qué tal?"},
                {"kind": "reply", "id": "c1", "status": "completed", "provider_condition": null,
                 "failure_reason": null, "queued_messages": 0,
                 "selection": {"provider": "claude", "transport": "api", "provider_display_name": "Claude",
                               "model": "m1", "model_display_name": "Model One", "effort": null},
                 "usage": {"input_tokens": 10, "output_tokens": 4}},
                {"kind": "person", "id": "u2", "reply_id": "c2", "text": "Otra", "sent_at": "2026-10-13T12:00:00Z",
                 "attachments": [{"name": "factura.pdf", "sha256": SHA, "media_type": "application/pdf"},
                                 {"name": "notas.txt", "sha256": null, "media_type": null}],
                 "skills": ["cadrumo-facturas"]},
                {"kind": "reply", "id": "c2", "status": "failed", "provider_condition": "throttled",
                 "failure_reason": "rate limited", "queued_messages": 0, "selection": null, "usage": null},
            ])
        );
    }

    #[test]
    fn a_seed_is_the_longest_repeat_of_the_previous_end() {
        let pair = |role: &str, content: &str| (role.to_owned(), content.to_owned());
        let previous = [pair("user", "a"), pair("assistant", "b"), pair("user", "a")];
        assert_eq!(
            seeded(&previous, &[pair("user", "a"), pair("user", "c")]),
            1
        );
        assert_eq!(
            seeded(
                &previous,
                &[pair("assistant", "b"), pair("user", "a"), pair("user", "c")]
            ),
            2
        );
        assert_eq!(seeded(&previous, &[pair("user", "z")]), 0);
        assert_eq!(seeded(&[], &[pair("user", "a")]), 0);
    }

    #[test]
    fn history_relays_a_tools_identity_and_failure_and_a_messages_carry() {
        let history = json!({"state": {"status": "completed",
            "messages": [
                {"message_id": "u1", "role": "user", "content": "Hola", "timestamp": "2026-10-01T09:00:00Z",
                 "carried_from_run_id": "run-0"},
                {"message_id": "a1", "role": "assistant", "content": "Buenas", "carried_from_run_id": ""}],
            "tool_calls": [{"tool_call_id": "t1", "title": "web_search", "kind": "fetch", "status": "failed",
                "tool_server": "cadrumo_agent_tools", "tool_name": "web_search", "tool_reach": "online",
                "failure": {"code": "unreachable", "message": "No connection."}, "content": []}]},
            "usage": null});
        let status = json!({"status": "completed", "queued_messages": 0, "agent": null});
        let records =
            serde_json::to_value(history_records(&[("c1".into(), status, history)])).unwrap();
        assert_eq!(records[0]["carried_from_run_id"], "run-0");
        assert_eq!(records[0]["sent_at"], "2026-10-01T09:00:00Z");
        assert_eq!(
            records[1],
            json!({"kind": "tool", "reply_id": "c1", "id": "t1", "title": "web_search", "tool_kind": "fetch",
                   "status": "failed", "tool_server": "cadrumo_agent_tools", "tool_name": "web_search",
                   "tool_reach": "online", "failure": {"code": "unreachable", "message": "No connection."},
                   "details": []})
        );
        assert!(records[2].get("carried_from_run_id").is_none());
    }

    #[test]
    fn pending_requests_come_from_status_and_history_together() {
        let status = json!({"run_id": "run-1", "pending_clarification": {
            "type": "clarification_request", "request_id": "clar-1",
            "questions": [{"id": "q", "prompt": "¿Año?", "kind": "text", "options": null, "required": true}]
        }});
        let history = json!({"state": {"pending_permissions": [
            {"request_id": "perm-1", "description": "Read the ledger", "tool_call": "ledger_list", "tool_kind": "read",
             "options": [{"option_id": "ok", "name": "Allow", "kind": "allow_once"}]}
        ]}});
        assert_eq!(
            serde_json::to_value(pending_of("run-1", &status, &history)).unwrap(),
            json!({
                "questionnaires": [{"request_id": "clar-1", "reply_id": "run-1", "questions": [
                    {"id": "q", "prompt": "¿Año?", "kind": "text", "options": null, "required": true}
                ]}],
                "approvals": [{"request_id": "perm-1", "reply_id": "run-1", "source": "agent_tool",
                    "tool_call": "ledger_list", "description": "Read the ledger", "tool_kind": "read",
                    "options": [{"option_id": "ok", "name": "Allow", "kind": "allow_once"}]}]
            })
        );
    }

    #[test]
    fn instants_and_run_ids_follow_their_grammars() {
        let at = now();
        assert_eq!(at.len(), 20);
        assert!(at.starts_with("20") && at.ends_with('Z') && &at[10..11] == "T");
        let id = mint_run_id().unwrap();
        assert!(gateway::run_id(&id));
        assert_ne!(id, mint_run_id().unwrap());
    }
}

#[cfg(test)]
#[path = "session_composition_tests.rs"]
mod composition_tests;
