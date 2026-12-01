//! Notice of the two ways Windows ends a desktop process from outside it: the
//! end of the person's session and a console control event.
//!
//! Both end the process soon after the notice, whatever it is doing, so a
//! caller uses the notice to write its last record, not to begin a close. Each
//! notice leaves the process's own handling as it was: the window procedure
//! still answers the session's end, and the default console handling still runs.
use std::{
    ffi::c_void,
    io,
    sync::{
        Arc, OnceLock,
        atomic::{AtomicBool, Ordering},
    },
};

const WM_ENDSESSION: u32 = 0x0016;
const WM_NCDESTROY: u32 = 0x0082;
/// This module's subclass identity on a window; any value unique to the procedure.
const SUBCLASS_ID: usize = 0x6361_6472;

type SubclassProcedure =
    unsafe extern "system" fn(*mut c_void, u32, usize, isize, usize, usize) -> isize;
type WindowVisitor = unsafe extern "system" fn(*mut c_void, isize) -> i32;
type ConsoleHandler = unsafe extern "system" fn(u32) -> i32;

#[link(name = "user32")]
unsafe extern "system" {
    fn EnumThreadWindows(thread: u32, visit: WindowVisitor, value: isize) -> i32;
}
#[link(name = "comctl32")]
unsafe extern "system" {
    fn SetWindowSubclass(
        window: *mut c_void,
        procedure: SubclassProcedure,
        id: usize,
        data: usize,
    ) -> i32;
    fn RemoveWindowSubclass(window: *mut c_void, procedure: SubclassProcedure, id: usize) -> i32;
    fn DefSubclassProc(window: *mut c_void, message: u32, wide: usize, long: isize) -> isize;
}
#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetCurrentThreadId() -> u32;
    fn SetConsoleCtrlHandler(handler: Option<ConsoleHandler>, add: i32) -> i32;
}

/// The one notice shared by every window of a thread: it is given once.
struct Ending {
    given: AtomicBool,
    notify: Box<dyn Fn() + Send + Sync>,
}
impl Ending {
    fn give(&self) {
        if !self.given.swap(true, Ordering::SeqCst) {
            (self.notify)();
        }
    }
}

/// Calls `notify` once when Windows ends the session this process runs in,
/// before any top-level window of the calling thread answers that end.
///
/// Call it on the thread that runs the windows' message loop, once its windows
/// exist. Windows sends the end to every top-level window, hidden ones
/// included, and the process may end as soon as any of them answers it; each
/// window the thread owns now hears it first. Returns how many windows it
/// watches.
pub fn on_session_end(notify: impl Fn() + Send + Sync + 'static) -> io::Result<usize> {
    let ending = Arc::new(Ending {
        given: AtomicBool::new(false),
        notify: Box::new(notify),
    });
    let mut windows: Vec<*mut c_void> = Vec::new();
    // SAFETY: the visitor only pushes each handle onto `windows`, which outlives
    // the call; enumeration of the calling thread's windows takes no ownership.
    unsafe {
        EnumThreadWindows(
            GetCurrentThreadId(),
            collect_window,
            (&raw mut windows) as isize,
        );
    }
    let mut watched = 0;
    for window in windows {
        let data = Arc::into_raw(ending.clone()) as usize;
        // SAFETY: the window belongs to this thread, as subclassing requires. The
        // reference handed over is released when the window is destroyed, or
        // here when the subclass could not be set.
        if unsafe { SetWindowSubclass(window, session_end_procedure, SUBCLASS_ID, data) } == 0 {
            // SAFETY: `data` came from `Arc::into_raw` above and was not taken.
            drop(unsafe { Arc::from_raw(data as *const Ending) });
            continue;
        }
        watched += 1;
    }
    if watched == 0 {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            "no window of this thread could be watched",
        ));
    }
    Ok(watched)
}

unsafe extern "system" fn collect_window(window: *mut c_void, value: isize) -> i32 {
    // SAFETY: `value` is the address of the vector `on_session_end` passed, alive
    // for the whole enumeration.
    let windows = unsafe { &mut *(value as *mut Vec<*mut c_void>) };
    windows.push(window);
    1
}

unsafe extern "system" fn session_end_procedure(
    window: *mut c_void,
    message: u32,
    wide: usize,
    long: isize,
    _id: usize,
    data: usize,
) -> isize {
    // SAFETY: `data` is the reference `on_session_end` handed to this window; it
    // stays valid until the window's last message below releases it.
    let ending = unsafe { &*(data as *const Ending) };
    if message == WM_ENDSESSION && wide != 0 {
        ending.give();
    }
    if message == WM_NCDESTROY {
        // SAFETY: the window's last message; the procedure and reference are its own.
        unsafe {
            RemoveWindowSubclass(window, session_end_procedure, SUBCLASS_ID);
            drop(Arc::from_raw(data as *const Ending));
        }
    }
    // SAFETY: passes the message on to the window's next procedure unchanged.
    unsafe { DefSubclassProc(window, message, wide, long) }
}

/// A console control event, as Windows names it.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ConsoleControl {
    Interrupt,
    Break,
    Close,
    Logoff,
    Shutdown,
}
impl ConsoleControl {
    pub fn of(event: u32) -> Option<Self> {
        match event {
            0 => Some(Self::Interrupt),
            1 => Some(Self::Break),
            2 => Some(Self::Close),
            5 => Some(Self::Logoff),
            6 => Some(Self::Shutdown),
            _ => None,
        }
    }
}

/// The status a process ended by a console control event exits with.
pub const CONSOLE_CONTROL_EXIT_CODE: i32 = 0xC000_013A_u32 as i32;

static CONSOLE_NOTICE: OnceLock<Box<dyn Fn(ConsoleControl) + Send + Sync>> = OnceLock::new();

/// Calls `notify` for each console control event this process receives, then
/// lets the default handling end it. The first call's `notify` stands.
///
/// A process that ignores Ctrl+C is not told of it, as Windows sends it no
/// such event.
pub fn on_console_control(
    notify: impl Fn(ConsoleControl) + Send + Sync + 'static,
) -> io::Result<()> {
    if CONSOLE_NOTICE.set(Box::new(notify)).is_err() {
        return Ok(());
    }
    // SAFETY: registers a static procedure that reads only the static notice.
    if unsafe { SetConsoleCtrlHandler(Some(console_control), 1) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

unsafe extern "system" fn console_control(event: u32) -> i32 {
    if let (Some(kind), Some(notify)) = (ConsoleControl::of(event), CONSOLE_NOTICE.get()) {
        notify(kind);
    }
    // Not handled: the default handling still ends the process.
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Mutex, atomic::AtomicUsize};

    type WindowProcedure = unsafe extern "system" fn(*mut c_void, u32, usize, isize) -> isize;

    #[repr(C)]
    struct WindowClass {
        size: u32,
        style: u32,
        procedure: WindowProcedure,
        class_extra: i32,
        window_extra: i32,
        instance: *mut c_void,
        icon: *mut c_void,
        cursor: *mut c_void,
        background: *mut c_void,
        menu: *const u16,
        name: *const u16,
        small_icon: *mut c_void,
    }

    #[link(name = "user32")]
    unsafe extern "system" {
        fn RegisterClassExW(class: *const WindowClass) -> u16;
        fn CreateWindowExW(
            extended: u32,
            class: *const u16,
            title: *const u16,
            style: u32,
            x: i32,
            y: i32,
            width: i32,
            height: i32,
            parent: *mut c_void,
            menu: *mut c_void,
            instance: *mut c_void,
            data: *mut c_void,
        ) -> *mut c_void;
        fn DestroyWindow(window: *mut c_void) -> i32;
        fn SendMessageW(window: *mut c_void, message: u32, wide: usize, long: isize) -> isize;
        fn DefWindowProcW(window: *mut c_void, message: u32, wide: usize, long: isize) -> isize;
    }
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetModuleHandleW(name: *const u16) -> *mut c_void;
    }

    /// What the window's own procedure heard: the end must still reach it.
    static HEARD: Mutex<Vec<(u32, usize)>> = Mutex::new(Vec::new());

    unsafe extern "system" fn own_procedure(
        window: *mut c_void,
        message: u32,
        wide: usize,
        long: isize,
    ) -> isize {
        if message == WM_ENDSESSION {
            HEARD.lock().unwrap().push((message, wide));
        }
        // SAFETY: the default procedure for this test window.
        unsafe { DefWindowProcW(window, message, wide, long) }
    }

    fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().chain(Some(0)).collect()
    }

    /// Two hidden top-level windows of a fresh thread, as an event loop has.
    fn windows(class: &[u16]) -> [*mut c_void; 2] {
        // SAFETY: plain hidden top-level windows of a class this test registered.
        [0, 1].map(|_| unsafe {
            CreateWindowExW(
                0,
                class.as_ptr(),
                class.as_ptr(),
                0,
                0,
                0,
                0,
                0,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                GetModuleHandleW(std::ptr::null()),
                std::ptr::null_mut(),
            )
        })
    }

    #[test]
    fn the_session_end_is_noticed_once_before_each_window_answers_it() {
        std::thread::spawn(|| {
            let class = wide(&format!("cadrumo-session-end-{}", std::process::id()));
            let registration = WindowClass {
                size: size_of::<WindowClass>() as u32,
                style: 0,
                procedure: own_procedure,
                class_extra: 0,
                window_extra: 0,
                // SAFETY: this module's own handle.
                instance: unsafe { GetModuleHandleW(std::ptr::null()) },
                icon: std::ptr::null_mut(),
                cursor: std::ptr::null_mut(),
                background: std::ptr::null_mut(),
                menu: std::ptr::null(),
                name: class.as_ptr(),
                small_icon: std::ptr::null_mut(),
            };
            // SAFETY: the class structure is complete and outlives the call.
            assert_ne!(unsafe { RegisterClassExW(&registration) }, 0);
            let created = windows(&class);
            assert!(created.iter().all(|window| !window.is_null()));
            let notices = Arc::new(AtomicUsize::new(0));
            let counted = notices.clone();
            let heard_before = Arc::new(AtomicUsize::new(usize::MAX));
            let before = heard_before.clone();
            let watched = on_session_end(move || {
                // The notice comes before the window's own procedure hears the end.
                before.store(HEARD.lock().unwrap().len(), Ordering::SeqCst);
                counted.fetch_add(1, Ordering::SeqCst);
            })
            .unwrap();
            // Every top-level window of the thread, the input method's own included.
            assert!(watched >= created.len(), "{watched}");
            // A cancelled end is no end.
            // SAFETY: a message to this thread's own window.
            unsafe { SendMessageW(created[0], WM_ENDSESSION, 0, 0) };
            assert_eq!(notices.load(Ordering::SeqCst), 0);
            for window in created {
                // SAFETY: as above.
                unsafe { SendMessageW(window, WM_ENDSESSION, 1, 0) };
            }
            assert_eq!(notices.load(Ordering::SeqCst), 1);
            assert_eq!(heard_before.load(Ordering::SeqCst), 1);
            // Every window still answered each end itself.
            assert_eq!(
                *HEARD.lock().unwrap(),
                [(WM_ENDSESSION, 0), (WM_ENDSESSION, 1), (WM_ENDSESSION, 1)]
            );
            for window in created {
                // SAFETY: destroys this thread's own window, which releases its subclass.
                assert_ne!(unsafe { DestroyWindow(window) }, 0);
            }
        })
        .join()
        .unwrap();
    }

    #[test]
    fn a_thread_without_windows_watches_nothing() {
        let refused = std::thread::spawn(|| on_session_end(|| {})).join().unwrap();
        assert_eq!(refused.unwrap_err().kind(), io::ErrorKind::NotFound);
    }

    #[test]
    fn each_console_control_event_is_noticed_and_left_to_the_default_handling() {
        static SEEN: Mutex<Vec<ConsoleControl>> = Mutex::new(Vec::new());
        on_console_control(|kind| SEEN.lock().unwrap().push(kind)).unwrap();
        for event in [0, 1, 2, 5, 6, 3] {
            // SAFETY: calls the registered procedure directly, as Windows would.
            assert_eq!(unsafe { console_control(event) }, 0, "{event}");
        }
        assert_eq!(
            *SEEN.lock().unwrap(),
            [
                ConsoleControl::Interrupt,
                ConsoleControl::Break,
                ConsoleControl::Close,
                ConsoleControl::Logoff,
                ConsoleControl::Shutdown,
            ]
        );
    }
}
