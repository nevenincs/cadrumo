//! What the window sends for one act, checked for shape before any helper runs.
//!
//! The host names no act and knows no form: the act is one word the command
//! line validates, and the form is text the command line parses. Only the
//! documents' outer shape is checked here, where the parser holds them, so a
//! password is never copied out of the body.
use super::failure;
use cadrumo_application::error::application::{ErrorCode, Result};
use serde::{
    Deserialize, Deserializer,
    de::{self, Visitor},
};
use zeroize::Zeroizing;

/// The act's form and a password: well within the command line's own bound.
const BODY_LIMIT: usize = 64 * 1024;
/// One recovery code, JSON-escaped, within the command line's read-back bound.
const READ_BACK_LIMIT: usize = 8 * 1024;
const WORD_LIMIT: usize = 64;

const ACT_HEADER: &str = "x-cadrumo-act";
const CONFIRMED_HEADER: &str = "x-cadrumo-confirmed";
const HANDS_OVER_HEADER: &str = "x-cadrumo-hands-over";
const LANGUAGE_HEADER: &str = "x-cadrumo-language";

/// The module a Windows helper runs to adopt inherited HANDLEs before the command line.
#[cfg(any(windows, test))]
const WINDOWS_BOOTSTRAP: &str = "cadrumo_runtime.host.frontend.cli.windows_secret_bootstrap";

/// One act as the window names it.
#[derive(Debug, PartialEq)]
pub struct Act {
    pub name: String,
    pub confirmed: bool,
    pub hands_over: bool,
    pub language: Option<String>,
}

/// A lower-case word of letters, digits and underscores: an act or a language.
fn word(value: &str) -> Option<String> {
    (!value.is_empty()
        && value.len() <= WORD_LIMIT
        && value
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_'))
    .then(|| value.to_owned())
}

pub fn language(value: String) -> Result<String> {
    word(&value).ok_or_else(|| failure(ErrorCode::InvalidArguments))
}

fn switch(value: Option<&str>) -> Result<bool> {
    match value {
        None => Ok(false),
        Some("1") => Ok(true),
        Some(_) => Err(failure(ErrorCode::InvalidArguments)),
    }
}

impl Act {
    pub fn from_headers<'a>(header: impl Fn(&str) -> Option<&'a str>) -> Result<Self> {
        Ok(Self {
            name: header(ACT_HEADER)
                .and_then(word)
                .ok_or_else(|| failure(ErrorCode::InvalidArguments))?,
            confirmed: switch(header(CONFIRMED_HEADER))?,
            hands_over: switch(header(HANDS_OVER_HEADER))?,
            language: header(LANGUAGE_HEADER)
                .map(|value| language(value.to_owned()))
                .transpose()?,
        })
    }
}

/// A string member whose text stays where the parser holds it.
struct Text;
impl<'de> Deserialize<'de> for Text {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> std::result::Result<Self, D::Error> {
        struct Visit;
        impl Visitor<'_> for Visit {
            type Value = Text;
            fn expecting(&self, formatter: &mut std::fmt::Formatter) -> std::fmt::Result {
                formatter.write_str("a string")
            }
            fn visit_str<E: de::Error>(self, _value: &str) -> std::result::Result<Text, E> {
                Ok(Text)
            }
        }
        deserializer.deserialize_str(Visit)
    }
}

/// The exact document `config installation act --secrets-stdin` reads.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ActDocument {
    #[serde(rename = "form")]
    _form: Option<Text>,
    #[serde(rename = "passphrase")]
    _passphrase: Option<Text>,
}

/// The exact copy the command line reads back on the verification pipe.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReadBack {
    #[serde(rename = "recovery_code")]
    _recovery_code: Text,
}

fn object(bytes: &[u8], limit: usize) -> Result<()> {
    // A derived struct also reads an array of its fields: only an object is
    // the document the command line reads.
    if bytes.len() > limit || bytes.trim_ascii_start().first() != Some(&b'{') {
        return Err(failure(ErrorCode::InvalidArguments));
    }
    Ok(())
}

pub fn act_document(body: Zeroizing<Vec<u8>>) -> Result<Zeroizing<Vec<u8>>> {
    object(&body, BODY_LIMIT)?;
    serde_json::from_slice::<ActDocument>(&body)
        .map_err(|_| failure(ErrorCode::InvalidArguments))?;
    Ok(body)
}

/// The read-back line: the checked object and its newline frame.
pub fn read_back_document(body: Zeroizing<Vec<u8>>) -> Result<Zeroizing<Vec<u8>>> {
    object(&body, READ_BACK_LIMIT)?;
    serde_json::from_slice::<ReadBack>(&body).map_err(|_| failure(ErrorCode::InvalidArguments))?;
    // The command line reads one line: a newline inside would end it early.
    if body.contains(&b'\n') || body.contains(&b'\r') {
        return Err(failure(ErrorCode::InvalidArguments));
    }
    let mut line = Zeroizing::new(Vec::with_capacity(body.len() + 1));
    line.extend_from_slice(&body);
    line.push(b'\n');
    Ok(line)
}

/// The code a delivered handoff line carries, or `None` for any other line.
pub fn delivered_code(line: &[u8]) -> Option<String> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Handoff {
        recovery_code: String,
    }
    serde_json::from_slice::<Handoff>(line)
        .ok()
        .map(|handoff| handoff.recovery_code)
        .filter(|code| !code.is_empty())
}

fn language_arguments(language: Option<&str>) -> Vec<String> {
    language
        .map(|language| vec!["--language".to_owned(), language.to_owned()])
        .unwrap_or_default()
}

pub fn catalogue_arguments(language: Option<&str>) -> Vec<String> {
    let mut arguments: Vec<String> = ["--format", "json", "config", "installation", "catalogue"]
        .map(str::to_owned)
        .to_vec();
    arguments.extend(language_arguments(language));
    arguments
}

pub fn act_arguments(act: &Act) -> Vec<String> {
    let mut arguments: Vec<String> = ["--format", "json", "config", "installation", "act", "--act"]
        .map(str::to_owned)
        .to_vec();
    arguments.push(act.name.clone());
    if act.confirmed {
        arguments.push("--confirmed".to_owned());
    }
    arguments.push("--secrets-stdin".to_owned());
    arguments.extend(language_arguments(act.language.as_deref()));
    arguments
}

/// The descriptor pair a POSIX helper is told about.
#[cfg(any(not(windows), test))]
pub fn descriptor_arguments(handoff: u64, verification: u64) -> Vec<String> {
    vec![
        "--recovery-handoff-fd".to_owned(),
        handoff.to_string(),
        "--recovery-verification-fd".to_owned(),
        verification.to_string(),
    ]
}

/// The bootstrap that adopts the inherited HANDLE pair, then the command line's own arguments.
#[cfg(any(windows, test))]
pub fn windows_handover_arguments(act: &Act, handoff: u64, verification: u64) -> Vec<String> {
    let mut arguments: Vec<String> = vec![
        "-I".to_owned(),
        "-m".to_owned(),
        WINDOWS_BOOTSTRAP.to_owned(),
        "--recovery-handoff-handle".to_owned(),
        handoff.to_string(),
        "--recovery-verification-handle".to_owned(),
        verification.to_string(),
        "--".to_owned(),
    ];
    arguments.extend(act_arguments(act));
    arguments
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    fn act(headers: &[(&str, &str)]) -> Result<Act> {
        let headers: BTreeMap<&str, &str> = headers.iter().copied().collect();
        Act::from_headers(|name| headers.get(name).copied())
    }

    #[test]
    fn an_act_is_one_word_and_its_switches_are_exactly_one() {
        let named = act(&[
            (ACT_HEADER, "recovery_enroll"),
            (CONFIRMED_HEADER, "1"),
            (HANDS_OVER_HEADER, "1"),
            (LANGUAGE_HEADER, "es"),
        ])
        .unwrap();
        assert_eq!(
            named,
            Act {
                name: "recovery_enroll".into(),
                confirmed: true,
                hands_over: true,
                language: Some("es".into()),
            }
        );
        let plain = act(&[(ACT_HEADER, "storage_inventory")]).unwrap();
        assert!(!plain.confirmed && !plain.hands_over && plain.language.is_none());
        for refused in [
            vec![],
            vec![(ACT_HEADER, "")],
            vec![(ACT_HEADER, "Storage")],
            vec![(ACT_HEADER, "storage inventory")],
            vec![(ACT_HEADER, "--help")],
            vec![(ACT_HEADER, "storage_check"), (CONFIRMED_HEADER, "true")],
            vec![(ACT_HEADER, "storage_check"), (LANGUAGE_HEADER, "../es")],
        ] {
            assert!(act(&refused).is_err(), "{refused:?}");
        }
        assert!(act(&[(ACT_HEADER, &"a".repeat(WORD_LIMIT + 1))]).is_err());
    }

    #[test]
    fn only_the_exact_act_document_passes_to_the_command_line() {
        for valid in [
            &br#"{"form":"{\"label\":\"synthetic\"}","passphrase":"pa\"ss"}"#[..],
            br#"{"form":"{}"}"#,
            br#"{}"#,
        ] {
            assert_eq!(
                &*act_document(Zeroizing::new(valid.to_vec())).unwrap(),
                valid
            );
        }
        for invalid in [
            &br#"{"form":{}}"#[..],
            br#"{"form":"{}","extra":"x"}"#,
            br#"{"passphrase":1}"#,
            br#"["{}",""]"#,
            b"not json",
        ] {
            assert!(act_document(Zeroizing::new(invalid.to_vec())).is_err());
        }
        let long = format!(r#"{{"form":"{}"}}"#, "a".repeat(BODY_LIMIT));
        assert!(act_document(Zeroizing::new(long.into_bytes())).is_err());
    }

    #[test]
    fn a_read_back_is_one_framed_line_of_the_exact_copy() {
        let line =
            read_back_document(Zeroizing::new(br#"{"recovery_code":"SYNTH-1"}"#.to_vec())).unwrap();
        assert_eq!(&*line, b"{\"recovery_code\":\"SYNTH-1\"}\n");
        for invalid in [
            &br#"{"recovery_code":"a","extra":"b"}"#[..],
            br#"{"recovery_code":1}"#,
            b"{\"recovery_code\":\"a\"}\n",
            br#"{}"#,
        ] {
            assert!(read_back_document(Zeroizing::new(invalid.to_vec())).is_err());
        }
    }

    #[test]
    fn only_a_handoff_object_with_a_code_is_a_delivered_code() {
        assert_eq!(
            delivered_code(br#"{"recovery_code":"SYNTH-2"}"#).as_deref(),
            Some("SYNTH-2")
        );
        assert!(delivered_code(br#"{"recovery_code":""}"#).is_none());
        assert!(delivered_code(br#"{"recovery_code":"a","x":1}"#).is_none());
        assert!(delivered_code(b"").is_none());
    }

    #[test]
    fn the_helpers_run_the_served_commands_with_the_form_on_standard_input() {
        assert_eq!(
            catalogue_arguments(Some("hu")),
            [
                "--format",
                "json",
                "config",
                "installation",
                "catalogue",
                "--language",
                "hu"
            ]
        );
        let enroll = Act {
            name: "recovery_enroll".into(),
            confirmed: true,
            hands_over: true,
            language: None,
        };
        let arguments = act_arguments(&enroll);
        assert_eq!(
            arguments,
            [
                "--format",
                "json",
                "config",
                "installation",
                "act",
                "--act",
                "recovery_enroll",
                "--confirmed",
                "--secrets-stdin"
            ]
        );
        assert_eq!(
            descriptor_arguments(7, 9),
            [
                "--recovery-handoff-fd",
                "7",
                "--recovery-verification-fd",
                "9"
            ]
        );
        let windows = windows_handover_arguments(&enroll, 700, 900);
        assert_eq!(
            windows[..8],
            [
                "-I",
                "-m",
                WINDOWS_BOOTSTRAP,
                "--recovery-handoff-handle",
                "700",
                "--recovery-verification-handle",
                "900",
                "--"
            ]
        );
        assert_eq!(windows[8..], arguments[..]);
    }
}
