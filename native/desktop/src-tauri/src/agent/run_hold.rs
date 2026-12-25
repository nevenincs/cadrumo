//! Tells the runtime that a reply the person asked for is being written, so
//! their sign-in is not cut while it is.
//!
//! The agent's own event stream and run status say what the run is doing;
//! nothing here decides it. A run is reported under way only on a status read
//! that says so, and a run whose state cannot be read is not reported at all,
//! so a hold lapses by itself. The runtime decides what a report is worth.

use super::{gateway::Client, sse, supervisor::protocol::Gateway};
use serde_json::{Value, json};
use std::{
    io::Read,
    thread,
    time::{Duration, Instant},
};

/// How often a run under way is read and reported: well inside any idle limit.
pub const READ_EVERY: Duration = Duration::from_secs(30);
/// How often a broken stream is reopened before the run is left unreported.
const RECONNECTS: usize = 3;
const RECONNECT_AFTER: Duration = Duration::from_millis(500);

/// What the runtime is told of one run, or of other work the person started.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    Started,
    Running,
    /// It waits for the person or for its turn, or nobody can say that it runs.
    Waiting,
    Ended,
}

impl Phase {
    /// The phase's name in the runtime's protocol.
    pub fn name(self) -> &'static str {
        match self {
            Self::Started => "started",
            Self::Running => "running",
            Self::Waiting => "waiting",
            Self::Ended => "ended",
        }
    }

    /// The phase a run's own status names.
    fn of(status: &Value) -> Self {
        match status.get("status").and_then(Value::as_str) {
            Some("running") => Self::Running,
            Some("completed" | "failed" | "cancelled" | "archived") => Self::Ended,
            _ => Self::Waiting,
        }
    }
}

/// The request that tells the person's session what one piece of work does.
pub fn report(work: &str, id: &str, phase: Phase) -> Value {
    json!({"action": "held_work", "work": work, "work_id": id, "phase": phase.name()})
}

/// Reports one phase; false when there is no session left to report to.
pub type Report = Box<dyn FnMut(Phase) -> bool + Send>;

/// When the run's status is due to be read, by what its stream has shown.
struct Follower {
    read_at: Instant,
}

impl Follower {
    fn new(now: Instant) -> Self {
        Self {
            read_at: now + READ_EVERY,
        }
    }

    /// The phase one event of the stream calls for, if any. `read` reads the
    /// run's status; a status that cannot be read reports nothing.
    fn event(
        &mut self,
        kind: &str,
        now: Instant,
        read: impl FnOnce() -> Option<Value>,
    ) -> Option<Phase> {
        match kind {
            "thread_terminal" => Some(Phase::Ended),
            // The answer has no event of its own, so the next status read
            // says when the run goes on.
            "permission_request" | "clarification_pending" => {
                self.read_at = now + READ_EVERY;
                Some(Phase::Waiting)
            }
            _ if now < self.read_at => None,
            _ => {
                self.read_at = now + READ_EVERY;
                read().map(|status| Phase::of(&status))
            }
        }
    }
}

/// Follows a run the person just started until it ends, its stream is lost or
/// there is no session to report to, from a thread of its own.
pub fn follow(gateway: &Gateway, run: &str, mut report: Report) {
    let client = Client::new(gateway);
    let run = run.to_owned();
    thread::spawn(move || {
        if report(Phase::Started) {
            follow_stream(&client, &run, &mut report);
        }
    });
}

fn follow_stream(client: &Client, run: &str, report: &mut Report) {
    let mut follower = Follower::new(Instant::now());
    let mut cursor: Option<String> = None;
    let mut attempts = 0;
    while attempts <= RECONNECTS {
        if attempts > 0 {
            thread::sleep(RECONNECT_AFTER);
        }
        attempts += 1;
        let Ok(mut body) = client.stream(run, cursor.as_deref()) else {
            continue;
        };
        let mut decoder = sse::Decoder::default();
        let mut buffer = vec![0u8; 16 * 1024];
        while let Ok(count @ 1..) = body.read(&mut buffer) {
            let Ok(events) = decoder.feed(&buffer[..count]) else {
                break;
            };
            for event in events {
                attempts = 0;
                let read = || client.run_status(run).ok();
                let phase = follower.event(&event.event, Instant::now(), read);
                cursor = event.id.or(cursor);
                if let Some(phase) = phase
                    && (!report(phase) || phase == Phase::Ended)
                {
                    return;
                }
            }
        }
    }
    // The stream is gone. A run that is known to have ended still gives the
    // person their time to read it; any other is left to lapse.
    if let Ok(status) = client.run_status(run)
        && Phase::of(&status) == Phase::Ended
    {
        report(Phase::Ended);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn unread() -> Option<Value> {
        unreachable!("this event reads no status")
    }

    #[test]
    fn a_run_is_reported_under_way_only_on_a_status_that_says_so() {
        let start = Instant::now();
        let mut follower = Follower::new(start);
        assert_eq!(follower.event("message_chunk", start, unread), None);
        let mut now = start;
        for (status, expected) in [
            (Some(json!({"status": "running"})), Some(Phase::Running)),
            (Some(json!({"status": "submitted"})), Some(Phase::Waiting)),
            (
                Some(json!({"status": "input_required"})),
                Some(Phase::Waiting),
            ),
            (
                Some(json!({"status": "repair_needed"})),
                Some(Phase::Waiting),
            ),
            (Some(json!({"status": "unheard_of"})), Some(Phase::Waiting)),
            (Some(json!({})), Some(Phase::Waiting)),
            (Some(json!({"status": "failed"})), Some(Phase::Ended)),
            // A status that cannot be read says nothing.
            (None, None),
        ] {
            now += READ_EVERY;
            assert_eq!(follower.event("heartbeat", now, || status), expected);
            // Reads are spaced: the next event asks for none.
            assert_eq!(follower.event("heartbeat", now, unread), None);
        }
    }

    #[test]
    fn a_run_that_asks_the_person_waits_until_a_later_status_says_it_runs() {
        let start = Instant::now();
        let mut follower = Follower::new(start);
        for asks in ["permission_request", "clarification_pending"] {
            let due = start + READ_EVERY;
            assert_eq!(follower.event(asks, due, unread), Some(Phase::Waiting));
            assert_eq!(follower.event("heartbeat", due, unread), None);
            assert_eq!(
                follower.event("heartbeat", due + READ_EVERY, || Some(
                    json!({"status": "running"})
                )),
                Some(Phase::Running)
            );
        }
    }

    #[test]
    fn a_settled_run_is_reported_as_ended_at_once() {
        let start = Instant::now();
        assert_eq!(
            Follower::new(start).event("thread_terminal", start, unread),
            Some(Phase::Ended)
        );
    }
}
