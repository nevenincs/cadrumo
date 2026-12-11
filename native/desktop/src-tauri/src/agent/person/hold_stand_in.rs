//! The person tests' stand-in for the runtime's `session hold` command: it speaks
//! the person protocol one JSON line at a time, step by step as the script in
//! `CADRUMO_PERSON_HOLD_SCRIPT` orders, the same on every operating system.
//!
//! It is its own test target, never a module of the desktop. Cargo runs it as a
//! test with no script, and then it does nothing.
use serde::Deserialize;
use serde_json::Value;
use std::{
    io::{BufRead, Write},
    path::PathBuf,
    process::ExitCode,
    time::Duration,
};

#[derive(Deserialize)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
enum Step {
    /// Writes this line.
    Write(Value),
    /// Reads a request, writes `pushes`, and answers it with `answer`, carrying
    /// the request's id, after `delay_ms`; exits 9 when `action` is set and the
    /// request names another.
    Reply {
        answer: Value,
        #[serde(default)]
        pushes: Vec<Value>,
        #[serde(default)]
        action: Option<String>,
        #[serde(default)]
        delay_ms: u64,
    },
    /// Reads one line, or the end of input, and ignores it.
    Read,
    /// Reads the end of input; exits 9 when a line arrives instead.
    ExpectEnd,
    /// Waits until this file exists.
    AwaitFile(PathBuf),
    /// Exits with this code.
    Exit(u8),
}

fn main() -> ExitCode {
    let Ok(script) = std::env::var("CADRUMO_PERSON_HOLD_SCRIPT") else {
        return ExitCode::SUCCESS;
    };
    let script: Vec<Step> = serde_json::from_str(&script).expect("the script is valid");
    let mut input = std::io::stdin().lock();
    let mut output = std::io::stdout().lock();
    let mut write = |line: &Value| {
        serde_json::to_writer(&mut output, line).expect("the line is written");
        output.write_all(b"\n").expect("the line is ended");
        output.flush().expect("the line is flushed");
    };
    let mut read = || {
        let mut line = String::new();
        match input.read_line(&mut line).expect("input is readable") {
            0 => None,
            _ => Some(line),
        }
    };
    for step in script {
        match step {
            Step::Write(line) => write(&line),
            Step::Reply {
                mut answer,
                pushes,
                action,
                delay_ms,
            } => {
                let Some(request) = read() else {
                    return ExitCode::from(8);
                };
                let request: Value = serde_json::from_str(&request).expect("a JSON request");
                if action.is_some_and(|action| request["action"] != action.as_str()) {
                    return ExitCode::from(9);
                }
                for push in &pushes {
                    write(push);
                }
                std::thread::sleep(Duration::from_millis(delay_ms));
                answer["request_id"] = request["request_id"].clone();
                write(&answer);
            }
            Step::Read => {
                let _ = read();
            }
            Step::ExpectEnd => {
                if read().is_some() {
                    return ExitCode::from(9);
                }
            }
            Step::AwaitFile(path) => {
                while !path.exists() {
                    std::thread::sleep(Duration::from_millis(20));
                }
            }
            Step::Exit(code) => return ExitCode::from(code),
        }
    }
    ExitCode::SUCCESS
}
