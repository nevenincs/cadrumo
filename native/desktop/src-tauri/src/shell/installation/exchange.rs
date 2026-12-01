//! The two inherited pipes of an act that hands out a recovery code, and the
//! wait for whichever comes first: the code on the handoff pipe, or the
//! helper's end.
//!
//! The helper's ends go to the run that creates the helper, which passes
//! them to that process alone and closes this process's copies once it is
//! created.
use super::{failure, request};
use crate::shell::sign_in::process::Output;
use cadrumo_application::error::application::{ErrorCode, Result};
use cadrumo_platform::inherited_pipe::{self, ChildEnd};
use std::{
    io::{PipeReader, PipeWriter, Read, Write},
    sync::mpsc::{self, Receiver, RecvTimeoutError, Sender},
    thread,
    time::Duration,
};
use zeroize::Zeroizing;

/// The most a handoff line may carry: the command line's own bound.
const HANDOFF_LIMIT: usize = 8 * 1024;

pub struct Pipes {
    handoff: PipeReader,
    handoff_child: ChildEnd,
    verification: PipeWriter,
    verification_child: ChildEnd,
}

impl Pipes {
    pub fn open() -> Result<Self> {
        let pipe = |error| {
            failure(ErrorCode::EnvironmentFailed)
                .with_reason("installation_pipe")
                .caused_by(error)
        };
        let (handoff, handoff_child) = inherited_pipe::from_child().map_err(pipe)?;
        let (verification, verification_child) = inherited_pipe::to_child().map_err(pipe)?;
        Ok(Self {
            handoff,
            handoff_child,
            verification,
            verification_child,
        })
    }

    pub fn handoff_number(&self) -> u64 {
        self.handoff_child.number()
    }

    pub fn verification_number(&self) -> u64 {
        self.verification_child.number()
    }

    /// The handoff reader and both child ends, closing the verification writer.
    #[cfg(test)]
    pub fn into_parts(self) -> (PipeReader, Vec<ChildEnd>) {
        (
            self.handoff,
            vec![self.handoff_child, self.verification_child],
        )
    }
}

enum Event {
    Line(Zeroizing<Vec<u8>>),
    Settled(Result<Output>),
}

/// An act waiting for the person's copy of the code it delivered.
pub struct Handover {
    verification: PipeWriter,
    events: Receiver<Event>,
    settled: Option<Result<Output>>,
}

impl Handover {
    /// Whether the helper may still be waiting for the copy.
    pub fn waiting(&self) -> bool {
        self.settled.is_none()
    }

    /// Write the copy, or close the pipe to decline, then wait for the act to settle.
    pub fn finish(
        mut self,
        copy: Option<Zeroizing<Vec<u8>>>,
        deadline: Duration,
    ) -> Result<Output> {
        if let Some(settled) = self.settled.take() {
            return settled;
        }
        if let Some(copy) = copy {
            // A helper that already ended closed its end: it settles below.
            let _ = self.verification.write_all(&copy);
        }
        drop(self.verification);
        wait_settled(&self.events, deadline)
    }
}

pub enum Started {
    Delivered { code: String, handover: Handover },
    Settled(Result<Output>),
}

fn wait_settled(events: &Receiver<Event>, deadline: Duration) -> Result<Output> {
    loop {
        match events.recv_timeout(deadline) {
            Ok(Event::Settled(output)) => return output,
            Ok(Event::Line(_)) => {}
            Err(RecvTimeoutError::Timeout) => {
                return Err(failure(ErrorCode::TimedOut).with_reason("installation_act_timeout"));
            }
            Err(RecvTimeoutError::Disconnected) => {
                return Err(failure(ErrorCode::ReadFailed).with_reason("installation_act_lost"));
            }
        }
    }
}

/// Read one bounded line, or nothing when the writer closed without one.
fn read_line(mut handoff: impl Read, events: &Sender<Event>) {
    let mut line = Zeroizing::new(Vec::new());
    let mut byte = [0u8; 1];
    while line.len() <= HANDOFF_LIMIT {
        match handoff.read(&mut byte) {
            Ok(1) if byte[0] == b'\n' => {
                let _ = events.send(Event::Line(line));
                return;
            }
            Ok(1) => line.push(byte[0]),
            _ => return,
        }
    }
}

/// Run the helper, handing it the ends it inherits, and wait for its code or
/// its end, whichever comes first.
pub fn start(
    pipes: Pipes,
    run: impl FnOnce(Vec<ChildEnd>) -> Result<Output> + Send + 'static,
) -> Result<Started> {
    let Pipes {
        handoff,
        handoff_child,
        verification,
        verification_child,
    } = pipes;
    let (events, received) = mpsc::channel();
    let reader = events.clone();
    thread::Builder::new()
        .name("installation-handoff".into())
        .spawn(move || read_line(handoff, &reader))
        .map_err(|error| failure(ErrorCode::EnvironmentFailed).caused_by(error))?;
    thread::Builder::new()
        .name("installation-act".into())
        .spawn(move || {
            let _ = events.send(Event::Settled(run(vec![handoff_child, verification_child])));
        })
        .map_err(|error| failure(ErrorCode::EnvironmentFailed).caused_by(error))?;
    let first = received
        .recv()
        .map_err(|_| failure(ErrorCode::ReadFailed).with_reason("installation_act_lost"))?;
    match first {
        Event::Settled(output) => Ok(Started::Settled(output)),
        Event::Line(line) => match request::delivered_code(&line) {
            Some(code) => Ok(Started::Delivered {
                code,
                handover: Handover {
                    verification,
                    events: received,
                    settled: None,
                },
            }),
            None => {
                // Not a code: decline it, so the act settles without one.
                drop(verification);
                Ok(Started::Settled(wait_settled(
                    &received,
                    super::ACT_DEADLINE,
                )))
            }
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader};

    fn output(stdout: &[u8]) -> Output {
        Output {
            success: true,
            stdout: Zeroizing::new(stdout.to_vec()),
            stderr: Zeroizing::new(Vec::new()),
        }
    }

    /// A stand-in helper that delivers `code` on its handoff pipe and settles
    /// with the copy it read back, as the command line does.
    fn helper(
        code: &'static [u8],
    ) -> (
        Pipes,
        impl FnOnce(Vec<ChildEnd>) -> Result<Output> + Send + 'static,
    ) {
        let (handoff_reader, mut handoff_writer) = std::io::pipe().unwrap();
        let (verification_reader, verification_writer) = std::io::pipe().unwrap();
        let pipes = Pipes::open().unwrap();
        let pipes = Pipes {
            handoff: handoff_reader,
            verification: verification_writer,
            ..pipes
        };
        let run = move |_ends: Vec<ChildEnd>| {
            handoff_writer.write_all(code).unwrap();
            drop(handoff_writer);
            let mut copy = String::new();
            BufReader::new(verification_reader)
                .read_line(&mut copy)
                .unwrap();
            Ok(output(copy.trim_end().as_bytes()))
        };
        (pipes, run)
    }

    #[test]
    fn a_delivered_code_is_handed_over_and_the_copy_settles_the_act() {
        let (pipes, run) = helper(b"{\"recovery_code\":\"SYNTH-3\"}\n");
        let Started::Delivered { code, handover } = start(pipes, run).unwrap() else {
            panic!("the code was not handed over");
        };
        assert_eq!(code, "SYNTH-3");
        assert!(handover.waiting());
        let copy =
            request::read_back_document(Zeroizing::new(br#"{"recovery_code":"SYNTH-3"}"#.to_vec()))
                .unwrap();
        let settled = handover
            .finish(Some(copy), Duration::from_secs(10))
            .unwrap();
        assert_eq!(&*settled.stdout, br#"{"recovery_code":"SYNTH-3"}"#);
    }

    #[test]
    fn a_declined_code_closes_the_pipe_and_the_helper_reads_nothing() {
        let (pipes, run) = helper(b"{\"recovery_code\":\"SYNTH-4\"}\n");
        let Started::Delivered { handover, .. } = start(pipes, run).unwrap() else {
            panic!("the code was not handed over");
        };
        let settled = handover.finish(None, Duration::from_secs(10)).unwrap();
        assert!(settled.stdout.is_empty());
    }

    #[test]
    fn a_helper_that_ends_without_a_code_settles_at_once() {
        let pipes = Pipes::open().unwrap();
        let settled = start(pipes, |_ends| Ok(output(b"done"))).unwrap();
        let Started::Settled(Ok(output)) = settled else {
            panic!("the act did not settle");
        };
        assert_eq!(&*output.stdout, b"done");
    }

    #[test]
    fn a_line_that_is_not_a_code_is_declined() {
        let (pipes, run) = helper(b"{\"other\":\"x\"}\n");
        let Started::Settled(Ok(output)) = start(pipes, run).unwrap() else {
            panic!("the act did not settle");
        };
        assert!(output.stdout.is_empty());
    }
}
