//! The window's one sign-in observation, read on the window's own runtime connection.
//!
//! The shell connects to the runtime that serves its storage root, asks which
//! profile is selected and whether its sign-in is stored, and reads again on
//! every cue the runtime pushes. Nothing here reads on a timer. A sign-in,
//! sign-out or profile creation from this window fences the observation:
//! until a read after it, no consumer acts on a status that may predate it.
//! Until the runtime serves the root, the observation says so, and the
//! connection is tried again with a growing pause.

use super::{
    closing, failure,
    wire::{Presence, Refusal, SignInEnd, SignInExpiry, SignInStatus, SignOutNotice},
};
use cadrumo_application::error::application::{ErrorCode, Result};
use std::{
    path::PathBuf,
    sync::{
        Arc, Mutex, MutexGuard,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread,
    time::Duration,
};
use tokio::sync::watch;

/// Waits between attempts to reach a runtime that is not serving the root yet.
const RETRY: [Duration; 4] = [
    Duration::from_millis(500),
    Duration::from_secs(1),
    Duration::from_secs(3),
    Duration::from_secs(10),
];

/// What the connection to this window's runtime is made from.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Native {
    /// The storage root the runtime serves; its identity names the endpoint.
    pub storage_root: PathBuf,
    /// The installed product version the runtime must also be.
    pub product_version: String,
}

/// One observation: the public status and the private identity of its profile,
/// and the profiles on this computer when they were listed.
#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Observed {
    /// This watch's publication generation, assigned at publish even when
    /// the runtime's public values are unchanged. Zero before publication.
    pub sequence: u64,
    pub status: SignInStatus,
    pub profile_id: Option<String>,
    pub profiles: Option<super::wire::ProfileList>,
}

#[derive(Clone)]
struct Snapshot {
    sequence: u64,
    value: Option<Result<Observed>>,
}

#[derive(Default)]
struct Fence {
    mutations: usize,
    /// Observations up to this sequence may predate a finished mutation.
    stale_through: u64,
}

/// Why the observing loop should read again or stop.
enum Wake {
    /// A mutation of this window finished: read again even if nothing changed.
    Forced,
    /// The runtime cued a change.
    Changed,
    /// The connection ended.
    Lost,
    Stop,
}

struct Inner {
    native: Result<Native>,
    snapshot: watch::Sender<Snapshot>,
    fence: Mutex<Fence>,
    wakes: Mutex<Option<mpsc::Sender<Wake>>>,
    connection: Mutex<Option<Arc<cadrumo_application::runtime_client::connection::Connection>>>,
    opening: Mutex<Option<Arc<cadrumo_application::runtime_client::endpoint::OpenCancellation>>>,
    started: AtomicBool,
    closed: AtomicBool,
    stopping: Mutex<Option<mpsc::Sender<()>>>,
    worker: Mutex<Option<thread::JoinHandle<()>>>,
}

fn lock<T>(value: &Mutex<T>) -> MutexGuard<'_, T> {
    value.lock().unwrap_or_else(|error| error.into_inner())
}

#[derive(Clone)]
pub(super) struct Watch {
    inner: Arc<Inner>,
}

/// A mutation from this window in progress; dropping it asks for a fresh read.
pub(super) struct Mutation<'a>(&'a Watch);

impl Watch {
    pub(super) fn new(native: Result<Native>) -> Self {
        let (snapshot, _) = watch::channel(Snapshot {
            sequence: 0,
            value: None,
        });
        Self {
            inner: Arc::new(Inner {
                native,
                snapshot,
                fence: Mutex::new(Fence::default()),
                wakes: Mutex::new(None),
                connection: Mutex::new(None),
                opening: Mutex::new(None),
                started: AtomicBool::new(false),
                closed: AtomicBool::new(false),
                stopping: Mutex::new(None),
                worker: Mutex::new(None),
            }),
        }
    }

    /// The current observation once it is known and postdates every mutation of this window.
    pub(super) async fn current(&self) -> Result<Observed> {
        self.start();
        let mut receiver = self.inner.snapshot.subscribe();
        loop {
            if self.inner.closed.load(Ordering::Acquire) {
                return Err(closing());
            }
            {
                let fence = lock(&self.inner.fence);
                let snapshot = receiver.borrow_and_update();
                if fence.mutations == 0
                    && snapshot.sequence > fence.stale_through
                    && let Some(value) = &snapshot.value
                {
                    return value.clone();
                }
            }
            receiver
                .changed()
                .await
                .map_err(|_| failure(ErrorCode::SessionUnavailable))?;
        }
    }

    /// The current observation if one is already known and fresh; never waits.
    pub(super) fn latest(&self) -> Result<Observed> {
        let fence = lock(&self.inner.fence);
        let snapshot = self.inner.snapshot.borrow();
        if fence.mutations != 0 || snapshot.sequence <= fence.stale_through {
            return Err(failure(ErrorCode::SessionUnavailable));
        }
        snapshot
            .value
            .clone()
            .unwrap_or_else(|| Err(failure(ErrorCode::SessionUnavailable)))
    }

    /// Resolves at the next observation after this call. Create it before reading,
    /// so an observation arriving meanwhile is not missed.
    pub(super) fn changed(&self) -> impl Future<Output = ()> + Send + 'static {
        let mut receiver = self.inner.snapshot.subscribe();
        async move {
            if receiver.changed().await.is_err() {
                // The window is going away; nothing will change any more.
                std::future::pending::<()>().await;
            }
        }
    }

    pub(super) fn mutating(&self) -> bool {
        lock(&self.inner.fence).mutations != 0
    }

    pub(super) fn mutation(&self) -> Mutation<'_> {
        lock(&self.inner.fence).mutations += 1;
        Mutation(self)
    }

    fn start(&self) {
        let mut worker_owner = lock(&self.inner.worker);
        if self.inner.closed.load(Ordering::Acquire)
            || self.inner.started.swap(true, Ordering::AcqRel)
        {
            return;
        }
        let (stop, stopping) = mpsc::channel();
        *lock(&self.inner.stopping) = Some(stop);
        let inner = self.inner.clone();
        let worker = thread::Builder::new()
            .name("sign-in-watch".into())
            .spawn(move || supervise(&inner, &stopping));
        match worker {
            Ok(worker) => *worker_owner = Some(worker),
            Err(_) => publish(&self.inner, Err(failure(ErrorCode::SpawnFailed))),
        }
    }

    /// Ends the connection and waits for the watch to settle. It only reads
    /// status, so ending it at once loses nothing.
    pub(super) fn request_close(&self) {
        {
            let _fence = lock(&self.inner.fence);
            self.inner.closed.store(true, Ordering::Release);
            self.inner.snapshot.send_modify(|snapshot| {
                snapshot.sequence += 1;
                snapshot.value = None;
            });
        }
        lock(&self.inner.stopping).take();
        if let Some(wakes) = lock(&self.inner.wakes).take() {
            let _ = wakes.send(Wake::Stop);
        }
        if let Some(opening) = lock(&self.inner.opening).as_ref() {
            opening.cancel();
        }
        if let Some(connection) = lock(&self.inner.connection).as_ref() {
            connection.request_close();
        }
    }

    pub(super) fn close(&self) {
        self.request_close();
        let worker = lock(&self.inner.worker).take();
        if let Some(worker) = worker {
            let _ = worker.join();
        }
    }
}

impl Drop for Mutation<'_> {
    fn drop(&mut self) {
        let inner = &self.0.inner;
        {
            let mut fence = lock(&inner.fence);
            fence.mutations -= 1;
            fence.stale_through = inner.snapshot.borrow().sequence;
        }
        // A forced read gives the next observation even when nothing changed.
        if let Some(wakes) = lock(&inner.wakes).as_ref() {
            let _ = wakes.send(Wake::Forced);
        }
    }
}

fn publish(inner: &Inner, value: Result<Observed>) {
    let _fence = lock(&inner.fence);
    if inner.closed.load(Ordering::Acquire) {
        return;
    }
    inner.snapshot.send_modify(|snapshot| {
        snapshot.sequence += 1;
        snapshot.value = Some(value.map(|mut observed| {
            observed.sequence = snapshot.sequence;
            observed
        }));
    });
}

/// The observation while the runtime cannot be reached or refuses: `code` is
/// what the runtime's own clients report for the same state.
fn refused(code: &str) -> Observed {
    Observed {
        sequence: 0,
        status: SignInStatus {
            supported: true,
            state: Presence::Unknown,
            active_profile: None,
            runtime_available: code != "runtime_unavailable",
            reconnecting: None,
            ended: None,
            sign_out: None,
            expired: None,
            refusal: Some(Refusal {
                code: code.to_owned(),
                retry_after_seconds: None,
            }),
        },
        profile_id: None,
        profiles: None,
    }
}

/// Observes for as long as the window lives, trying again when the runtime is
/// not there yet or the connection ends.
fn supervise(inner: &Arc<Inner>, stopping: &mpsc::Receiver<()>) {
    let mut retries = 0usize;
    while !inner.closed.load(Ordering::Acquire) {
        match run(inner) {
            Ok(true) => retries = 0,
            Ok(false) => {}
            Err(error) => publish(inner, Err(error)),
        }
        if inner.closed.load(Ordering::Acquire) {
            return;
        }
        let delay = RETRY[retries.min(RETRY.len() - 1)];
        retries += 1;
        // Only closing ends this wait early; it is the bounded pause before a retry.
        if !matches!(
            stopping.recv_timeout(delay),
            Err(mpsc::RecvTimeoutError::Timeout)
        ) {
            return;
        }
    }
}

/// One connection's life: whether it was connected at all, so a retry after a
/// served stretch starts its pauses over.
fn run(inner: &Inner) -> Result<bool> {
    use cadrumo_application::runtime_client::{
        connection::Connection,
        endpoint::{Endpoint, OpenCancellation},
        events::Event,
        handshake::Cohort,
        timeout::TimeoutWait,
    };
    let waiting = TimeoutWait::new();

    let native = inner.native.as_ref().map_err(Clone::clone)?;
    let (wake, wakes) = mpsc::channel();
    *lock(&inner.wakes) = Some(wake.clone());
    if inner.closed.load(Ordering::Acquire) {
        return Ok(false);
    }
    let cohort = Cohort {
        product_version: native.product_version.clone(),
        authority_generation: None,
    };
    let opening = Arc::new(
        OpenCancellation::new().map_err(|cause| failure(ErrorCode::ReadFailed).caused_by(cause))?,
    );
    {
        let mut owner = lock(&inner.opening);
        if inner.closed.load(Ordering::Acquire) {
            return Ok(false);
        }
        *owner = Some(opening.clone());
    }
    let connected = Endpoint::of(&native.storage_root).and_then(|endpoint| {
        log::debug!("sign-in watch opening runtime connection");
        Connection::open_cancellable(&endpoint, &cohort, waiting.deadline(), opening.clone())
    });
    lock(&inner.opening).take();
    let connection = match connected {
        Ok(connection) => Arc::new(connection),
        Err(refusal) => {
            publish(inner, Ok(refused(&unavailable_code(&refusal))));
            return Ok(false);
        }
    };
    {
        let mut owner = lock(&inner.connection);
        if inner.closed.load(Ordering::Acquire) {
            connection.close();
            return Ok(false);
        }
        *owner = Some(connection.clone());
    }
    let events = connection.subscribe();
    log::debug!("sign-in watch runtime connection opened");
    let forward = wake;
    let forwarding = thread::Builder::new()
        .name("sign-in-watch-events".into())
        .spawn(move || {
            for event in events {
                let wake = match event {
                    Event::SignInChanged => Wake::Changed,
                    Event::Disconnected => Wake::Lost,
                    _ => continue,
                };
                let lost = matches!(wake, Wake::Lost);
                if forward.send(wake).is_err() || lost {
                    return;
                }
            }
        });
    let result = match &forwarding {
        Ok(_) => follow(inner, &connection, &wakes),
        Err(_) => Err(failure(ErrorCode::SpawnFailed)),
    };
    lock(&inner.connection).take();
    connection.close();
    if let Ok(forwarding) = forwarding {
        let _ = forwarding.join();
    }
    result.map(|()| true)
}

fn unavailable_code(refusal: &cadrumo_application::runtime_client::refusal::Refusal) -> String {
    use cadrumo_application::runtime_client::refusal::Refusal;
    match refusal {
        // Not serving the root yet, gone, or unreachable: the runtime is unavailable.
        Refusal::EndpointNotReady
        | Refusal::ConnectionClosed
        | Refusal::Unavailable
        | Refusal::Io(_) => "runtime_unavailable".to_owned(),
        other => other.code().to_owned(),
    }
}

/// Reads the observation and publishes it on every cue, until the connection
/// ends or the window closes.
fn follow(
    inner: &Inner,
    connection: &cadrumo_application::runtime_client::connection::Connection,
    wakes: &mpsc::Receiver<Wake>,
) -> Result<()> {
    let mut previous: Option<String> = None;
    loop {
        if inner.closed.load(Ordering::Acquire) {
            return Ok(());
        }
        match observe(connection) {
            Ok(mut observed) => {
                observed.status.ended = ended(connection, previous.as_deref(), &observed);
                previous.clone_from(&observed.profile_id);
                log::debug!("sign-in watch publishing observation");
                publish(inner, Ok(observed));
            }
            Err(refusal) => {
                publish(inner, Ok(refused(&unavailable_code(&refusal))));
                return Ok(());
            }
        }
        match wakes.recv() {
            Ok(Wake::Forced | Wake::Changed) => {}
            Ok(Wake::Lost) => {
                publish(inner, Ok(refused("runtime_unavailable")));
                return Ok(());
            }
            Ok(Wake::Stop) | Err(_) => return Ok(()),
        }
    }
}

/// Why the profile this connection last observed is no longer the selected
/// one, when the runtime says: it names no live profile by that identity.
fn ended(
    connection: &cadrumo_application::runtime_client::connection::Connection,
    previous: Option<&str>,
    observed: &Observed,
) -> Option<SignInEnd> {
    ended_by(previous, observed, |profile_id| {
        let deadline = cadrumo_application::runtime_client::timeout::TimeoutWait::new().deadline();
        connection
            .login_target(profile_id, deadline)
            .map(|named| named.is_some())
    })
}

/// `live` asks whether the runtime still names a live profile by an identity;
/// an unanswered ask says nothing about why the selection changed.
fn ended_by<E>(
    previous: Option<&str>,
    observed: &Observed,
    live: impl FnOnce(&str) -> std::result::Result<bool, E>,
) -> Option<SignInEnd> {
    let previous = previous?;
    if observed.profile_id.as_deref() == Some(previous) {
        return None;
    }
    matches!(live(previous), Ok(false)).then_some(SignInEnd::ProfileRemoved)
}

/// The selected profile, its label, its stored sign-in and the profiles on
/// this computer, each asked of the runtime, which also cues this connection
/// on every later change.
fn observe(
    connection: &cadrumo_application::runtime_client::connection::Connection,
) -> std::result::Result<Observed, cadrumo_application::runtime_client::refusal::Refusal> {
    let deadline = cadrumo_application::runtime_client::timeout::TimeoutWait::new().deadline();
    log::debug!("sign-in watch listing profiles");
    let listing = connection.profile_listing(deadline)?;
    let profiles = super::wire::profile_list(
        listing
            .profiles
            .into_iter()
            .map(|(name, active)| super::wire::Profile { name, active })
            .collect(),
        listing.complete,
    )
    .ok();
    log::debug!("sign-in watch reading active profile");
    let active = connection.active_profile(true, deadline)?;
    log::debug!("sign-in watch active profile read");
    let Some(profile_id) = active.selected_profile_id else {
        return Ok(Observed {
            sequence: 0,
            status: SignInStatus {
                supported: true,
                state: Presence::Absent,
                active_profile: None,
                runtime_available: true,
                reconnecting: None,
                ended: None,
                sign_out: None,
                expired: None,
                refusal: None,
            },
            profile_id: None,
            profiles,
        });
    };
    log::debug!("sign-in watch reading login target");
    let label = connection
        .login_target(&profile_id, deadline)?
        .map(|(_, label)| label);
    log::debug!("sign-in watch login target read");
    let status = connection.sign_in_status(&profile_id, true, deadline)?;
    log::debug!("sign-in watch stored status read");
    Ok(Observed {
        sequence: 0,
        status: SignInStatus {
            supported: true,
            state: presence(&status.presence),
            active_profile: label,
            runtime_available: true,
            reconnecting: None,
            ended: None,
            sign_out: status.sign_out.and_then(SignOutNotice::announced),
            expired: status.expired.as_ref().and_then(SignInExpiry::ended_by),
            refusal: None,
        },
        profile_id: Some(profile_id),
        profiles,
    })
}

fn presence(text: &str) -> Presence {
    match text {
        "present" => Presence::Present,
        "absent" => Presence::Absent,
        _ => Presence::Unknown,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_refusal_names_whether_the_runtime_is_there() {
        let gone = refused("runtime_unavailable");
        assert!(!gone.status.runtime_available);
        assert_eq!(gone.status.state, Presence::Unknown);
        assert_eq!(gone.status.refusal.unwrap().code, "runtime_unavailable");
        let untrusted = refused("runtime_peer_untrusted");
        assert!(untrusted.status.runtime_available && !untrusted.status.runtime_ready());
        assert_eq!(presence("present"), Presence::Present);
        assert_eq!(presence("absent"), Presence::Absent);
        assert_eq!(presence("whatever"), Presence::Unknown);
    }

    #[test]
    fn a_selection_that_ends_because_the_profile_is_gone_says_so_once() {
        let mut gone = refused("runtime_unavailable");
        gone.status.state = Presence::Absent;
        gone.profile_id = None;
        let asked = |live: bool| {
            move |id: &str| {
                assert_eq!(id, "removed-profile");
                Ok::<_, ()>(live)
            }
        };
        assert_eq!(
            ended_by(Some("removed-profile"), &gone, asked(false)),
            Some(SignInEnd::ProfileRemoved)
        );
        // Signed out elsewhere, or another profile selected: the profile lives.
        assert_eq!(ended_by(Some("removed-profile"), &gone, asked(true)), None);
        // The runtime could not say: no cause is named.
        assert_eq!(
            ended_by(Some("removed-profile"), &gone, |_| Err::<bool, ()>(())),
            None
        );
        // Nothing observed before, or the same profile still selected: nothing ended.
        assert_eq!(ended_by(None, &gone, asked(false)), None);
        let mut still = gone.clone();
        still.profile_id = Some("removed-profile".into());
        assert_eq!(
            ended_by(
                Some("removed-profile"),
                &still,
                |_| -> std::result::Result<bool, ()> {
                    unreachable!("an unchanged selection asks nothing")
                }
            ),
            None
        );
    }

    #[test]
    fn transport_refusals_read_as_an_unavailable_runtime_and_others_keep_their_code() {
        use cadrumo_application::runtime_client::refusal::Refusal;
        for refusal in [
            Refusal::EndpointNotReady,
            Refusal::ConnectionClosed,
            Refusal::Unavailable,
            Refusal::Io(std::io::ErrorKind::Other.into()),
        ] {
            assert_eq!(unavailable_code(&refusal), "runtime_unavailable");
        }
        assert_eq!(
            unavailable_code(&Refusal::VersionMismatch),
            "runtime_version_mismatch"
        );
        assert_eq!(
            unavailable_code(&Refusal::denied("profile_locked")),
            "profile_locked"
        );
    }

    #[tokio::test]
    async fn a_mutation_fences_observations_until_one_arrives_after_it() {
        let watch = Watch::new(Err(failure(ErrorCode::PackageUnavailable)));
        // No connection is made for this test: observations are published directly.
        watch.inner.started.store(true, Ordering::Release);
        let present = Observed {
            sequence: 1,
            status: SignInStatus {
                supported: true,
                state: Presence::Present,
                active_profile: Some("Ana".into()),
                runtime_available: true,
                reconnecting: None,
                ended: None,
                sign_out: None,
                expired: None,
                refusal: None,
            },
            profile_id: None,
            profiles: None,
        };
        publish(&watch.inner, Ok(present.clone()));
        assert_eq!(watch.current().await.unwrap(), present);
        let mutation = watch.mutation();
        let overlapping = watch.mutation();
        let current = watch.current();
        tokio::pin!(current);
        assert!(
            tokio::time::timeout(Duration::from_millis(10), &mut current)
                .await
                .is_err()
        );
        publish(&watch.inner, Ok(present.clone()));
        assert!(
            tokio::time::timeout(Duration::from_millis(10), &mut current)
                .await
                .is_err()
        );
        drop(mutation);
        publish(&watch.inner, Ok(present.clone()));
        assert!(
            tokio::time::timeout(Duration::from_millis(10), &mut current)
                .await
                .is_err()
        );
        drop(overlapping);
        assert!(
            watch.latest().is_err(),
            "an observation from before the mutation is stale"
        );
        assert!(
            tokio::time::timeout(Duration::from_millis(10), &mut current)
                .await
                .is_err()
        );
        let changed = watch.changed();
        let mut absent = present.clone();
        absent.sequence = 4;
        absent.status.state = Presence::Absent;
        let waiting = {
            let expected = absent.clone();
            async move { assert_eq!(current.await.unwrap(), expected) }
        };
        let publishing = async {
            tokio::task::yield_now().await;
            publish(&watch.inner, Ok(absent.clone()));
        };
        tokio::join!(waiting, publishing);
        changed.await;
        assert_eq!(watch.latest().unwrap(), absent);
    }

    #[test]
    fn unchanged_runtime_values_still_advance_the_observation_generation() {
        let watch = Watch::new(Err(failure(ErrorCode::PackageUnavailable)));
        let observed = refused("runtime_unavailable");
        publish(&watch.inner, Ok(observed.clone()));
        let before = watch.latest().unwrap();
        publish(&watch.inner, Ok(observed));
        let after = watch.latest().unwrap();
        assert_eq!(before.status, after.status);
        assert_eq!(before.profile_id, after.profile_id);
        assert!(after.sequence > before.sequence);
        assert_ne!(before, after, "a restore pinned before the update is stale");
    }

    #[tokio::test]
    async fn a_mutation_wait_preserves_observer_failures_and_close_cancellation() {
        for close in [false, true] {
            let watch = Watch::new(Err(failure(ErrorCode::PackageUnavailable)));
            watch.inner.started.store(true, Ordering::Release);
            let mutation = watch.mutation();
            let current = watch.current();
            tokio::pin!(current);
            assert!(
                tokio::time::timeout(Duration::from_millis(10), &mut current)
                    .await
                    .is_err()
            );
            if close {
                watch.request_close();
                let error = tokio::time::timeout(Duration::from_secs(1), &mut current)
                    .await
                    .unwrap()
                    .unwrap_err();
                assert_eq!(error.code, closing().code);
                drop(mutation);
            } else {
                drop(mutation);
                publish(&watch.inner, Err(failure(ErrorCode::ReadFailed)));
                let error = tokio::time::timeout(Duration::from_secs(1), &mut current)
                    .await
                    .unwrap()
                    .unwrap_err();
                assert_eq!(error.code, ErrorCode::ReadFailed);
            }
        }
    }

    #[test]
    fn a_watch_without_a_runtime_description_reports_that_and_stops_when_closed() {
        let watch = Watch::new(Err(failure(ErrorCode::PackageUnavailable)));
        let mut receiver = watch.inner.snapshot.subscribe();
        watch.start();
        // The first attempt publishes the description's own failure.
        let deadline = std::time::Instant::now() + Duration::from_secs(5);
        while receiver.borrow_and_update().value.is_none() {
            assert!(
                std::time::Instant::now() < deadline,
                "no observation was published"
            );
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(
            watch.latest().unwrap_err().code,
            ErrorCode::PackageUnavailable
        );
        watch.close();
        assert!(lock(&watch.inner.worker).is_none());
    }
}
