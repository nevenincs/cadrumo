//! Anonymous pipes whose one end a child process inherits and names by number.
//!
//! A helper that hands a secret to its parent, or reads one back, does it on
//! a descriptor pair it is told the numbers of: a Windows HANDLE value or a
//! POSIX descriptor. No end is ever inheritable in this process at large, so
//! no other process this one starts can receive one:
//!
//! - On POSIX the child's ends stay close-on-exec here; the flag is cleared
//!   only in the forked child, between fork and exec.
//! - On Windows the child's ends are inheritable only while the one creation
//!   that passes them runs, inside the caller's process-creation lock, which
//!   every other creation of this process also takes. The flag is cleared
//!   again before the lock is released.
//!
//! This process's copies of the child's ends close as soon as that creation
//! has returned.
use std::{
    io::{self, PipeReader, PipeWriter},
    process::Command,
};

#[cfg(windows)]
use std::os::windows::io::{AsRawHandle, OwnedHandle};

#[cfg(unix)]
use std::os::fd::{AsRawFd, OwnedFd};

#[cfg(windows)]
type Owned = OwnedHandle;
#[cfg(unix)]
type Owned = OwnedFd;

/// The end of a pipe a child inherits. Dropping it closes this process's copy.
#[derive(Debug)]
pub struct ChildEnd {
    end: Owned,
}

impl ChildEnd {
    /// The number the child names this end by: its HANDLE value on Windows,
    /// its descriptor number elsewhere. The child holds the same value.
    pub fn number(&self) -> u64 {
        #[cfg(windows)]
        {
            self.end.as_raw_handle() as usize as u64
        }
        #[cfg(unix)]
        {
            // A descriptor that std opened is never negative.
            u64::try_from(self.end.as_raw_fd()).unwrap_or_default()
        }
    }
}

/// A pipe the child writes and this process reads.
pub fn from_child() -> io::Result<(PipeReader, ChildEnd)> {
    let (reader, writer) = io::pipe()?;
    Ok((
        reader,
        ChildEnd {
            end: Owned::from(writer),
        },
    ))
}

/// A pipe this process writes and the child reads.
pub fn to_child() -> io::Result<(PipeWriter, ChildEnd)> {
    let (reader, writer) = io::pipe()?;
    Ok((
        writer,
        ChildEnd {
            end: Owned::from(reader),
        },
    ))
}

/// The ends one command's process inherits, and that nothing else does.
#[derive(Debug)]
pub struct Inheritance {
    ends: Vec<ChildEnd>,
}

impl Inheritance {
    /// Bind `ends` to `command`: the process it creates inherits them.
    pub fn new(command: &mut Command, ends: Vec<ChildEnd>) -> Self {
        #[cfg(unix)]
        inherit_after_fork(command, &ends);
        #[cfg(windows)]
        let _ = command;
        Self { ends }
    }

    /// Create the process with `create`, then close this process's copies of
    /// the ends, whether or not it was created.
    ///
    /// Call it only inside the process-creation lock that every creation of
    /// this process takes: on Windows the ends are inheritable for exactly as
    /// long as `create` runs, and a creation outside the lock could inherit
    /// them.
    pub fn create<T>(self, create: impl FnOnce() -> T) -> io::Result<T> {
        #[cfg(windows)]
        {
            let marked = self
                .ends
                .iter()
                .try_for_each(|end| set_inherit(&end.end, true));
            let created = marked.map(|()| create());
            let cleared = self
                .ends
                .iter()
                .try_for_each(|end| set_inherit(&end.end, false));
            drop(self);
            let created = created?;
            cleared?;
            Ok(created)
        }
        #[cfg(unix)]
        {
            let created = create();
            drop(self.ends);
            Ok(created)
        }
    }
}

#[cfg(unix)]
fn inherit_after_fork(command: &mut Command, ends: &[ChildEnd]) {
    use std::os::unix::process::CommandExt;
    let descriptors: Vec<i32> = ends.iter().map(|end| end.end.as_raw_fd()).collect();
    let clear = move || -> io::Result<()> {
        for &descriptor in &descriptors {
            // SAFETY: this runs in the forked child before exec, where only
            // async-signal-safe calls are allowed. fcntl is one and allocates
            // nothing. `descriptor` is open in the child, because the parent
            // holds it open until the creation returns. Clearing FD_CLOEXEC
            // changes only the child's copy of the flag.
            if unsafe { libc::fcntl(descriptor, libc::F_SETFD, 0) } < 0 {
                return Err(io::Error::last_os_error());
            }
        }
        Ok(())
    };
    // SAFETY: the hook only calls fcntl on descriptors it captured by value,
    // which is async-signal-safe, and touches no lock or allocation of the
    // parent.
    unsafe {
        command.pre_exec(clear);
    }
}

#[cfg(windows)]
const HANDLE_FLAG_INHERIT: u32 = 0x0000_0001;

#[cfg(windows)]
#[link(name = "kernel32")]
unsafe extern "system" {
    fn SetHandleInformation(handle: *mut std::ffi::c_void, mask: u32, flags: u32) -> i32;
    #[cfg(test)]
    fn GetHandleInformation(handle: *mut std::ffi::c_void, flags: *mut u32) -> i32;
}

#[cfg(windows)]
fn set_inherit(end: &OwnedHandle, inherit: bool) -> io::Result<()> {
    let flags = if inherit { HANDLE_FLAG_INHERIT } else { 0 };
    // SAFETY: `end` is an open handle this process owns for the whole call;
    // the call changes only its inheritance flag and reads no memory of ours.
    let changed = unsafe { SetHandleInformation(end.as_raw_handle(), HANDLE_FLAG_INHERIT, flags) };
    if changed == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};

    /// Whether the end numbered `number`, open in this process, is inheritable here.
    fn inherits(number: u64) -> bool {
        #[cfg(windows)]
        {
            let mut flags = 0u32;
            // SAFETY: the caller holds the handle open for the call and
            // `flags` is a valid out pointer.
            let read = unsafe {
                GetHandleInformation(number as usize as *mut std::ffi::c_void, &mut flags)
            };
            assert_ne!(read, 0);
            flags & HANDLE_FLAG_INHERIT != 0
        }
        #[cfg(unix)]
        {
            // SAFETY: the caller holds the descriptor open for the call.
            let flags = unsafe { libc::fcntl(number as i32, libc::F_GETFD) };
            assert!(flags >= 0);
            flags & libc::FD_CLOEXEC == 0
        }
    }

    #[test]
    fn no_end_is_inheritable_outside_its_creation_and_both_ends_carry_the_bytes() {
        let (mut writer, child) = to_child().unwrap();
        assert!(!inherits(child.number()));
        assert_ne!(child.number(), 0);
        writer.write_all(b"to the child\n").unwrap();
        drop(writer);
        let mut received = String::new();
        PipeReader::from(child.end)
            .read_to_string(&mut received)
            .unwrap();
        assert_eq!(received, "to the child\n");

        let (mut reader, child) = from_child().unwrap();
        assert!(!inherits(child.number()));
        PipeWriter::from(child.end)
            .write_all(b"from the child")
            .unwrap();
        let mut received = String::new();
        reader.read_to_string(&mut received).unwrap();
        assert_eq!(received, "from the child");
    }

    #[test]
    fn an_end_is_inheritable_only_while_its_creation_runs_and_then_closes() {
        let (mut reader, child) = from_child().unwrap();
        let number = child.number();
        let mut command = Command::new("unused");
        let during = Inheritance::new(&mut command, vec![child])
            .create(|| inherits(number))
            .unwrap();
        // On POSIX the flag is cleared only in the forked child, never here.
        assert_eq!(during, cfg!(windows));
        // This process's copy of the write end is closed, so the reader ends.
        let mut received = Vec::new();
        reader.read_to_end(&mut received).unwrap();
        assert!(received.is_empty());
    }
}
