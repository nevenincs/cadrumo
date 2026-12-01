//! Native logind identity; environment session names never grant admission.
//!
//! The facts are read while the process is held by its pidfd and decided by
//! [`crate::session_binding::bind`], the rule the runtime applies too.
#![allow(unsafe_code)]

use super::process::Process;
use crate::session_binding::{self, Facts, Refusal, ScopeLookup, SessionFacts};
use std::{
    ffi::{CStr, CString, c_char, c_int, c_void},
    io,
    os::fd::AsRawFd,
};

type PidText = unsafe extern "C" fn(c_int, *mut *mut c_char) -> c_int;
type PidOwner = unsafe extern "C" fn(c_int, *mut u32) -> c_int;
type SessionText = unsafe extern "C" fn(*const c_char, *mut *mut c_char) -> c_int;
type SessionFlag = unsafe extern "C" fn(*const c_char) -> c_int;
type SessionOwner = unsafe extern "C" fn(*const c_char, *mut u32) -> c_int;
type UidSessions = unsafe extern "C" fn(u32, c_int, *mut *mut *mut c_char) -> c_int;

const BOOT_ID: &str = "/proc/sys/kernel/random/boot_id";

struct Library(*mut c_void);
impl Drop for Library {
    fn drop(&mut self) {
        // SAFETY: this handle came from dlopen and remains uniquely owned.
        unsafe {
            libc::dlclose(self.0);
        }
    }
}

pub struct Login {
    _library: Library,
    pid_session: PidText,
    pid_owner: PidOwner,
    pid_unit: PidText,
    pid_user_unit: PidText,
    uid_sessions: UidSessions,
    session_uid: SessionOwner,
    session_type: SessionText,
    session_class: SessionText,
    session_state: SessionText,
    session_active: SessionFlag,
    session_remote: SessionFlag,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Session {
    pub id: String,
    pub uid: u32,
    pub active: bool,
    pub closing: bool,
}

impl Login {
    pub fn open() -> io::Result<Self> {
        // SAFETY: constant C string; RTLD_NOW resolves all required dependencies now.
        let handle = unsafe {
            libc::dlopen(
                c"libsystemd.so.0".as_ptr(),
                libc::RTLD_NOW | libc::RTLD_LOCAL,
            )
        };
        if handle.is_null() {
            return Err(io::ErrorKind::Unsupported.into());
        }
        let library = Library(handle);
        let symbol = |name: &CStr| -> io::Result<*mut c_void> {
            // SAFETY: the loaded library remains live and name is terminated.
            let value = unsafe { libc::dlsym(handle, name.as_ptr()) };
            if value.is_null() {
                Err(io::ErrorKind::Unsupported.into())
            } else {
                Ok(value)
            }
        };
        // SAFETY: each symbol has the exact signature documented by sd-login.h;
        // _library keeps the code mapped until all function pointers are discarded.
        unsafe {
            Ok(Self {
                pid_session: std::mem::transmute::<*mut c_void, PidText>(symbol(
                    c"sd_pidfd_get_session",
                )?),
                pid_owner: std::mem::transmute::<*mut c_void, PidOwner>(symbol(
                    c"sd_pidfd_get_owner_uid",
                )?),
                pid_unit: std::mem::transmute::<*mut c_void, PidText>(symbol(
                    c"sd_pidfd_get_unit",
                )?),
                pid_user_unit: std::mem::transmute::<*mut c_void, PidText>(symbol(
                    c"sd_pidfd_get_user_unit",
                )?),
                uid_sessions: std::mem::transmute::<*mut c_void, UidSessions>(symbol(
                    c"sd_uid_get_sessions",
                )?),
                session_uid: std::mem::transmute::<*mut c_void, SessionOwner>(symbol(
                    c"sd_session_get_uid",
                )?),
                session_type: std::mem::transmute::<*mut c_void, SessionText>(symbol(
                    c"sd_session_get_type",
                )?),
                session_class: std::mem::transmute::<*mut c_void, SessionText>(symbol(
                    c"sd_session_get_class",
                )?),
                session_state: std::mem::transmute::<*mut c_void, SessionText>(symbol(
                    c"sd_session_get_state",
                )?),
                session_active: std::mem::transmute::<*mut c_void, SessionFlag>(symbol(
                    c"sd_session_is_active",
                )?),
                session_remote: std::mem::transmute::<*mut c_void, SessionFlag>(symbol(
                    c"sd_session_is_remote",
                )?),
                _library: library,
            })
        }
    }

    pub fn session(&self, process: &Process) -> io::Result<Session> {
        process.require_alive()?;
        let identity = process.identity()?;
        if identity.privileged || identity.uid != crate::custody::effective_uid() {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        let (id, uid) = self.binding(process)?;
        let session = CString::new(id.as_str()).map_err(|_| io::ErrorKind::InvalidData)?;
        let kind = text(|out| {
            // SAFETY: session and writable out pointers remain valid for this call.
            unsafe { (self.session_type)(session.as_ptr(), out) }
        })?;
        let class = text(|out| {
            // SAFETY: session and writable out pointers remain valid for this call.
            unsafe { (self.session_class)(session.as_ptr(), out) }
        })?;
        let state = text(|out| {
            // SAFETY: session and writable out pointers remain valid for this call.
            unsafe { (self.session_state)(session.as_ptr(), out) }
        })?;
        // SAFETY: session is a valid terminated string retained across these calls.
        let remote = unsafe { (self.session_remote)(session.as_ptr()) };
        // SAFETY: same retained session string.
        let active = unsafe { (self.session_active)(session.as_ptr()) };
        if !matches!(kind.as_str(), "x11" | "wayland")
            || class != "user"
            || remote != 0
            || active < 0
            || !matches!(state.as_str(), "active" | "online" | "closing")
            || uid != identity.uid
        {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        // Revalidated through the held pidfd: the same facts must reach the same session.
        if self.binding(process)? != (id.clone(), uid) {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        process.require_alive()?;
        Ok(Session {
            id,
            uid,
            active: active > 0 && state == "active",
            closing: state == "closing",
        })
    }

    /// The session the held process is bound to under the shared rule.
    ///
    /// A refusal is an error of kind `PermissionDenied` whose inner error is the
    /// [`Refusal`], so a caller can say why.
    fn binding(&self, process: &Process) -> io::Result<(String, u32)> {
        let facts = self.facts(process, crate::custody::effective_uid())?;
        let binding = session_binding::bind(&facts).map_err(refused)?;
        valid_session_id(&binding.session)?;
        Ok((binding.session, facts.owner_uid))
    }

    fn facts(&self, process: &Process, expected_uid: u32) -> io::Result<Facts> {
        let descriptor = process.descriptor().as_raw_fd();
        let boot_before = boot_id().unwrap_or_default();
        let mut owner_uid = u32::MAX;
        // SAFETY: pidfd remains owned and uid is a writable u32.
        check(unsafe { (self.pid_owner)(descriptor, &mut owner_uid) })
            .map_err(|_| refused(Refusal::LookupFailed))?;
        if owner_uid == u32::MAX {
            return Err(refused(Refusal::LookupFailed));
        }
        let scope = match text(|out| {
            // SAFETY: pidfd stays owned; out is writable for the library allocation.
            unsafe { (self.pid_session)(descriptor, out) }
        }) {
            Ok(id) => ScopeLookup::Session(id),
            Err(error) if error.raw_os_error() == Some(libc::ENODATA) => ScopeLookup::NoSession,
            Err(_) => ScopeLookup::Failed,
        };
        let (system_unit, user_unit, sessions) = if scope == ScopeLookup::NoSession {
            let system_unit = text(|out| {
                // SAFETY: pidfd stays owned; out is writable for the library allocation.
                unsafe { (self.pid_unit)(descriptor, out) }
            })
            .ok();
            let user_unit = text(|out| {
                // SAFETY: pidfd stays owned; out is writable for the library allocation.
                unsafe { (self.pid_user_unit)(descriptor, out) }
            })
            .ok();
            (system_unit, user_unit, self.sessions_of(owner_uid).ok())
        } else {
            (None, None, None)
        };
        // A pidfd names one process incarnation; facts of an ended one are not its facts.
        process.require_alive()?;
        Ok(Facts {
            expected_uid,
            owner_uid,
            scope,
            system_unit,
            user_unit,
            sessions,
            boot_before,
            boot_after: boot_id().unwrap_or_default(),
        })
    }

    /// Every session logind lists for `uid`, or an error when any cannot be read.
    fn sessions_of(&self, uid: u32) -> io::Result<Vec<SessionFacts>> {
        let mut list: *mut *mut c_char = std::ptr::null_mut();
        // SAFETY: list is writable; logind allocates a NULL-terminated array of strings.
        let count = unsafe { (self.uid_sessions)(uid, 0, &mut list) };
        let names = take_strings(list);
        check(count)?;
        let names = names?;
        if names.len() != usize::try_from(count).map_err(|_| io::ErrorKind::InvalidData)? {
            return Err(io::ErrorKind::InvalidData.into());
        }
        names.into_iter().map(|id| self.session_facts(id)).collect()
    }

    fn session_facts(&self, id: String) -> io::Result<SessionFacts> {
        valid_session_id(&id)?;
        let session = CString::new(id.as_str()).map_err(|_| io::ErrorKind::InvalidData)?;
        let mut uid = u32::MAX;
        // SAFETY: session is terminated and uid is a writable u32.
        check(unsafe { (self.session_uid)(session.as_ptr(), &mut uid) })?;
        let class = text(|out| {
            // SAFETY: session and writable out pointers remain valid for this call.
            unsafe { (self.session_class)(session.as_ptr(), out) }
        })?;
        let kind = text(|out| {
            // SAFETY: session and writable out pointers remain valid for this call.
            unsafe { (self.session_type)(session.as_ptr(), out) }
        })?;
        let state = text(|out| {
            // SAFETY: session and writable out pointers remain valid for this call.
            unsafe { (self.session_state)(session.as_ptr(), out) }
        })?;
        // SAFETY: session is a valid terminated string retained across this call.
        let remote = unsafe { (self.session_remote)(session.as_ptr()) };
        check(remote)?;
        Ok(SessionFacts {
            id,
            uid,
            class,
            kind,
            remote: remote != 0,
            state,
        })
    }
}

/// Why a process cannot be bound to a login session, when the shared rule refused it.
pub fn refusal(error: &io::Error) -> Option<Refusal> {
    error
        .get_ref()
        .and_then(|inner| inner.downcast_ref::<Refusal>())
        .copied()
}

fn refused(refusal: Refusal) -> io::Error {
    io::Error::new(io::ErrorKind::PermissionDenied, refusal)
}

fn valid_session_id(id: &str) -> io::Result<()> {
    if id.is_empty()
        || id.len() > 64
        || !id
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"_-".contains(&byte))
    {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(())
}

fn boot_id() -> io::Result<String> {
    let value = std::fs::read_to_string(BOOT_ID)?;
    let value = value.strip_suffix('\n').ok_or(io::ErrorKind::InvalidData)?;
    if value.len() != 36
        || !value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() || byte == b'-')
    {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(value.to_owned())
}

/// Take ownership of a NULL-terminated array of allocated strings and release it.
fn take_strings(list: *mut *mut c_char) -> io::Result<Vec<String>> {
    if list.is_null() {
        return Ok(Vec::new());
    }
    let mut names = Vec::new();
    let mut valid = true;
    let mut index = 0;
    loop {
        // SAFETY: logind terminates the array with NULL; index stays within it.
        let entry = unsafe { *list.add(index) };
        if entry.is_null() {
            break;
        }
        // SAFETY: each entry is a terminated string allocated by logind.
        match unsafe { CStr::from_ptr(entry) }.to_str() {
            Ok(name) => names.push(name.to_owned()),
            Err(_) => valid = false,
        }
        // SAFETY: each entry is released once with libc free and not read again.
        unsafe {
            libc::free(entry.cast());
        }
        index += 1;
    }
    // SAFETY: the array itself is released once with libc free and not read again.
    unsafe {
        libc::free(list.cast());
    }
    if valid {
        Ok(names)
    } else {
        Err(io::ErrorKind::InvalidData.into())
    }
}

fn check(result: c_int) -> io::Result<()> {
    if result < 0 {
        Err(io::Error::from_raw_os_error(-result))
    } else {
        Ok(())
    }
}

fn text(call: impl FnOnce(*mut *mut c_char) -> c_int) -> io::Result<String> {
    let mut output = std::ptr::null_mut();
    let result = call(&mut output);
    if output.is_null() {
        check(result)?;
        return Err(io::ErrorKind::InvalidData.into());
    }
    // SAFETY: sd-login allocates a terminated string with malloc on successful output.
    let value = unsafe { CStr::from_ptr(output) }
        .to_str()
        .map(str::to_owned)
        .map_err(|_| io::ErrorKind::InvalidData);
    // SAFETY: sd-login's allocated result is released once with libc free.
    unsafe {
        libc::free(output.cast());
    }
    check(result)?;
    value.map_err(Into::into)
}
