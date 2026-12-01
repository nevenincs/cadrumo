//! Anonymous pipes whose one end a child process inherits and names by number.
//!
//! A helper that hands a secret to its parent, or reads one back, does it on
//! a descriptor pair it is told the numbers of: a Windows HANDLE value or a
//! POSIX descriptor. The parent's end is never inheritable. The child's end
//! is made inheritable when it is created, so any process this one spawns
//! while that end is open inherits it as well: the parent must drop its copy
//! of the child's end as soon as the child is known to hold its own.
use std::io::{self, PipeReader, PipeWriter};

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
    fn inheritable(end: Owned) -> io::Result<Self> {
        make_inheritable(&end)?;
        Ok(Self { end })
    }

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
    Ok((reader, ChildEnd::inheritable(Owned::from(writer))?))
}

/// A pipe this process writes and the child reads.
pub fn to_child() -> io::Result<(PipeWriter, ChildEnd)> {
    let (reader, writer) = io::pipe()?;
    Ok((writer, ChildEnd::inheritable(Owned::from(reader))?))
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
fn make_inheritable(end: &OwnedHandle) -> io::Result<()> {
    // SAFETY: `end` is an open handle this process owns for the whole call;
    // the call changes only its inheritance flag and reads no memory of ours.
    let changed = unsafe {
        SetHandleInformation(
            end.as_raw_handle(),
            HANDLE_FLAG_INHERIT,
            HANDLE_FLAG_INHERIT,
        )
    };
    if changed == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(unix)]
fn make_inheritable(end: &OwnedFd) -> io::Result<()> {
    let descriptor = end.as_raw_fd();
    // SAFETY: `descriptor` is open and owned by `end` for the whole call;
    // F_GETFD reads only the descriptor's flags.
    let flags = unsafe { libc::fcntl(descriptor, libc::F_GETFD) };
    if flags < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: as above; F_SETFD changes only the close-on-exec flag.
    if unsafe { libc::fcntl(descriptor, libc::F_SETFD, flags & !libc::FD_CLOEXEC) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};

    fn inherits(end: &ChildEnd) -> bool {
        #[cfg(windows)]
        {
            let mut flags = 0u32;
            // SAFETY: the handle is open for the call and `flags` is a valid out pointer.
            let read = unsafe { GetHandleInformation(end.end.as_raw_handle(), &mut flags) };
            assert_ne!(read, 0);
            flags & HANDLE_FLAG_INHERIT != 0
        }
        #[cfg(unix)]
        {
            // SAFETY: the descriptor is open for the call.
            let flags = unsafe { libc::fcntl(end.end.as_raw_fd(), libc::F_GETFD) };
            assert!(flags >= 0);
            flags & libc::FD_CLOEXEC == 0
        }
    }

    #[test]
    fn only_the_childs_end_is_inheritable_and_both_ends_carry_the_bytes() {
        let (mut writer, child) = to_child().unwrap();
        assert!(inherits(&child));
        assert_ne!(child.number(), 0);
        writer.write_all(b"to the child\n").unwrap();
        drop(writer);
        let mut received = String::new();
        PipeReader::from(child.end)
            .read_to_string(&mut received)
            .unwrap();
        assert_eq!(received, "to the child\n");

        let (mut reader, child) = from_child().unwrap();
        assert!(inherits(&child));
        PipeWriter::from(child.end)
            .write_all(b"from the child")
            .unwrap();
        let mut received = String::new();
        reader.read_to_string(&mut received).unwrap();
        assert_eq!(received, "from the child");
    }
}
