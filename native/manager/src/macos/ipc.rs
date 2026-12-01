//! Owner/session-qualified Unix sockets for the closed manager protocol.
#![allow(unsafe_code)]

mod socket;
use super::{
    login::{Login, Session},
    process::{Identity, Process},
};
use crate::ipc::{
    Request, Response, decode,
    framing::{Frame, encode, write_some},
};
use socket::{Directory, NamespaceClaim, Socket, configure, connect_now};
use std::{
    fs, io,
    os::unix::net::UnixStream,
    path::{Path, PathBuf},
    sync::Arc,
    thread,
    time::{Duration, Instant},
};

const TIMEOUT: Duration = Duration::from_secs(2);
const POLL: Duration = Duration::from_millis(10);

/// One native session's namespace capability, acquired before binding IPC.
pub(crate) struct SessionClaim {
    namespace: Arc<NamespaceClaim>,
    session: Session,
    manager_id: String,
    owner: Peer,
}

impl SessionClaim {
    pub(crate) fn acquire(manager_id: &str, patience: Duration) -> io::Result<Option<Self>> {
        Self::acquire_in(Directory::installed(true)?, manager_id, patience)
    }

    /// Acquires in a namespace the caller owns beneath `base`.
    #[cfg(feature = "fixture-test-mode")]
    pub(crate) fn acquire_beneath(
        base: &Path,
        manager_id: &str,
        patience: Duration,
    ) -> io::Result<Option<Self>> {
        Self::acquire_in(Directory::beneath(base)?, manager_id, patience)
    }

    fn acquire_in(
        directory: Directory,
        manager_id: &str,
        patience: Duration,
    ) -> io::Result<Option<Self>> {
        let process = Process::open(std::process::id())?;
        let session = Login::open()?.current(&process)?;
        let owner = Peer {
            identity: process.identity()?.clone(),
            process,
            stream: None,
        };
        owner.revalidate(&session)?;
        let name = crate::manager_socket::darwin(
            manager_id,
            &session.uid().to_string(),
            &session.id().to_string(),
        )?;
        let Some(namespace) = NamespaceClaim::acquire(directory, &name, patience)? else {
            return Ok(None);
        };
        owner.revalidate(&session)?;
        Ok(Some(Self {
            namespace,
            session,
            manager_id: manager_id.to_owned(),
            owner,
        }))
    }

    /// Binds the listener under the name this claim was acquired for.
    fn bind_socket(&self, session: &Session) -> io::Result<Socket> {
        self.owner.revalidate(&self.session)?;
        let expected = crate::manager_socket::darwin(
            &self.manager_id,
            &session.uid().to_string(),
            &session.id().to_string(),
        )?;
        if self.session != *session || self.namespace.name() != expected {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        Socket::bind_claim(Arc::clone(&self.namespace))
    }
}

struct Peer {
    process: Process,
    identity: Identity,
    stream: Option<UnixStream>,
}

impl Peer {
    fn inspect(stream: &UnixStream, session: &Session, images: &[PathBuf]) -> io::Result<Self> {
        let (process, observed) = Login::open()?.peer(stream)?;
        let identity = process.identity()?.clone();
        if observed != *session || !images.contains(&identity.image) {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        let peer = Self {
            process,
            identity,
            stream: Some(stream.try_clone()?),
        };
        peer.revalidate(session)?;
        Ok(peer)
    }

    fn revalidate(&self, session: &Session) -> io::Result<()> {
        let login = Login::open()?;
        let observed = match &self.stream {
            Some(stream) => login.capture_peer(stream, &self.process)?,
            None => login.current(&self.process)?,
        };
        if observed != *session || self.process.identity()? != &self.identity {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        Ok(())
    }
}

enum State {
    Reading {
        stream: UnixStream,
        peer: Peer,
        frame: Frame,
        deadline: Instant,
    },
    Writing {
        stream: UnixStream,
        peer: Peer,
        bytes: Vec<u8>,
        written: usize,
        deadline: Instant,
    },
}

/// One bounded connection at a time; polling never waits for socket I/O.
pub struct Server {
    socket: Socket,
    state: Option<State>,
    session: Session,
    images: Vec<PathBuf>,
    manager: PathBuf,
    owner: Peer,
}

/// The package's exact canonical manager image, and every image the package
/// runs a manager core in: the manager itself and each present desktop host.
fn package_images(package: &Path) -> io::Result<(PathBuf, Vec<PathBuf>)> {
    let contract: cadrumo_application::installation::DiscoveryContract =
        serde_json::from_str(crate::contract::INSTALLATION_CONTRACT).map_err(io::Error::other)?;
    let manager = fs::canonicalize(
        contract
            .manager_member()
            .map_err(io::Error::other)?
            .under(package),
    )?;
    let mut images = vec![manager.clone()];
    for image in contract
        .layout
        .application_images
        .iter()
        .filter(|image| image.target == "desktop-host-build")
    {
        let leaf = format!("{}{}", image.name, contract.layout.entrypoint_suffix);
        let member = cadrumo_application::value::RelativePath::new(if image.placement == "." {
            leaf
        } else {
            format!("{}/{leaf}", image.placement)
        })
        .map_err(io::Error::other)?;
        let path = member.under(package);
        if path.is_file() {
            images.push(fs::canonicalize(path)?);
        }
    }
    Ok((manager, images))
}

impl Server {
    /// Package admission and the session lock precede this call. Only the
    /// package's manager image binds here.
    pub fn bind_installed(
        package: &Path,
        session_lock: &crate::session::instance::SessionLock,
    ) -> io::Result<Self> {
        let (manager, images) = package_images(package)?;
        if manager != fs::canonicalize(std::env::current_exe()?)? {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        Self::bind(manager, images, session_lock)
    }

    /// Binds for a desktop that hosts the manager core itself: this process must
    /// run one of the package's own desktop host images, by exact canonical path.
    pub fn bind_embedded(
        package: &Path,
        session_lock: &crate::session::instance::SessionLock,
    ) -> io::Result<Self> {
        let (manager, images) = package_images(package)?;
        let current = fs::canonicalize(std::env::current_exe()?)?;
        if current == manager || !images.contains(&current) {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        Self::bind(manager, images, session_lock)
    }

    fn bind(
        manager: PathBuf,
        images: Vec<PathBuf>,
        session_lock: &crate::session::instance::SessionLock,
    ) -> io::Result<Self> {
        let process = Process::open(std::process::id())?;
        let session = Login::open()?.current(&process)?;
        let owner = Peer {
            identity: process.identity()?.clone(),
            process,
            stream: None,
        };
        owner.revalidate(&session)?;
        let socket = session_lock.macos().bind_socket(&session)?;
        Ok(Self {
            socket,
            state: None,
            session,
            images,
            manager,
            owner,
        })
    }

    /// The held peer is exposed to cutover admission; a request PID is never authority.
    pub fn poll(
        &mut self,
        mut handle: impl FnMut(&Process, Request) -> Response,
    ) -> io::Result<()> {
        self.owner.revalidate(&self.session)?;
        self.socket.verify()?;
        for _ in 0..4 {
            if self.state.is_none() {
                let (stream, _) = match self.socket.listener.accept() {
                    Ok(connection) => connection,
                    Err(error)
                        if matches!(
                            error.kind(),
                            io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
                        ) =>
                    {
                        break;
                    }
                    Err(error) => return Err(error),
                };
                configure(&stream)?;
                let Ok(peer) = Peer::inspect(&stream, &self.session, &self.images) else {
                    continue;
                };
                self.state = Some(State::Reading {
                    stream,
                    peer,
                    frame: Frame::new(),
                    deadline: Instant::now() + TIMEOUT,
                });
            }
            let state = self.state.take().ok_or(io::ErrorKind::BrokenPipe)?;
            match self.advance(state, &mut handle) {
                Ok((next, progressed)) => {
                    self.state = next;
                    if !progressed {
                        break;
                    }
                }
                Err(_) => break,
            }
        }
        Ok(())
    }

    fn advance(
        &self,
        state: State,
        handle: &mut impl FnMut(&Process, Request) -> Response,
    ) -> io::Result<(Option<State>, bool)> {
        self.socket.verify()?;
        match state {
            State::Reading {
                mut stream,
                peer,
                mut frame,
                deadline,
            } => {
                if Instant::now() >= deadline {
                    return Err(io::ErrorKind::TimedOut.into());
                }
                peer.revalidate(&self.session)?;
                let Some(bytes) = frame.read(&mut stream)? else {
                    return Ok((
                        Some(State::Reading {
                            stream,
                            peer,
                            frame,
                            deadline,
                        }),
                        false,
                    ));
                };
                let request = decode(&bytes)?;
                // Only Windows hosts an agent service that may demand the local AI server.
                if matches!(request, Request::DemandLocalAi { .. })
                    || (matches!(request, Request::SuccessorReady { .. })
                        && peer.identity.image != self.manager)
                {
                    return Err(io::ErrorKind::PermissionDenied.into());
                }
                peer.revalidate(&self.session)?;
                let response = handle(&peer.process, request);
                let bytes = encode(&serde_json::to_vec(&response).map_err(io::Error::other)?)?;
                Ok((
                    Some(State::Writing {
                        stream,
                        peer,
                        bytes,
                        written: 0,
                        deadline,
                    }),
                    true,
                ))
            }
            State::Writing {
                mut stream,
                peer,
                bytes,
                mut written,
                deadline,
            } => {
                if Instant::now() >= deadline {
                    return Err(io::ErrorKind::TimedOut.into());
                }
                peer.revalidate(&self.session)?;
                if write_some(&mut stream, &bytes, &mut written)? {
                    Ok((None, true))
                } else {
                    Ok((
                        Some(State::Writing {
                            stream,
                            peer,
                            bytes,
                            written,
                            deadline,
                        }),
                        false,
                    ))
                }
            }
        }
    }
}

/// Bounded client exchange with the manager of `manager_id`; authenticate the
/// manager before transmitting a request.
pub fn request(manager_id: &str, manager: &Path, request: &Request) -> io::Result<Response> {
    request_any(manager_id, &[fs::canonicalize(manager)?], request)
}

/// Bounded client exchange with whichever image of `package` hosts the session's
/// manager core for `manager_id`: its manager, or a desktop running the core itself.
/// The peer is admitted only at one of those exact canonical images, owner and session.
pub fn request_host(manager_id: &str, package: &Path, request: &Request) -> io::Result<Response> {
    let (_, images) = package_images(package)?;
    request_any(manager_id, &images, request)
}

fn request_any(manager_id: &str, images: &[PathBuf], request: &Request) -> io::Result<Response> {
    let owner = Process::open(std::process::id())?;
    let session = Login::open()?.current(&owner)?;
    let directory = Directory::installed(false)?;
    let name = crate::manager_socket::darwin(
        manager_id,
        &session.uid().to_string(),
        &session.id().to_string(),
    )?;
    let identity = directory.private_socket(&name)?;
    let deadline = Instant::now() + TIMEOUT;
    let mut stream = loop {
        match connect_now(&directory.leaf(&name)) {
            Ok(stream) => break stream,
            Err(error) if error.kind() == io::ErrorKind::WouldBlock => {}
            Err(error) => return Err(error),
        }
        if Instant::now() >= deadline {
            return Err(io::ErrorKind::TimedOut.into());
        }
        thread::sleep(POLL);
    };
    if directory.private_socket(&name)? != identity {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    let peer = Peer::inspect(&stream, &session, images)?;
    let bytes = serde_json::to_vec(request).map_err(io::Error::other)?;
    decode(&bytes)?;
    let bytes = encode(&bytes)?;
    let mut written = 0;
    let mut frame = Frame::new();
    loop {
        if Instant::now() >= deadline {
            return Err(io::ErrorKind::TimedOut.into());
        }
        if Login::open()?.current(&owner)? != session {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        if directory.private_socket(&name)? != identity {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        peer.revalidate(&session)?;
        if written != bytes.len() {
            write_some(&mut stream, &bytes, &mut written)?;
        } else if let Some(bytes) = frame.read(&mut stream)? {
            peer.revalidate(&session)?;
            if directory.private_socket(&name)? != identity {
                return Err(io::ErrorKind::PermissionDenied.into());
            }
            let response: Response = serde_json::from_slice(&bytes).map_err(io::Error::other)?;
            if response.schema != 1 {
                return Err(io::ErrorKind::InvalidData.into());
            }
            return Ok(response);
        }
        thread::sleep(POLL);
    }
}
