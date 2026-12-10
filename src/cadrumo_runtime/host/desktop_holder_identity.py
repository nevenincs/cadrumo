"""Verify native desktop window image and runtime ancestry."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from cadrumo_client.contracts.contracts import ByteChannel, RefusalCode, RefusalError
from cadrumo_client.contracts.profile_access import ProfileLogin
from cadrumo_client.contracts.service_access import InstalledServiceDescriptor, NativeServiceVerifier, PeerClass
from cadrumo_client.contracts.transport import ConnectionContext

if TYPE_CHECKING:
    from ..adapters.service_verification import NativeProcessIdentity


_MAXIMUM_ANCESTRY_DEPTH = 32


# The argument that starts the desktop image as one of its roles; the window has none.
_ROLE_ARGUMENT = "--role"


class DesktopImageMatcher(Protocol):
    """The one verifier question a desktop window's admission asks."""

    def installed_parent_image_matches(self, image_path: str, descriptor_path: str, image_digest: str) -> bool:
        """Whether ``image_path`` is the package's ``descriptor_path`` image with ``image_digest``."""
        ...


def _desktop_image_listed(verifier: DesktopImageMatcher, image: str, descriptor: InstalledServiceDescriptor) -> bool:
    return any(
        verifier.installed_parent_image_matches(image, item.launch_image, item.image_digest)
        for item in descriptor.allowed_parent_images
    )


def desktop_window_peer(
    verifier: DesktopImageMatcher,
    context: ConnectionContext,
    channel: ByteChannel,
    descriptor: InstalledServiceDescriptor,
) -> NativeProcessIdentity | None:
    """Return the peer's process identity when it is the installed desktop image itself, connected from its window.

    The desktop window holds its own runtime connection. It is admitted as the
    desktop application on the same evidence its hold child's parent was: the
    peer runs one of the images the package names as a desktop, by exact bytes,
    and was not started by this runtime. A role argument makes the image one of
    the runtime's own children, never the window. The identity is read twice
    and returned only when both readings agree.
    """
    from ..adapters.service_verification import channel_peer_image, native_process_arguments, native_process_identity

    pid, owner = context.peer.process_id, context.peer.os_owner_id
    if pid is None or context.peer != channel.peer or not descriptor.allowed_parent_images:
        return None
    try:
        identity = native_process_identity(pid, owner)
        image = channel_peer_image(channel)
        if image is None or Path(image).resolve() != Path(identity.image).resolve():
            return None
        if not _desktop_image_listed(verifier, identity.image, descriptor):
            return None
        if native_process_arguments(pid, owner)[:1] == (_ROLE_ARGUMENT,):
            return None
        if descends_from_this_runtime(identity, owner):
            return None
        return identity if native_process_identity(pid, owner) == identity else None
    except (RefusalError, OSError):
        return None


def process_identity_live(identity: NativeProcessIdentity, owner: str) -> bool:
    """Whether the process incarnation ``identity`` names is still running under ``owner``.

    A process that ended, or whose id now names a younger process, is no longer
    the one that was verified.
    """
    from ..adapters.service_verification import native_process_identity

    try:
        return native_process_identity(identity.pid, owner) == identity
    except (RefusalError, OSError):
        return False


@dataclass(frozen=True, slots=True)
class ApplicationAttachment:
    """The desktop application a connection attached as, held for as long as that connection is open.

    The attach grants no session, no profile and no sign-in. It holds the
    desktop process's identity so that what depends on the attach can ask
    whether that process still lives.
    """

    context: ConnectionContext
    identity: NativeProcessIdentity

    def live(self) -> bool:
        """Whether the attached desktop process is still the one that attached."""
        return process_identity_live(self.identity, self.context.peer.os_owner_id)


def development_application_attach(context: ConnectionContext, channel: ByteChannel) -> ApplicationAttachment:
    """Hold a same-owner peer as the desktop application on a development root, without the image check."""
    from ..adapters.native_peer import require_live_native_peer
    from ..adapters.service_verification import native_process_identity

    pid, owner = context.peer.process_id, context.peer.os_owner_id
    if pid is None or context.peer != channel.peer:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="application_attach_unverified")
    try:
        identity = native_process_identity(pid, owner)
        require_live_native_peer(channel)
        if native_process_identity(pid, owner) != identity:
            raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="application_attach_unverified")
    except OSError:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="application_attach_unverified") from None
    return ApplicationAttachment(context, identity)


def verify_application_attach(
    context: ConnectionContext,
    channel: ByteChannel,
    descriptor: InstalledServiceDescriptor | None,
    verifier: DesktopImageMatcher,
) -> ApplicationAttachment:
    """Require the installed desktop window on this connection and return what the attach holds.

    The attach takes only the desktop-window evidence: the hold child's
    parentage and the development password path never attach. The development
    form is :func:`development_application_attach`, chosen by the caller.
    """
    if descriptor is None:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="application_attach_descriptor_absent")
    identity = desktop_window_peer(verifier, context, channel, descriptor)
    if identity is None:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="application_attach_unverified")
    return ApplicationAttachment(context, identity)


def descends_from_this_runtime(process: NativeProcessIdentity, owner: str) -> bool:
    """Whether this runtime started ``process``, directly or through its own children.

    The runtime's workers run the same image as the desktop, so a desktop holder must not
    trace back to this process. A chain that ends, leaves the owner, or reaches a parent born
    after its child (a reused id) no longer leads back here; one too deep to follow is refused.
    """
    from ..adapters.service_verification import native_process_identity

    runtime = os.getpid()
    current = process
    for _ in range(_MAXIMUM_ANCESTRY_DEPTH):
        if current.pid == runtime:
            return True
        if current.parent_pid in (0, current.pid):
            return False
        try:
            parent = native_process_identity(current.parent_pid, owner)
        except (RefusalError, OSError):
            return False
        if parent.born > current.born:
            return False
        current = parent
    return True


def require_desktop_parent(
    verifier: DesktopImageMatcher, child: NativeProcessIdentity, owner: str, descriptor: InstalledServiceDescriptor
) -> None:
    """Require the exact non-runtime desktop parent in refusal order."""
    from ..adapters.service_verification import native_process_identity

    parent = native_process_identity(child.parent_pid, owner)
    if parent.born > child.born:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="desktop_holder_parent_born_after_child")
    if not any(
        verifier.installed_parent_image_matches(parent.image, item.launch_image, item.image_digest)
        for item in descriptor.allowed_parent_images
    ):
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="desktop_holder_parent_image_unlisted")
    if native_process_identity(parent.pid, owner) != parent:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="desktop_holder_parent_identity_changed")
    if descends_from_this_runtime(parent, owner):
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="desktop_holder_started_by_runtime")


def verify_desktop_holder(
    context: ConnectionContext,
    channel: ByteChannel,
    request: ProfileLogin,
    descriptor: InstalledServiceDescriptor | None,
    root: Path,
    storage_identity: str,
    verifier: NativeServiceVerifier,
) -> PeerClass:
    """Require installed desktop identity or the explicit development password path, and return the peer's class.

    Only the desktop window itself, or the development form on a runtime with no
    desktop descriptor serving a marked development root, is the desktop
    application. A hold child admitted by its desktop parentage, and the
    development password path while a descriptor exists, are local clients.
    """
    from ..adapters.service_verification import native_process_identity
    from ..application.development_root import verify_development_root

    development_password = (
        request.method == "password" and not request.persist_receipt and verify_development_root(root, storage_identity)
    )
    if descriptor is None:
        if development_password and context.peer.process_id is not None:
            native_process_identity(context.peer.process_id, context.peer.os_owner_id)
            return PeerClass.DESKTOP_APPLICATION
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="desktop_holder_descriptor_absent")
    if desktop_window_peer(verifier, context, channel, descriptor) is not None:
        return PeerClass.DESKTOP_APPLICATION
    if verifier.verify_service(context, channel, descriptor) is None:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED, check="desktop_holder_unverified")
    child = native_process_identity(cast(int, context.peer.process_id), context.peer.os_owner_id)
    if development_password:
        return PeerClass.LOCAL_CLIENT
    require_desktop_parent(verifier, child, context.peer.os_owner_id, descriptor)
    return PeerClass.LOCAL_CLIENT
