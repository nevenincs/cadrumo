//! The native interpreter host's installation refusal, read from how a package child ended.
//!
//! A program the installed package cannot start ends, before Python runs, with the declared
//! installation status and one last standard-error line,
//! `{"native_refusal":"<code>","subject":"<image>"}`, naming one of the declared
//! installation codes and the image. Only that status with exactly that line reads as the
//! refusal: nothing else the child wrote is read, and no text of it reaches the window.

use cadrumo_platform::{INSTALLATION_REFUSALS, INSTALLATION_UNAVAILABLE_EXIT};
use serde::Deserialize;

/// The longest image name a refusal line names.
const SUBJECT_MAX: usize = 64;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RefusalLine {
    native_refusal: String,
    subject: String,
}

/// The declared installation refusal code a child that exited with `exit_code` and wrote
/// `standard_error` reported, or `None` when it reported none.
pub fn installation_refusal(exit_code: Option<i32>, standard_error: &[u8]) -> Option<&'static str> {
    if exit_code.and_then(|code| u32::try_from(code).ok()) != Some(INSTALLATION_UNAVAILABLE_EXIT) {
        return None;
    }
    let last = standard_error
        .split(|byte| *byte == b'\n')
        .map(<[u8]>::trim_ascii)
        .rfind(|line| !line.is_empty())?;
    let line: RefusalLine = serde_json::from_slice(last).ok()?;
    let named = !line.subject.is_empty()
        && line.subject.len() <= SUBJECT_MAX
        && line
            .subject
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.'));
    if !named {
        return None;
    }
    INSTALLATION_REFUSALS
        .iter()
        .copied()
        .find(|code| *code == line.native_refusal)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn status() -> Option<i32> {
        Some(i32::try_from(INSTALLATION_UNAVAILABLE_EXIT).unwrap())
    }

    fn line(code: &str, subject: &str) -> Vec<u8> {
        format!("{{\"native_refusal\":\"{code}\",\"subject\":\"{subject}\"}}").into_bytes()
    }

    #[test]
    fn every_declared_code_is_read_after_the_hosts_own_diagnostic_lines() {
        for code in INSTALLATION_REFUSALS {
            let mut written =
                b"CADRUMO: C:\\private\\cadrumo.exe is not part of an installed CADRUMO package\r\n"
                    .to_vec();
            written.extend(line(code, "cadrumo"));
            written.extend(b"\r\n\r\n");
            assert_eq!(installation_refusal(status(), &written), Some(*code));
        }
    }

    #[test]
    fn the_line_names_nothing_without_the_reserved_status() {
        let written = line("installation_damaged", "python");
        for other in [None, Some(0), Some(1), Some(120), Some(125), Some(-119)] {
            assert_eq!(installation_refusal(other, &written), None, "{other:?}");
        }
    }

    #[test]
    fn the_status_names_nothing_without_exactly_a_declared_line() {
        let refused = [
            Vec::new(),
            b"CADRUMO: native bootstrap failed".to_vec(),
            line("invocation_undeclared", "cadrumo-agent"),
            line("installation_damaged_otherwise", "python"),
            line("installation_damaged", ""),
            line("installation_damaged", "C:\\private\\path"),
            line("installation_damaged", &"x".repeat(SUBJECT_MAX + 1)),
            br#"{"native_refusal":"installation_damaged","subject":"python","detail":"x"}"#
                .to_vec(),
            br#"{"native_refusal":"installation_damaged"}"#.to_vec(),
        ];
        for written in refused {
            assert_eq!(
                installation_refusal(status(), &written),
                None,
                "{}",
                String::from_utf8_lossy(&written)
            );
        }
        // A refusal line followed by anything else is not the host's last line.
        let mut followed = line("installation_damaged", "python");
        followed.extend(b"\nTraceback (most recent call last):\n");
        assert_eq!(installation_refusal(status(), &followed), None);
    }
}
