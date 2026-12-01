//! The Linux manager's own event loop: it serves the manager socket, polls the
//! supervisor and ends the session on SIGTERM, SIGINT or a logind shutdown, draining
//! the supervisor before the session lock is released.

use super::{
    ipc::Server,
    lifecycle::{Termination, shutdown_requested},
};
use crate::{background::Background, ipc, session::instance::SessionLock};
use std::{
    io,
    time::{Duration, Instant},
};

// The supervisor and its socket offer no waitable readiness here; poll at the manager's
// own interval, as the desktop host does.
const PACE: Duration = Duration::from_millis(50);
// The system bus is asked about a shutdown at this pace, not on every pass.
const SHUTDOWN_PACE: Duration = Duration::from_secs(1);

/// Custody is supplied by native admission, never manufactured by the event loop.
#[must_use = "a live manager host owns supervisor and native session custody"]
pub struct Host {
    background: Background,
    _session: SessionLock,
    server: Server,
    termination: Termination,
}

impl Host {
    pub fn new(
        background: Background,
        session: SessionLock,
        server: Server,
        termination: Termination,
    ) -> Self {
        Self {
            background,
            _session: session,
            server,
            termination,
        }
    }

    /// Run until the session ends and the supervisor has settled, or `bound` passes
    /// after the end began. A failure begins the session end too and is returned
    /// once the supervisor settles.
    pub fn run(mut self, bound: Duration) -> io::Result<()> {
        let mut ending: Option<Instant> = None;
        let mut failure: Option<io::Error> = None;
        let mut next_shutdown_check = Instant::now();
        loop {
            if ending.is_none() {
                let mut end = self.termination.requested();
                if !end && Instant::now() >= next_shutdown_check {
                    // An unreadable bus is not evidence of a shutdown.
                    end = shutdown_requested().unwrap_or(false);
                    next_shutdown_check = Instant::now() + SHUTDOWN_PACE;
                }
                if end {
                    ending = Some(Instant::now());
                    self.background.begin_session_end();
                }
            }
            let background = &mut self.background;
            let closing = ending.is_some();
            let served = self.server.poll(|_, request| {
                if matches!(request, ipc::Request::Status { .. }) {
                    return ipc::status(background.status());
                }
                ipc::respond(request, || {
                    if closing {
                        return Err(io::ErrorKind::WouldBlock.into());
                    }
                    background.retry()
                })
            });
            let polled = self.background.poll();
            if let Some(error) = served.err().or(polled.err()) {
                if failure.is_none() {
                    failure = Some(error);
                }
                if ending.is_none() {
                    ending = Some(Instant::now());
                    self.background.begin_session_end();
                }
            }
            if let Some(started) = ending {
                if self.background.session_end_settled() {
                    return failure.map_or(Ok(()), Err);
                }
                if started.elapsed() >= bound {
                    return Err(failure.unwrap_or_else(|| io::ErrorKind::TimedOut.into()));
                }
            }
            std::thread::sleep(PACE);
        }
    }
}
