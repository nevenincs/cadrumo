//! Compact manager socket names from the shared native contract.
//!
//! A name digests the root-scoped manager identifier with the native owner and login
//! session, so two storage roots in one session, two sessions of one owner, and two
//! owners never share a socket, while the name stays short enough for `sun_path`.

use crate::contract::{
    MANAGER_SOCKET_DIGEST_BYTES, MANAGER_SOCKET_DOMAIN, MANAGER_SOCKET_MAX_IDENTIFIER_BYTES,
    MANAGER_SOCKET_PREFIX, MANAGER_SOCKET_SUFFIX,
};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use sha2::{Digest, Sha256};
use std::io;

/// The socket name of a Darwin session: the owner uid and the audit session id are
/// canonical decimal u32 values.
pub fn darwin(manager_id: &str, user: &str, session: &str) -> io::Result<String> {
    if !canonical_decimal(user) || !canonical_decimal(session) {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    digested(manager_id, user, session)
}

/// The socket name of a logind session: the owner uid is a canonical decimal u32, and
/// the session id is the token logind names it by.
pub fn logind(manager_id: &str, user: &str, session: &str) -> io::Result<String> {
    if !canonical_decimal(user) || !plain(session, 64) {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    digested(manager_id, user, session)
}

fn digested(manager_id: &str, user: &str, session: &str) -> io::Result<String> {
    if !plain(manager_id, MANAGER_SOCKET_MAX_IDENTIFIER_BYTES) {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let input = serde_json::to_vec(&[MANAGER_SOCKET_DOMAIN, manager_id, user, session])
        .map_err(io::Error::other)?;
    let digest = Sha256::digest(input);
    let encoded = URL_SAFE_NO_PAD.encode(&digest[..MANAGER_SOCKET_DIGEST_BYTES]);
    Ok(format!(
        "{MANAGER_SOCKET_PREFIX}{encoded}{MANAGER_SOCKET_SUFFIX}"
    ))
}

/// A bounded ASCII identifier that cannot name a path component.
fn plain(value: &str, limit: usize) -> bool {
    !value.is_empty()
        && value.len() <= limit
        && !value.starts_with('.')
        && !value.ends_with('.')
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'-' | b'_'))
}

fn canonical_decimal(value: &str) -> bool {
    value
        .parse::<u32>()
        .is_ok_and(|parsed| parsed.to_string() == value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_vectors_keep_channels_owners_and_sessions_distinct() {
        let mut names = std::collections::HashSet::new();
        for vector in crate::contract::MANAGER_SOCKET_VECTORS {
            let name = darwin(vector.manager_id, vector.user, vector.session).unwrap();
            assert_eq!(name, vector.expected_name);
            assert!(names.insert(name));
        }
        assert!(names.len() >= 4);
    }

    #[test]
    fn native_coordinates_have_one_encoding() {
        for value in ["", "01", "+1", "-1", " 1", "4294967296", "1/2", "ñ"] {
            assert!(darwin("test.manager", value, "1").is_err());
            assert!(darwin("test.manager", "1", value).is_err());
            assert!(logind("test.manager", value, "c1").is_err());
        }
        assert!(darwin("test/manager", "1", "1").is_err());
        assert!(darwin("test.manager", "0", "4294967295").is_ok());
    }

    #[test]
    fn a_logind_session_token_names_one_socket_and_never_a_path() {
        assert_eq!(
            logind("test.manager", "1000", "7").unwrap(),
            darwin("test.manager", "1000", "7").unwrap()
        );
        assert!(logind("test.manager", "1000", "c42").is_ok());
        for session in ["", "..", ".c1", "c1.", "a/b", "c 1", &"c".repeat(65)] {
            assert!(
                logind("test.manager", "1000", session).is_err(),
                "{session}"
            );
        }
    }

    #[test]
    fn two_storage_roots_in_one_session_name_two_sockets() {
        let roots = [root("first"), root("second")];
        let first = crate::session::instance::manager_id(&roots[0]).unwrap();
        let second = crate::session::instance::manager_id(&roots[1]).unwrap();
        for root in &roots {
            std::fs::remove_dir_all(root).unwrap();
        }
        assert_ne!(first, second);
        let a = logind(&first, "1000", "c42").unwrap();
        let b = logind(&second, "1000", "c42").unwrap();
        assert_ne!(a, b);
        assert_eq!(a, logind(&first, "1000", "c42").unwrap());
        assert_ne!(a, logind(&first, "1000", "c43").unwrap());
        // The runtime directory, the name and its terminating NUL fit in `sun_path`.
        assert!("/run/user/4294967295/".len() + a.len() < 108);
    }

    fn root(label: &str) -> std::path::PathBuf {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root = std::env::temp_dir().join(format!(
            "manager-socket-{label}-{}-{nanos}",
            std::process::id()
        ));
        std::fs::create_dir_all(&root).unwrap();
        root
    }
}
