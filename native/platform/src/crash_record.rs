//! A last record of a crash, written synchronously and directly to a file in the log
//! directory, so a process that ends abruptly still leaves a trace.
//!
//! The regular diagnostic log is queued and batched by a writer thread, which an abort or
//! an unhandled exception ends before it drains. This record bypasses the queue: the file
//! is opened once when the log directory is known and every crash record is one direct
//! write to it. On Windows an unhandled-exception filter writes a record from a fixed
//! stack buffer, without allocating, for faults that never reach the panic hook.
//!
//! A record carries the exception code, the faulting module's file name and the offset
//! within it, the thread and process numbers and the time; never a path, a payload or
//! memory contents.

use std::{
    fmt::{self, Write as _},
    fs::{self, File, OpenOptions},
    io::{self, Write as _},
    mem::ManuallyDrop,
    path::{Path, PathBuf},
    sync::{
        Mutex, PoisonError,
        atomic::{AtomicUsize, Ordering},
    },
    time::{SystemTime, UNIX_EPOCH},
};

/// The file of crash records, beside the regular logs.
pub const FILE_NAME: &str = "cadrumo-crash.jsonl";

/// A larger file is moved aside to `<name>.1`, replacing an earlier one, when armed.
const LIMIT: u64 = 256 * 1024;

/// The open record file as a raw handle or descriptor plus one; zero when none is open.
static TARGET: AtomicUsize = AtomicUsize::new(0);
static ARMED: Mutex<Option<PathBuf>> = Mutex::new(None);

/// Opens the record file in `directory`, the process's log directory, for every later
/// crash record. Arming the same directory again changes nothing; arming another moves
/// later records there.
pub fn arm(directory: &Path) -> io::Result<()> {
    let mut armed = ARMED.lock().unwrap_or_else(PoisonError::into_inner);
    if armed.as_deref() == Some(directory) {
        return Ok(());
    }
    fs::create_dir_all(directory)?;
    let path = directory.join(FILE_NAME);
    if fs::metadata(&path).is_ok_and(|metadata| metadata.len() > LIMIT) {
        let mut backup = path.as_os_str().to_owned();
        backup.push(".1");
        fs::rename(&path, backup)?;
    }
    let file = open(&path)?;
    // An earlier file stays open for the life of the process: a crash on another thread
    // may be writing through it, and a closed handle's number can be reused by another file.
    TARGET.swap(into_word(file), Ordering::AcqRel);
    *armed = Some(directory.to_owned());
    Ok(())
}

/// Appends `record` to the armed file with one direct write. False when nothing is
/// armed or the write failed. Allocates nothing.
pub fn write(record: &[u8]) -> bool {
    let word = TARGET.load(Ordering::Acquire);
    if word == 0 {
        return false;
    }
    // SAFETY: a nonzero word is a file opened by `arm` that is never closed.
    let mut file = ManuallyDrop::new(unsafe { from_word(word) });
    file.write_all(record).is_ok()
}

fn open(path: &Path) -> io::Result<File> {
    let mut options = OpenOptions::new();
    options.create(true).append(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    options.open(path)
}

#[cfg(windows)]
fn into_word(file: File) -> usize {
    use std::os::windows::io::IntoRawHandle;
    file.into_raw_handle() as usize + 1
}
#[cfg(windows)]
unsafe fn from_word(word: usize) -> File {
    use std::os::windows::io::FromRawHandle;
    // SAFETY: the caller passes a word made by `into_word` from a handle still open.
    unsafe { File::from_raw_handle((word - 1) as std::os::windows::io::RawHandle) }
}
#[cfg(unix)]
fn into_word(file: File) -> usize {
    use std::os::fd::IntoRawFd;
    usize::try_from(file.into_raw_fd()).unwrap_or(usize::MAX - 1) + 1
}
#[cfg(unix)]
unsafe fn from_word(word: usize) -> File {
    use std::os::fd::FromRawFd;
    // SAFETY: the caller passes a word made by `into_word` from a descriptor still open.
    unsafe { File::from_raw_fd(i32::try_from(word - 1).unwrap_or(-1)) }
}

/// The milliseconds since the Unix epoch, zero for a clock set before it.
pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |elapsed| {
            u64::try_from(elapsed.as_millis()).unwrap_or(u64::MAX)
        })
}

/// A record line built in a fixed buffer. Text that does not fit is cut off; the line
/// always ends in a newline.
pub struct Line {
    bytes: [u8; 512],
    len: usize,
}

impl Default for Line {
    fn default() -> Self {
        Self {
            bytes: [0; 512],
            len: 0,
        }
    }
}

impl Line {
    /// The finished line, closed with a newline.
    pub fn finish(&mut self) -> &[u8] {
        let end = self.len.min(self.bytes.len() - 1);
        self.bytes[end] = b'\n';
        &self.bytes[..=end]
    }
}

impl fmt::Write for Line {
    fn write_str(&mut self, text: &str) -> fmt::Result {
        // One byte stays free for the closing newline.
        let room = self.bytes.len() - 1 - self.len;
        let taken = text.len().min(room);
        self.bytes[self.len..self.len + taken].copy_from_slice(&text.as_bytes()[..taken]);
        self.len += taken;
        if taken < text.len() {
            Err(fmt::Error)
        } else {
            Ok(())
        }
    }
}

/// An unhandled exception, as recorded.
pub struct ExceptionFact<'a> {
    pub code: u32,
    /// The faulting module's path as the system reports it; only its file name is kept.
    pub module: &'a [u16],
    pub offset: usize,
    pub thread: u32,
    pub process: u32,
    pub timestamp_ms: u64,
}

/// Writes `fact` as one JSON record into `line`.
pub fn exception_line(line: &mut Line, fact: &ExceptionFact<'_>) {
    let _ = write!(
        line,
        "{{\"schema\":1,\"event\":\"unhandled_exception\",\"pid\":{},\"threadId\":{},\
         \"timestampMs\":{},\"code\":\"0x{:08X}\",\"module\":\"",
        fact.process, fact.thread, fact.timestamp_ms, fact.code
    );
    let start = fact
        .module
        .iter()
        .rposition(|unit| *unit == u16::from(b'\\') || *unit == u16::from(b'/'))
        .map_or(0, |index| index + 1);
    for unit in fact.module[start..].iter().take(64) {
        let character = u8::try_from(*unit)
            .ok()
            .filter(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'-' | b'_'))
            .map_or('_', char::from);
        let _ = line.write_char(character);
    }
    let _ = write!(line, "\",\"offset\":\"0x{:X}\"}}", fact.offset);
}

#[cfg(windows)]
mod exception {
    use super::{ExceptionFact, Line, exception_line, now_ms, write};
    use std::{
        ffi::c_void,
        sync::{
            OnceLock,
            atomic::{AtomicBool, Ordering},
        },
    };

    #[repr(C)]
    struct ExceptionRecord {
        code: u32,
        flags: u32,
        record: *mut ExceptionRecord,
        address: *mut c_void,
        parameters: u32,
        information: [usize; 15],
    }
    #[repr(C)]
    struct ExceptionPointers {
        record: *mut ExceptionRecord,
        context: *mut c_void,
    }
    type Filter = Option<unsafe extern "system" fn(*const ExceptionPointers) -> i32>;

    const EXCEPTION_CONTINUE_SEARCH: i32 = 0;
    const FROM_ADDRESS: u32 = 0x4;
    const UNCHANGED_REFCOUNT: u32 = 0x2;

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn SetUnhandledExceptionFilter(filter: Filter) -> Filter;
        fn GetModuleHandleExW(flags: u32, name: *const u16, module: *mut *mut c_void) -> i32;
        fn GetModuleFileNameW(module: *mut c_void, name: *mut u16, size: u32) -> u32;
        fn GetCurrentThreadId() -> u32;
    }

    static PREVIOUS: OnceLock<Filter> = OnceLock::new();
    static ENTERED: AtomicBool = AtomicBool::new(false);

    /// Installs the filter once per process, keeping any earlier filter to call after it.
    pub fn install() {
        if PREVIOUS.get().is_some() {
            return;
        }
        // SAFETY: `filter` matches the system's filter signature for the process's life.
        let previous = unsafe { SetUnhandledExceptionFilter(Some(filter)) };
        let _ = PREVIOUS.set(previous);
    }

    /// Runs on the faulting thread with little stack left after an overflow: everything
    /// here lives in fixed buffers and nothing is allocated.
    unsafe extern "system" fn filter(pointers: *const ExceptionPointers) -> i32 {
        if !ENTERED.swap(true, Ordering::AcqRel) {
            // SAFETY: the system passes the exception's pointers, valid during the call.
            let (code, address) = unsafe { pointers.as_ref().and_then(|p| p.record.as_ref()) }
                .map_or((0, 0), |record| (record.code, record.address as usize));
            let mut name = [0_u16; 260];
            let mut module: *mut c_void = std::ptr::null_mut();
            // SAFETY: an address lookup that leaves the module's reference count alone,
            // into a live handle slot.
            let found = unsafe {
                GetModuleHandleExW(
                    FROM_ADDRESS | UNCHANGED_REFCOUNT,
                    address as *const u16,
                    &mut module,
                )
            } != 0;
            let (base, length) = if found {
                // SAFETY: `name` is a live buffer of the length passed.
                let length =
                    unsafe { GetModuleFileNameW(module, name.as_mut_ptr(), name.len() as u32) };
                (module as usize, (length as usize).min(name.len()))
            } else {
                (0, 0)
            };
            let mut line = Line::default();
            exception_line(
                &mut line,
                &ExceptionFact {
                    code,
                    module: &name[..length],
                    offset: address.wrapping_sub(base),
                    // SAFETY: reads the calling thread's number, taking no pointers.
                    thread: unsafe { GetCurrentThreadId() },
                    process: std::process::id(),
                    timestamp_ms: now_ms(),
                },
            );
            write(line.finish());
        }
        match PREVIOUS.get().copied().flatten() {
            // SAFETY: the earlier filter receives the pointers the system passed.
            Some(previous) => unsafe { previous(pointers) },
            None => EXCEPTION_CONTINUE_SEARCH,
        }
    }
}

/// Records the first unhandled exception of this process in the armed file, then lets the
/// system continue as before: an earlier filter, then Windows error reporting.
#[cfg(windows)]
pub fn install_exception_filter() {
    exception::install();
}

#[cfg(test)]
mod tests {
    use super::*;

    fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().collect()
    }

    #[test]
    fn an_exception_record_keeps_only_the_module_file_name() {
        let module = wide(r"C:\Users\someone\AppData\Local\Programs\Cadrumo\cadrumo.exe");
        let mut line = Line::default();
        exception_line(
            &mut line,
            &ExceptionFact {
                code: 0xC000_0005,
                module: &module,
                offset: 0x1a2b,
                thread: 42,
                process: 7,
                timestamp_ms: 1_700_000_000_000,
            },
        );
        let text = std::str::from_utf8(line.finish()).unwrap();
        assert_eq!(
            text,
            "{\"schema\":1,\"event\":\"unhandled_exception\",\"pid\":7,\"threadId\":42,\
             \"timestampMs\":1700000000000,\"code\":\"0xC0000005\",\
             \"module\":\"cadrumo.exe\",\"offset\":\"0x1A2B\"}\n"
        );
        assert!(!text.contains("someone"));
    }

    #[test]
    fn module_names_are_reduced_to_plain_characters() {
        let module = wide("/opt/x/l\u{00ed}b\"q\n.so");
        let mut line = Line::default();
        exception_line(
            &mut line,
            &ExceptionFact {
                code: 1,
                module: &module,
                offset: 0,
                thread: 1,
                process: 1,
                timestamp_ms: 0,
            },
        );
        let text = std::str::from_utf8(line.finish()).unwrap();
        assert!(text.contains("\"module\":\"l_b_q_.so\""));
        assert_eq!(text.matches('\n').count(), 1);
    }

    #[test]
    fn an_overlong_line_is_cut_and_still_ends_in_a_newline() {
        let mut line = Line::default();
        let long = "x".repeat(2_000);
        assert!(line.write_str(&long).is_err());
        let finished = line.finish();
        assert_eq!(finished.len(), 512);
        assert_eq!(finished.last(), Some(&b'\n'));
    }

    #[test]
    fn armed_records_are_appended_directly_and_an_oversized_file_is_moved_aside() {
        let root = std::env::temp_dir().join(format!(
            "cadrumo-crash-record-{}-{}",
            std::process::id(),
            now_ms()
        ));
        let directory = root.join("logs");
        fs::create_dir_all(&directory).unwrap();
        let path = directory.join(FILE_NAME);
        fs::write(&path, vec![b'o'; LIMIT as usize + 1]).unwrap();
        arm(&directory).unwrap();
        assert!(write(b"{\"a\":1}\n"));
        // Arming the same directory again keeps the open file.
        arm(&directory).unwrap();
        assert!(write(b"{\"b\":2}\n"));
        assert_eq!(fs::read(&path).unwrap(), b"{\"a\":1}\n{\"b\":2}\n");
        let mut backup = path.as_os_str().to_owned();
        backup.push(".1");
        assert_eq!(fs::metadata(backup).unwrap().len(), LIMIT + 1);
        // Another directory takes later records; the earlier file keeps what it has.
        let other = root.join("other");
        arm(&other).unwrap();
        assert!(write(b"{\"c\":3}\n"));
        assert_eq!(fs::read(other.join(FILE_NAME)).unwrap(), b"{\"c\":3}\n");
        assert_eq!(fs::read(&path).unwrap(), b"{\"a\":1}\n{\"b\":2}\n");
        // The armed files stay open for the process, so their removal may be refused.
        let _ = fs::remove_dir_all(root);
    }
}
