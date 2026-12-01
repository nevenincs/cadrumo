//! A recovery-code pipe reaches the helper it is passed to and no other
//! process the host starts meanwhile.
use super::{ACT, CATALOGUE, exchange::Pipes};
use crate::shell::sign_in::process::Children;
use cadrumo_application::diagnostics::Diagnostics;
use std::{
    io::Read,
    process::Command,
    sync::{Arc, Barrier},
    thread,
    time::Duration,
};

/// A process that writes `word` and a newline into the pipe end numbered
/// `number`, if it holds that end, and stays a moment so others overlap it.
fn writer(number: u64, word: &str) -> Command {
    #[cfg(windows)]
    {
        let script = format!(
            "try {{ $h = New-Object Microsoft.Win32.SafeHandles.SafeFileHandle([IntPtr]{number}, $false); \
             $s = New-Object System.IO.FileStream($h, [System.IO.FileAccess]::Write); \
             $b = [Text.Encoding]::ASCII.GetBytes(\"{word}`n\"); $s.Write($b, 0, $b.Length); $s.Flush() }} catch {{ }}; \
             Start-Sleep -Milliseconds 300"
        );
        let root = std::env::var_os("SystemRoot").unwrap();
        let mut command = Command::new(
            std::path::Path::new(&root).join("System32/WindowsPowerShell/v1.0/powershell.exe"),
        );
        command.args([
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            &script,
        ]);
        command
    }
    #[cfg(unix)]
    {
        let mut command = Command::new("/bin/sh");
        command.args([
            "-c",
            &format!("printf '{word}\\n' > /dev/fd/{number} 2>/dev/null; sleep 0.3"),
        ]);
        command
    }
}

#[test]
fn a_process_started_beside_the_helper_never_receives_its_pipe() {
    let children = Arc::new(Children::new(Arc::new(Diagnostics::default())));
    let pipes = Pipes::open().unwrap();
    let number = pipes.handoff_number();
    let (mut handoff, ends) = pipes.into_parts();
    let started = Arc::new(Barrier::new(2));
    // Probes on the read lane, before, while and after the helper is created.
    let probing = {
        let children = children.clone();
        let started = started.clone();
        thread::spawn(move || {
            for probe in 0..4 {
                if probe == 1 {
                    started.wait();
                }
                let _ = children.read(CATALOGUE, writer(number, "LEAK"));
            }
        })
    };
    started.wait();
    let helper = children
        .run_within_inheriting(
            ACT,
            writer(number, "OWNED"),
            None,
            Duration::from_secs(60),
            ends,
        )
        .unwrap();
    assert!(helper.success);
    probing.join().unwrap();
    // Every copy of the write end is closed once the helper and probes ended.
    let mut received = String::new();
    handoff.read_to_string(&mut received).unwrap();
    assert_eq!(received, "OWNED\n");
}
