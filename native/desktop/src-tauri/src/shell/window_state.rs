//! Remembers each window's size, position and maximized state between
//! launches, in the declared webview location.
//!
//! The record is host-only: no webview command reads or writes it. A missing
//! or unreadable record means the configured defaults, never a failure, and a
//! saved position is placed back onto a current monitor.
use cadrumo_application::{
    diagnostics::Diagnostics,
    error::application::{ApplicationError, ErrorCode, Operation, Result},
};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    fs,
    future::Future,
    io::Write,
    path::Path,
    sync::{Arc, Mutex, mpsc},
    thread,
    time::Duration,
};
use tauri::{PhysicalPosition, PhysicalSize, Runtime, Window, WindowEvent};
use tokio::sync::watch;

/// The record's file name inside the webview location.
pub const FILE: &str = "window-state.json";

/// One window's restorable geometry in physical pixels: the outer position
/// and inner size of its normal (not maximized) placement.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Placement {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
    pub maximized: bool,
}

/// A display area in physical pixels.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Area {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
}

impl Area {
    fn overlap(&self, placement: &Placement) -> u64 {
        let span = |start: i32, length: u32, other: i32, other_length: u32| {
            let end = (i64::from(start) + i64::from(length))
                .min(i64::from(other) + i64::from(other_length));
            u64::try_from(end - i64::from(start.max(other))).unwrap_or(0)
        };
        span(self.x, self.width, placement.x, placement.width)
            * span(self.y, self.height, placement.y, placement.height)
    }
}

/// Reads the saved placements. A missing, unreadable or malformed record, and
/// any placement with an empty size, yield nothing for that window.
pub fn load(path: &Path) -> BTreeMap<String, Placement> {
    let Ok(bytes) = fs::read(path) else {
        return BTreeMap::new();
    };
    serde_json::from_slice::<BTreeMap<String, Placement>>(&bytes)
        .map(|placements| {
            placements
                .into_iter()
                .filter(|(_, p)| p.width > 0 && p.height > 0)
                .collect()
        })
        .unwrap_or_default()
}

/// Replaces the record atomically: the new content is written and flushed to
/// a temporary file in the same directory, then renamed over the record.
pub fn save(path: &Path, placements: &BTreeMap<String, Placement>) -> Result<()> {
    let failed = || ApplicationError::new(ErrorCode::WriteFailed, Operation::Webview);
    let directory = path.parent().ok_or_else(failed)?;
    let name = path.file_name().ok_or_else(failed)?;
    let mut temporary = name.to_owned();
    temporary.push(format!(".{}.tmp", std::process::id()));
    let temporary = directory.join(temporary);
    let bytes = serde_json::to_vec_pretty(placements).map_err(|e| failed().caused_by(e))?;
    let written = fs::create_dir_all(directory)
        .and_then(|()| {
            let mut file = fs::File::create(&temporary)?;
            file.write_all(&bytes)?;
            file.sync_all()
        })
        .and_then(|()| fs::rename(&temporary, path));
    if let Err(error) = written {
        let _ = fs::remove_file(&temporary);
        return Err(failed().caused_by(error));
    }
    Ok(())
}

/// Places a saved window onto the display it overlaps most, or onto the
/// first display when it overlaps none: the size shrinks to fit the display
/// and the position moves so the whole window lies on it.
pub fn fit(placement: Placement, displays: &[Area]) -> Option<Placement> {
    let display = displays
        .iter()
        .filter(|area| area.width > 0 && area.height > 0)
        .max_by_key(|area| area.overlap(&placement))?;
    let width = placement.width.min(display.width);
    let height = placement.height.min(display.height);
    let clamp = |start: i32, length: u32, area_start: i32, area_length: u32| {
        let last = i64::from(area_start) + i64::from(area_length) - i64::from(length);
        let value = i64::from(start).clamp(i64::from(area_start), last);
        i32::try_from(value).unwrap_or(area_start)
    };
    Some(Placement {
        x: clamp(placement.x, width, display.x, display.width),
        y: clamp(placement.y, height, display.y, display.height),
        width,
        height,
        maximized: placement.maximized,
    })
}

fn displays<R: Runtime>(window: &Window<R>) -> Vec<Area> {
    window
        .available_monitors()
        .unwrap_or_default()
        .iter()
        .map(|monitor| {
            let area = monitor.work_area();
            Area {
                x: area.position.x,
                y: area.position.y,
                width: area.size.width,
                height: area.size.height,
            }
        })
        .collect()
}

type Placements = BTreeMap<String, Placement>;

#[derive(Default)]
struct Snapshot {
    placements: Placements,
    revision: u64,
}

#[derive(Default)]
struct PlacementState(Mutex<Snapshot>);

impl PlacementState {
    fn lock(&self) -> std::sync::MutexGuard<'_, Snapshot> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }
}

struct Writer {
    wake: mpsc::SyncSender<()>,
    settled: watch::Receiver<u64>,
}

impl Writer {
    fn start<Lease: 'static>(
        state: Arc<PlacementState>,
        read: impl FnOnce() -> Option<(Lease, Placements)> + Send + 'static,
        mut write: impl FnMut(&Placements) + Send + 'static,
    ) -> std::io::Result<Self> {
        let (wake, updates) = mpsc::sync_channel(1);
        let (finished, settled) = watch::channel(0);
        // A detached thread can be left behind at process exit if the file
        // system stalls. The UI and the async runtime never join it.
        thread::Builder::new()
            .name("cadrumo-window-placement".into())
            .spawn(move || {
                let Some((_lease, saved)) = read() else {
                    return;
                };
                {
                    let mut current = state.lock();
                    for (label, placement) in saved {
                        current.placements.entry(label).or_insert(placement);
                    }
                }
                let mut attempted = 0;
                while updates.recv().is_ok() {
                    let (revision, placements) = {
                        let current = state.lock();
                        if current.revision == attempted {
                            continue;
                        }
                        (current.revision, current.placements.clone())
                    };
                    write(&placements);
                    attempted = revision;
                    finished.send_replace(attempted);
                }
            })?;
        Ok(Self { wake, settled })
    }

    fn notify(&self) {
        // The channel is a wakeup, so a full slot already covers this revision.
        let _ = self.wake.try_send(());
    }

    fn pending_write(&self, revision: u64) -> Option<impl Future<Output = ()> + use<>> {
        const EXIT_GRACE: Duration = Duration::from_millis(250);

        let mut settled = self.settled.clone();
        if *settled.borrow() >= revision {
            return None;
        }
        Some(async move {
            let _ =
                tokio::time::timeout(EXIT_GRACE, settled.wait_for(|done| *done >= revision)).await;
        })
    }
}

fn lease_record(path: &Path) -> std::io::Result<fs::File> {
    let lock = path.with_extension("lock");
    fs::create_dir_all(lock.parent().expect("window placement has a directory"))?;
    let file = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(lock)?;
    file.lock()?;
    Ok(file)
}

/// The current geometry and the background owner of its on-disk record.
pub struct WindowStates {
    state: Arc<PlacementState>,
    writer: Option<Writer>,
    diagnostics: Arc<Diagnostics>,
}

impl WindowStates {
    pub fn open(webview_location: &Path, diagnostics: Arc<Diagnostics>) -> Self {
        let path = webview_location.join(FILE);
        let saved = path.clone();
        let state = Arc::new(PlacementState::default());
        let writer_diagnostics = diagnostics.clone();
        let reader_diagnostics = diagnostics.clone();
        let writer = match Writer::start(
            state.clone(),
            move || {
                // A relaunch may outpace a retiring writer at the exit deadline.
                // Serialize the entire read/write lifetime, off the UI thread.
                match lease_record(&saved) {
                    Ok(lease) => Some((lease, load(&saved))),
                    Err(error) => {
                        reader_diagnostics.failure(
                            ApplicationError::new(ErrorCode::WriteFailed, Operation::Webview)
                                .with_reason("window_placement_lease")
                                .caused_by(error),
                        );
                        None
                    }
                }
            },
            move |placements| {
                if let Err(error) = save(&path, placements) {
                    writer_diagnostics.failure(error);
                }
            },
        ) {
            Ok(writer) => Some(writer),
            Err(error) => {
                diagnostics.failure(
                    ApplicationError::new(ErrorCode::WriteFailed, Operation::Webview)
                        .with_reason("window_placement_worker")
                        .caused_by(error),
                );
                None
            }
        };
        Self {
            state,
            writer,
            diagnostics,
        }
    }

    /// Gives normal exit a bounded opportunity to finish its last write.
    pub(crate) fn pending_write(&self) -> Option<impl Future<Output = ()> + use<>> {
        self.writer
            .as_ref()?
            .pending_write(self.state.lock().revision)
    }

    /// Restores `window` on the event loop outside the lifecycle hook, then
    /// follows its moves and resizes and saves when it is asked to close.
    pub(super) fn attach<R: Runtime>(self: &Arc<Self>, window: &Window<R>) {
        let label = window.label().to_owned();
        let saved = self.state.lock().placements.get(&label).copied();
        if let Some(placement) = saved.and_then(|p| fit(p, &displays(window))) {
            let restored = window
                .set_size(PhysicalSize::new(placement.width, placement.height))
                .and_then(|()| window.set_position(PhysicalPosition::new(placement.x, placement.y)))
                .and_then(|()| {
                    if placement.maximized {
                        window.maximize()
                    } else {
                        Ok(())
                    }
                });
            if let Err(error) = restored {
                self.diagnostics.failure(
                    ApplicationError::new(ErrorCode::WebviewFailed, Operation::Webview)
                        .caused_by(error),
                );
            }
        }
        self.track(window);
        let states = self.clone();
        let tracked = window.clone();
        window.on_window_event(move |event| match event {
            WindowEvent::Moved(_) | WindowEvent::Resized(_) => states.track(&tracked),
            WindowEvent::CloseRequested { .. } => states.close(&tracked),
            _ => {}
        });
    }

    /// Records the normal placement; a maximized or minimized window keeps
    /// the placement it had before.
    fn track<R: Runtime>(&self, window: &Window<R>) {
        if window.is_maximized().unwrap_or(true)
            || window.is_minimized().unwrap_or(true)
            || window.is_fullscreen().unwrap_or(true)
        {
            return;
        }
        let (Ok(position), Ok(size)) = (window.outer_position(), window.inner_size()) else {
            return;
        };
        let mut current = self.state.lock();
        let placements = &mut current.placements;
        let maximized = placements.get(window.label()).is_some_and(|p| p.maximized);
        placements.insert(
            window.label().to_owned(),
            Placement {
                x: position.x,
                y: position.y,
                width: size.width,
                height: size.height,
                maximized,
            },
        );
    }

    fn close<R: Runtime>(&self, window: &Window<R>) {
        self.track(window);
        let maximized = if window.is_fullscreen().unwrap_or(true) {
            self.state
                .lock()
                .placements
                .get(window.label())
                .is_some_and(|p| p.maximized)
        } else {
            window.is_maximized().unwrap_or(false)
        };
        // A window that never entered normal placement still needs a record.
        // Query its geometry outside the placement lock.
        let recorded = self.state.lock().placements.contains_key(window.label());
        let fallback = if recorded {
            None
        } else {
            let (Ok(position), Ok(size)) = (window.outer_position(), window.inner_size()) else {
                return;
            };
            Some(Placement {
                x: position.x,
                y: position.y,
                width: size.width,
                height: size.height,
                maximized,
            })
        };
        {
            let mut current = self.state.lock();
            if let Some(placement) = current.placements.get_mut(window.label()) {
                placement.maximized = maximized;
            } else if let Some(placement) = fallback {
                current
                    .placements
                    .insert(window.label().to_owned(), placement);
            }
            current.revision += 1;
        }
        if let Some(writer) = &self.writer {
            writer.notify();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    struct Scratch(PathBuf);
    impl Scratch {
        fn new(label: &str) -> Self {
            let path = std::env::temp_dir().join(format!(
                "cadrumo-window-state-{label}-{}-{}",
                std::process::id(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_nanos()
            ));
            Self(path)
        }
    }
    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn placement(x: i32, y: i32, width: u32, height: u32) -> Placement {
        Placement {
            x,
            y,
            width,
            height,
            maximized: false,
        }
    }

    const PRIMARY: Area = Area {
        x: 0,
        y: 0,
        width: 1920,
        height: 1040,
    };
    const LEFT: Area = Area {
        x: -1280,
        y: 0,
        width: 1280,
        height: 984,
    };

    fn offer(state: &PlacementState, writer: &Writer, label: &str, placement: Placement) {
        {
            let mut current = state.lock();
            current.placements.insert(label.to_owned(), placement);
            current.revision += 1;
        }
        writer.notify();
    }

    #[test]
    fn placement_lease_excludes_another_writer_until_released() {
        let scratch = Scratch::new("lease");
        let path = scratch.0.join(FILE);
        let first = lease_record(&path).unwrap();
        let second = fs::OpenOptions::new()
            .read(true)
            .write(true)
            .open(path.with_extension("lock"))
            .unwrap();

        assert!(matches!(
            second.try_lock(),
            Err(fs::TryLockError::WouldBlock)
        ));
        drop(first);
        second.try_lock().unwrap();
    }

    #[test]
    fn slow_startup_read_preserves_new_geometry_and_loads_other_windows() {
        let state = Arc::new(PlacementState::default());
        let (release, read_allowed) = mpsc::channel();
        let (committed, written) = mpsc::channel();
        let saved_main = placement(0, 0, 800, 600);
        let saved_popup = placement(10, 10, 400, 300);
        let live_main = placement(120, 120, 1100, 720);
        let writer = Writer::start(
            state.clone(),
            move || {
                read_allowed.recv_timeout(Duration::from_secs(3)).unwrap();
                Some((
                    (),
                    Placements::from([
                        ("main".into(), saved_main),
                        ("task-settings".into(), saved_popup),
                    ]),
                ))
            },
            move |placements| committed.send(placements.clone()).unwrap(),
        )
        .unwrap();

        assert!(state.lock().placements.is_empty());
        offer(&state, &writer, "main", live_main);
        assert_eq!(state.lock().placements["main"], live_main);
        release.send(()).unwrap();

        let persisted = written.recv_timeout(Duration::from_secs(3)).unwrap();
        assert_eq!(persisted["main"], live_main);
        assert_eq!(persisted["task-settings"], saved_popup);
    }

    #[tokio::test(start_paused = true)]
    async fn a_stalled_save_coalesces_later_closes_and_cannot_hold_exit() {
        let state = Arc::new(PlacementState::default());
        let (release, write_allowed) = mpsc::channel();
        let (attempted, attempts) = mpsc::channel();
        let first = placement(0, 0, 800, 600);
        let superseded = placement(10, 20, 900, 600);
        let latest = placement(20, 40, 1000, 700);
        let mut first_attempt = true;
        let writer = Writer::start(
            state.clone(),
            || Some(((), Placements::new())),
            move |placements| {
                attempted.send(placements["task-settings"]).unwrap();
                if first_attempt {
                    first_attempt = false;
                    write_allowed.recv_timeout(Duration::from_secs(3)).unwrap();
                }
            },
        )
        .unwrap();

        offer(&state, &writer, "task-settings", first);
        assert_eq!(
            attempts.recv_timeout(Duration::from_secs(3)).unwrap(),
            first
        );
        offer(&state, &writer, "task-settings", superseded);
        offer(&state, &writer, "task-settings", latest);

        writer.pending_write(3).unwrap().await;
        assert_eq!(*writer.settled.borrow(), 0);
        assert_eq!(attempts.try_recv(), Err(mpsc::TryRecvError::Empty));

        release.send(()).unwrap();
        assert_eq!(
            attempts.recv_timeout(Duration::from_secs(3)).unwrap(),
            latest
        );
        let mut settled = writer.settled.clone();
        settled.wait_for(|revision| *revision == 3).await.unwrap();
        assert!(writer.pending_write(3).is_none());
    }

    #[test]
    fn placements_round_trip_through_the_record_and_replace_it_atomically() {
        let scratch = Scratch::new("round-trip");
        // The webview location may not exist yet on a first launch.
        let path = scratch.0.join("webview").join(FILE);
        assert!(load(&path).is_empty());
        let mut first = BTreeMap::new();
        first.insert("main".to_owned(), placement(-1200, 40, 1440, 900));
        save(&path, &first).unwrap();
        assert_eq!(load(&path), first);
        let mut second = first.clone();
        second.insert(
            "main".to_owned(),
            Placement {
                maximized: true,
                ..placement(100, 80, 800, 600)
            },
        );
        save(&path, &second).unwrap();
        assert_eq!(load(&path), second);
        let left: Vec<_> = fs::read_dir(path.parent().unwrap())
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect();
        assert_eq!(left, [FILE], "no temporary file is left behind");
    }

    #[test]
    fn a_corrupt_or_foreign_record_means_defaults() {
        let scratch = Scratch::new("corrupt");
        fs::create_dir_all(&scratch.0).unwrap();
        let path = scratch.0.join(FILE);
        for content in [
            &b"{\"main\": {\"x\": 1, \"y\""[..],
            b"\xff\xfe not json",
            b"[]",
            b"{\"main\": {\"x\": 1, \"y\": 2, \"width\": -5, \"height\": 4, \"maximized\": false}}",
            b"{\"main\": {\"x\": 1, \"y\": 2, \"width\": 5, \"height\": 4, \"maximized\": false, \"extra\": 1}}",
            b"",
        ] {
            fs::write(&path, content).unwrap();
            assert!(load(&path).is_empty(), "{:?}", String::from_utf8_lossy(content));
        }
        fs::write(
            &path,
            b"{\"main\": {\"x\": 1, \"y\": 2, \"width\": 0, \"height\": 4, \"maximized\": false},\
              \"other\": {\"x\": 1, \"y\": 2, \"width\": 5, \"height\": 4, \"maximized\": true}}",
        )
        .unwrap();
        assert_eq!(
            load(&path).into_keys().collect::<Vec<_>>(),
            ["other"],
            "an empty size drops only that window"
        );
    }

    #[test]
    fn a_window_on_a_current_display_keeps_its_placement() {
        let saved = placement(-1200, 40, 1000, 700);
        assert_eq!(fit(saved, &[PRIMARY, LEFT]), Some(saved));
        let saved = placement(200, 100, 1440, 900);
        assert_eq!(fit(saved, &[PRIMARY, LEFT]), Some(saved));
    }

    #[test]
    fn an_off_screen_window_is_brought_onto_a_display() {
        // Saved on a display that is gone: placed wholly on the first one.
        let fitted = fit(placement(-1200, 40, 1000, 700), &[PRIMARY]).unwrap();
        assert_eq!(fitted, placement(0, 40, 1000, 700));
        // Far away in every direction.
        for (x, y) in [(50_000, 50_000), (-50_000, -50_000), (i32::MAX, i32::MIN)] {
            let fitted = fit(placement(x, y, 800, 600), &[PRIMARY]).unwrap();
            assert!(PRIMARY.overlap(&fitted) == 800 * 600, "{fitted:?}");
        }
        // Partly off the edge: pulled in so the whole window shows.
        assert_eq!(
            fit(placement(1800, 900, 800, 600), &[PRIMARY]),
            Some(placement(1120, 440, 800, 600))
        );
        // Larger than the display: shrunk to it.
        let fitted = fit(
            Placement {
                maximized: true,
                ..placement(-10, -10, 4000, 3000)
            },
            &[LEFT],
        )
        .unwrap();
        assert_eq!(
            fitted,
            Placement {
                maximized: true,
                ..placement(-1280, 0, 1280, 984)
            }
        );
        // No display known: nothing to restore onto.
        assert_eq!(fit(placement(0, 0, 800, 600), &[]), None);
    }
}
