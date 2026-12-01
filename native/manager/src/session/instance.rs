//! One manager per logon session and storage root: the per-session single-instance lock.
//!
//! The lock name joins the manager's component identifier with the user and the session.
//! The identifier is `{application_id}.manager` from the identity projection scoped to the
//! managed storage root ([`manager_id`]), so supervisors of one root contend for one lock
//! and supervisors of different roots never meet. Neither the image path nor the
//! installation scope enters it, so every installed version and scope of one channel
//! contends for the same lock of a root in a session.
//!
//! - *Windows:* a named mutex in the session's `Local\` namespace, owned by the user with
//!   the only access entry. An object of that name that another account owns, that this
//!   user cannot open fully, or that has another type is refused as
//!   [`io::ErrorKind::PermissionDenied`]. The kernel abandons the mutex when its holder
//!   ends, and the next claim takes it.
//! - *Linux:* `{manager id}.session.{XDG_SESSION_ID}.lock` in the user's private
//!   `XDG_RUNTIME_DIR`, locked with the kernel-released custody lock.
//! - *macOS:* the canonical compact IPC name plus `.lock` in the retained Darwin
//!   transport namespace. Session ownership and IPC share one acquired capability.

use std::io;
use std::path::Path;
use std::time::Duration;

/// The manager component identifier for the storage root at `root`: the session lock
/// and IPC name that every supervisor of that root shares, whether a standalone manager
/// or a desktop hosting the manager core.
pub fn manager_id(root: &Path) -> io::Result<String> {
    cadrumo_application::instance_scope::scoped_to_root(crate::identity::MANAGER_ID, root)
}

/// A held per-session lock. On macOS the IPC listener shares its capability;
/// the lock releases only after the final session/listener owner drops it.
///
/// On Windows the mutex belongs to the thread that claimed it, so the lock is held and
/// released on that thread.
pub struct SessionLock {
    #[cfg(windows)]
    _mutex: super::windows::SessionMutex,
    #[cfg(target_os = "linux")]
    _lock: crate::custody::LocalLock,
    /// The root-scoped identifier the lock was claimed for, which also names the socket.
    #[cfg(target_os = "linux")]
    manager_id: String,
    #[cfg(target_os = "macos")]
    claim: crate::macos::ipc::SessionClaim,
}

#[cfg(target_os = "linux")]
impl SessionLock {
    pub(crate) fn manager_id(&self) -> &str {
        &self.manager_id
    }
}

#[cfg(target_os = "macos")]
impl SessionLock {
    pub(crate) fn macos(&self) -> &crate::macos::ipc::SessionClaim {
        &self.claim
    }
}

const MAXIMUM_IDENTIFIER_BYTES: usize = 128;

/// Refuse a component identifier that is not a plain reverse-DNS name.
fn validated(manager_id: &str) -> io::Result<&str> {
    let valid = !manager_id.is_empty()
        && manager_id.len() <= MAXIMUM_IDENTIFIER_BYTES
        && manager_id
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'-' | b'_'))
        && !manager_id.starts_with('.')
        && !manager_id.ends_with('.');
    if valid {
        Ok(manager_id)
    } else {
        Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "the manager identifier is not a reverse-DNS identifier",
        ))
    }
}

/// The session-local name of the lock for `manager_id`, `user` and `session`.
#[cfg(windows)]
pub fn session_lock_name(manager_id: &str, user: &str, session: &str) -> io::Result<String> {
    Ok(format!(
        "Local\\{}.{user}.session.{session}.lock",
        validated(manager_id)?
    ))
}

/// The file name of the lock for `manager_id` and `session` in the runtime directory.
#[cfg(target_os = "linux")]
pub fn session_lock_name(manager_id: &str, _user: &str, session: &str) -> io::Result<String> {
    Ok(format!("{}.session.{session}.lock", validated(manager_id)?))
}

/// Claim this session's lock for `manager_id`, waiting until `patience` ends.
///
/// `Ok(None)` means another manager in this session holds it.
pub fn claim_session(manager_id: &str, patience: Duration) -> io::Result<Option<SessionLock>> {
    claim_platform(manager_id, patience)
}

/// Claim the lock in a Darwin transport namespace the caller owns beneath `base`, in
/// place of the account's, so a fixture never contends with an installed manager.
#[cfg(all(target_os = "macos", feature = "fixture-test-mode"))]
pub fn claim_session_beneath(
    manager_id: &str,
    patience: Duration,
    base: &Path,
) -> io::Result<Option<SessionLock>> {
    Ok(
        crate::macos::ipc::SessionClaim::acquire_beneath(base, validated(manager_id)?, patience)?
            .map(|claim| SessionLock { claim }),
    )
}

#[cfg(windows)]
fn claim_platform(manager_id: &str, patience: Duration) -> io::Result<Option<SessionLock>> {
    let current = super::ManagerSession::current()?;
    let user = super::windows::User::current()?;
    let name = session_lock_name(manager_id, &user.sid, &current.session)?;
    Ok(super::windows::claim(&name, &user, patience)?.map(|mutex| SessionLock { _mutex: mutex }))
}

/// A wait handle that ends when this session's holder of `manager_id`'s lock
/// releases it or ends, so a waiting manager claims it again only then.
#[cfg(windows)]
pub struct SessionRelease(super::windows::ReleaseWatch);

#[cfg(windows)]
impl SessionRelease {
    pub fn watch(manager_id: &str) -> io::Result<Self> {
        let current = super::ManagerSession::current()?;
        let user = super::windows::User::current()?;
        let name = session_lock_name(manager_id, &user.sid, &current.session)?;
        super::windows::watch_release(&name, &user).map(Self)
    }

    /// Wait on this beside the loop's other handles.
    pub fn handle(&self) -> std::os::windows::io::BorrowedHandle<'_> {
        self.0.handle()
    }

    /// Whether the lock was released since the last call; claim it after a true answer.
    pub fn take(&self) -> bool {
        self.0.take()
    }
}

#[cfg(target_os = "linux")]
fn claim_platform(manager_id: &str, patience: Duration) -> io::Result<Option<SessionLock>> {
    let current = super::ManagerSession::current()?;
    let name = session_lock_name(manager_id, &current.user, &current.session)?;
    Ok(
        super::linux::claim(&name, patience)?.map(|lock| SessionLock {
            _lock: lock,
            manager_id: manager_id.to_owned(),
        }),
    )
}

#[cfg(target_os = "macos")]
fn claim_platform(manager_id: &str, patience: Duration) -> io::Result<Option<SessionLock>> {
    Ok(
        crate::macos::ipc::SessionClaim::acquire(validated(manager_id)?, patience)?
            .map(|claim| SessionLock { claim }),
    )
}

#[cfg(not(any(windows, target_os = "linux", target_os = "macos")))]
fn claim_platform(manager_id: &str, _patience: Duration) -> io::Result<Option<SessionLock>> {
    validated(manager_id)?;
    Err(io::ErrorKind::Unsupported.into())
}

#[cfg(all(test, windows))]
mod tests {
    use super::super::windows::squat::{Kind, squat};
    use super::super::windows::{User, claim};
    use super::*;
    use std::sync::mpsc;
    use std::time::{SystemTime, UNIX_EPOCH};

    /// A manager identifier no real installation uses, unique to one test.
    fn manager_id(label: &str) -> String {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        format!(
            "test.cadrumo.{label}-{}-{nanos}.manager",
            std::process::id()
        )
    }

    #[test]
    fn the_name_is_session_local_and_derives_from_identity_user_and_session() {
        let name =
            session_lock_name("md.neve.cadrumo.manager", "S-1-5-21-1-2-3-1001", "2").expect("name");
        assert_eq!(
            name,
            "Local\\md.neve.cadrumo.manager.S-1-5-21-1-2-3-1001.session.2.lock"
        );
        let preview = session_lock_name(
            "md.neve.cadrumo.preview.manager",
            "S-1-5-21-1-2-3-1001",
            "2",
        )
        .expect("name");
        assert_ne!(name, preview);
        assert_ne!(
            name,
            session_lock_name("md.neve.cadrumo.manager", "S-1-5-21-1-2-3-1001", "3").expect("name")
        );
        for invalid in ["", ".md", "md.", "md\\neve", "md neve", "Global\\md"] {
            assert!(
                session_lock_name(invalid, "S-1", "1").is_err(),
                "{invalid:?}"
            );
        }
    }

    #[test]
    fn the_production_name_uses_the_projected_manager_identifier() {
        let name = session_lock_name(crate::identity::MANAGER_ID, "S-1", "1").expect("name");
        assert!(name.starts_with(&format!("Local\\{}.", crate::identity::MANAGER_ID)));
    }

    #[test]
    fn one_holder_per_session_and_release_passes_it_on() {
        let manager = manager_id("holder");
        let (held, holding) = mpsc::channel();
        let (release, released) = mpsc::channel::<()>();
        let holder_id = manager.clone();
        let holder = std::thread::spawn(move || {
            let lock = claim_session(&holder_id, Duration::ZERO)
                .expect("claim")
                .expect("free");
            held.send(()).expect("report");
            released.recv().expect("release");
            drop(lock);
        });
        holding.recv().expect("held");
        assert!(
            claim_session(&manager, Duration::from_millis(80))
                .expect("claim")
                .is_none()
        );
        release.send(()).expect("release");
        holder.join().expect("holder");
        let lock = claim_session(&manager, Duration::from_secs(2)).expect("claim");
        assert!(lock.is_some());
    }

    #[test]
    fn a_waiting_claim_is_woken_when_the_holder_releases() {
        let manager = manager_id("waiting");
        let (held, holding) = mpsc::channel();
        let holder_id = manager.clone();
        let holder = std::thread::spawn(move || {
            let lock = claim_session(&holder_id, Duration::ZERO)
                .expect("claim")
                .expect("free");
            held.send(()).expect("report");
            std::thread::sleep(Duration::from_millis(50));
            drop(lock);
        });
        holding.recv().expect("held");
        let lock = claim_session(&manager, Duration::from_secs(5))
            .expect("claim")
            .expect("released while waiting");
        holder.join().expect("holder");
        drop(lock);
    }

    #[test]
    #[ignore = "manual native timing benchmark; shared-host wall time is not a gate"]
    fn session_lock_handoff_benchmark() {
        let mut delays = Vec::new();
        for _ in 0..20 {
            let manager = manager_id("timing");
            let (held, holding) = mpsc::channel();
            let (released, release_time) = mpsc::channel();
            let holder_id = manager.clone();
            let holder = std::thread::spawn(move || {
                let lock = claim_session(&holder_id, Duration::ZERO)
                    .expect("claim")
                    .expect("free");
                held.send(()).expect("report");
                std::thread::sleep(Duration::from_millis(5));
                let at = std::time::Instant::now();
                drop(lock);
                released.send(at).expect("release time");
            });
            holding.recv().expect("held");
            let lock = claim_session(&manager, Duration::from_secs(5))
                .expect("claim")
                .expect("released");
            let acquired = std::time::Instant::now();
            delays.push(acquired.duration_since(release_time.recv().expect("release time")));
            holder.join().expect("holder");
            drop(lock);
        }
        delays.sort();
        eprintln!(
            "session_lock_handoff samples={} median_ms={:.3} max_ms={:.3}",
            delays.len(),
            (delays[9].as_secs_f64() + delays[10].as_secs_f64()) * 500.0,
            delays[19].as_secs_f64() * 1000.0,
        );
    }

    #[test]
    fn the_holding_thread_cannot_claim_again() {
        let manager = manager_id("again");
        let _lock = claim_session(&manager, Duration::ZERO)
            .expect("claim")
            .expect("free");
        let error = claim_session(&manager, Duration::ZERO)
            .err()
            .expect("refused");
        assert_eq!(error.kind(), io::ErrorKind::AlreadyExists);
    }

    #[test]
    fn a_squatted_name_is_refused_as_foreign() {
        let user = User::current().expect("user");
        let session = super::super::ManagerSession::current()
            .expect("session")
            .session;
        // Only SYNCHRONIZE for this user: the claim cannot open it fully.
        let access = session_lock_name(&manager_id("access"), &user.sid, &session).expect("name");
        let _squatter = squat(
            Kind::Mutex,
            &access,
            &format!("D:P(A;;0x00100000;;;{})", user.sid),
        );
        let error = claim(&access, &user, Duration::ZERO)
            .err()
            .expect("refused");
        assert_eq!(error.kind(), io::ErrorKind::PermissionDenied, "{error}");
        // An object of another type under the lock name is refused too.
        let typed = session_lock_name(&manager_id("type"), &user.sid, &session).expect("name");
        let _squatter = squat(Kind::Event, &typed, &format!("D:P(A;;GA;;;{})", user.sid));
        let error = claim(&typed, &user, Duration::ZERO).err().expect("refused");
        assert_eq!(error.kind(), io::ErrorKind::PermissionDenied, "{error}");
    }
}
