//! Decides what the runtime is told of a provider sign-in, from the snapshots
//! the service serves while the window observes the attempt.
//!
//! The service alone says whether an attempt is live and ends it at its own
//! limit. An attempt nobody observes any more is not reported, so a hold
//! lapses by itself.

use super::run_hold::{Phase, READ_EVERY};
use std::time::Instant;

/// The attempt last seen live, if any.
#[derive(Default)]
pub struct Attempt(Option<Live>);

struct Live {
    id: String,
    /// The runtime took the start; until it has, the start is what is due.
    started: bool,
    report_at: Instant,
}

impl Attempt {
    /// Notes one snapshot of the attempt `id` and reports it where a report is
    /// due. `report` answers whether the runtime took it.
    pub fn note(&mut self, id: &str, live: bool, now: Instant, report: impl FnOnce(Phase) -> bool) {
        let known = self.0.take_if(|held| held.id == id || live);
        let known = known.filter(|held| held.id == id);
        if !live {
            if known.is_some_and(|held| held.started) {
                report(Phase::Ended);
            }
            return;
        }
        let mut held = known.unwrap_or_else(|| Live {
            id: id.to_owned(),
            started: false,
            report_at: now,
        });
        if held.report_at <= now {
            let phase = if held.started {
                Phase::Running
            } else {
                Phase::Started
            };
            let taken = report(phase);
            held.started |= taken;
            held.report_at = now + READ_EVERY;
        }
        self.0 = Some(held);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// What one snapshot reported, answered by the runtime with `taken`.
    fn noted(
        attempt: &mut Attempt,
        id: &str,
        live: bool,
        now: Instant,
        taken: bool,
    ) -> Option<Phase> {
        let mut reported = None;
        attempt.note(id, live, now, |phase| {
            reported = Some(phase);
            taken
        });
        reported
    }

    #[test]
    fn a_live_attempt_is_reported_at_intervals_and_its_end_at_once() {
        let mut attempt = Attempt::default();
        let start = Instant::now();
        let due = start + READ_EVERY;
        for (live, now, expected) in [
            (true, start, Some(Phase::Started)),
            (true, start, None),
            (true, due, Some(Phase::Running)),
            (true, due, None),
            (false, due, Some(Phase::Ended)),
            // A later read of the ended attempt says nothing more.
            (false, due + READ_EVERY, None),
        ] {
            assert_eq!(noted(&mut attempt, "one", live, now, true), expected);
        }
    }

    #[test]
    fn a_start_the_runtime_did_not_take_is_reported_again_as_the_start() {
        let mut attempt = Attempt::default();
        let start = Instant::now();
        let due = start + READ_EVERY;
        assert_eq!(
            noted(&mut attempt, "one", true, start, false),
            Some(Phase::Started)
        );
        assert_eq!(noted(&mut attempt, "one", true, start, true), None);
        assert_eq!(
            noted(&mut attempt, "one", true, due, true),
            Some(Phase::Started)
        );
        assert_eq!(
            noted(&mut attempt, "one", true, due + READ_EVERY, true),
            Some(Phase::Running)
        );
    }

    #[test]
    fn a_new_attempt_is_started_at_once_and_an_older_ones_end_leaves_it() {
        let mut attempt = Attempt::default();
        let start = Instant::now();
        noted(&mut attempt, "one", true, start, true);
        assert_eq!(
            noted(&mut attempt, "two", true, start, true),
            Some(Phase::Started)
        );
        assert_eq!(noted(&mut attempt, "one", false, start, true), None);
        assert_eq!(
            noted(&mut attempt, "two", false, start, true),
            Some(Phase::Ended)
        );
    }
}
