//! The one rule that binds a Linux process to a login session.
//!
//! A process whose cgroup lies in a logind session scope keeps that session. A process of
//! the systemd user manager, where desktops place applications and autostart entries, has
//! no session of its own: it binds to its uid's single active local graphical session, and
//! only while every fact agrees. The facts are native observations gathered by the caller
//! around a held pidfd; no environment value is one of them. The runtime applies the same
//! rule to the same facts, and both are tested against `session_binding_cases.json`.

use serde::Deserialize;

/// What the native session lookup of the process returned.
#[derive(Clone, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case", tag = "kind", content = "session")]
pub enum ScopeLookup {
    /// The process lies in this session's scope.
    Session(String),
    /// The lookup positively found no session for the process.
    NoSession,
    /// The lookup failed for any other reason.
    Failed,
}

/// One login session of the process's uid, as logind reports it.
#[derive(Clone, Debug, PartialEq, Eq, Deserialize)]
pub struct SessionFacts {
    pub id: String,
    pub uid: u32,
    pub class: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub remote: bool,
    pub state: String,
}

impl SessionFacts {
    /// A live local graphical login of a person.
    fn graphical(&self, uid: u32) -> bool {
        self.uid == uid
            && self.class == "user"
            && matches!(self.kind.as_str(), "x11" | "wayland")
            && !self.remote
            && matches!(self.state.as_str(), "active" | "online")
    }
}

/// Everything the rule reads, gathered while the process is held.
#[derive(Clone, Debug, PartialEq, Eq, Deserialize)]
pub struct Facts {
    pub expected_uid: u32,
    pub owner_uid: u32,
    pub scope: ScopeLookup,
    /// The process's system unit, such as `user@1000.service`.
    pub system_unit: Option<String>,
    /// The process's unit inside the user manager, when it has one.
    pub user_unit: Option<String>,
    /// The uid's sessions; `None` when they could not all be read.
    pub sessions: Option<Vec<SessionFacts>>,
    pub boot_before: String,
    pub boot_after: String,
}

/// How the process reached its session.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Via {
    Scope,
    UserManager,
}

/// The session a process is bound to.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Binding {
    pub session: String,
    pub via: Via,
}

/// Why a process is not bound to a login session.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Refusal {
    /// The process belongs to another account.
    OwnerMismatch,
    /// A native fact could not be read.
    LookupFailed,
    /// The process is in neither a session scope nor its uid's user manager.
    OutsideUserManager,
    /// The uid has no local graphical login.
    NoGraphicalSession,
    /// The uid has more than one local graphical login, so the login meant is unknown.
    SeveralGraphicalSessions,
    /// The uid's one graphical login is not the active one on its seat.
    GraphicalSessionInactive,
    /// The machine restarted while the facts were read.
    BootChanged,
}

impl Refusal {
    /// The stable name of the reason, shared with the runtime and the window.
    pub fn code(self) -> &'static str {
        match self {
            Self::OwnerMismatch => "owner_mismatch",
            Self::LookupFailed => "lookup_failed",
            Self::OutsideUserManager => "outside_user_manager",
            Self::NoGraphicalSession => "no_graphical_session",
            Self::SeveralGraphicalSessions => "several_graphical_sessions",
            Self::GraphicalSessionInactive => "graphical_session_inactive",
            Self::BootChanged => "boot_changed",
        }
    }
}

impl std::fmt::Display for Refusal {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(self.code())
    }
}

impl std::error::Error for Refusal {}

/// Bind the process the facts describe, or say why it cannot be bound.
pub fn bind(facts: &Facts) -> Result<Binding, Refusal> {
    if facts.boot_before.is_empty() || facts.boot_after.is_empty() {
        return Err(Refusal::LookupFailed);
    }
    if facts.boot_before != facts.boot_after {
        return Err(Refusal::BootChanged);
    }
    if facts.owner_uid != facts.expected_uid {
        return Err(Refusal::OwnerMismatch);
    }
    match &facts.scope {
        ScopeLookup::Session(session) => {
            return Ok(Binding {
                session: session.clone(),
                via: Via::Scope,
            });
        }
        ScopeLookup::Failed => return Err(Refusal::LookupFailed),
        ScopeLookup::NoSession => {}
    }
    let manager = format!("user@{}.service", facts.owner_uid);
    let in_manager = facts.system_unit.as_deref() == Some(manager.as_str())
        && facts
            .user_unit
            .as_deref()
            .is_some_and(|unit| !unit.is_empty());
    if !in_manager {
        return Err(Refusal::OutsideUserManager);
    }
    let sessions = facts.sessions.as_ref().ok_or(Refusal::LookupFailed)?;
    let mut graphical = sessions
        .iter()
        .filter(|session| session.graphical(facts.owner_uid));
    let only = graphical.next().ok_or(Refusal::NoGraphicalSession)?;
    if graphical.next().is_some() {
        return Err(Refusal::SeveralGraphicalSessions);
    }
    if only.state != "active" {
        return Err(Refusal::GraphicalSessionInactive);
    }
    Ok(Binding {
        session: only.id.clone(),
        via: Via::UserManager,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Case {
        name: String,
        facts: Facts,
        expected: Expected,
    }

    #[derive(Deserialize)]
    #[serde(deny_unknown_fields, rename_all = "snake_case")]
    enum Expected {
        Bound { session: String, via: String },
        Refused(Refusal),
    }

    #[test]
    fn every_shared_case_reaches_its_expected_binding() {
        let cases: Vec<Case> =
            serde_json::from_str(include_str!("session_binding_cases.json")).unwrap();
        assert!(cases.len() >= 12);
        for case in cases {
            let outcome = bind(&case.facts);
            match case.expected {
                Expected::Bound { session, via } => {
                    let binding = outcome
                        .unwrap_or_else(|refusal| panic!("{}: refused with {refusal}", case.name));
                    assert_eq!(binding.session, session, "{}", case.name);
                    let via_name = match binding.via {
                        Via::Scope => "scope",
                        Via::UserManager => "user_manager",
                    };
                    assert_eq!(via_name, via, "{}", case.name);
                }
                Expected::Refused(refusal) => {
                    assert_eq!(outcome, Err(refusal), "{}", case.name);
                }
            }
        }
    }

    #[test]
    fn every_refusal_has_a_distinct_stable_code() {
        let all = [
            Refusal::OwnerMismatch,
            Refusal::LookupFailed,
            Refusal::OutsideUserManager,
            Refusal::NoGraphicalSession,
            Refusal::SeveralGraphicalSessions,
            Refusal::GraphicalSessionInactive,
            Refusal::BootChanged,
        ];
        let codes: std::collections::BTreeSet<_> = all.iter().map(|r| r.code()).collect();
        assert_eq!(codes.len(), all.len());
        for refusal in all {
            let parsed: Refusal = serde_json::from_value(refusal.code().into()).unwrap();
            assert_eq!(parsed, refusal);
        }
    }
}
