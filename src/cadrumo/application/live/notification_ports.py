"""Application-owned ports and DTOs for live notifications.

The live notification service consumes these structural ports. Concrete sede,
and persistence adapters are assembled by an entrypoint instead of
being imported by the application service.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final, Literal, Protocol

from pydantic import BaseModel, Field, NonNegativeInt

from ...core.config import Settings
from ...core.identity.aeat_certificado import AeatCertificadoId
from ...core.models import STRICT_FROZEN_CONFIG
from ..auth.session_types import AeatSession
from .snapshot_base import PagedSnapshotRepository

#: The AEAT's own word in its kind column for what access, or ten days without
#: it, notifies, and the two values readings stored before kept for it.
_NOTIFIED_BY_ACCESS: Final = frozenset({"notificación", "notificacion", "pendiente"})


def notified_by_access(tipo: str) -> bool:
    """Tell whether the AEAT's kind column says that opening the message notifies it.

    Only the column is read, never the subject. Any other kind claims nothing.
    """
    return tipo.strip().casefold() in _NOTIFIED_BY_ACCESS


class RemoteNotification(BaseModel):
    """Application DTO for one observed AEAT notification row.

    The Sede adapter owns its scraped DTO and translates it to this record before
    the row enters application orchestration or encrypted custody.

    ``tipo`` and ``concepto`` are the AEAT's own column texts, unread and
    unchanged, and empty when the AEAT leaves the column empty. ``titular_nif``
    is empty when the AEAT names no holder. A reading stored before keeps the
    word it recorded for the kind.
    """

    model_config = STRICT_FROZEN_CONFIG

    certificado_id: AeatCertificadoId
    tipo: str = Field(max_length=256)
    concepto: str = Field(default="", max_length=4000)
    titular_nif: str = Field(max_length=32)
    titular_nombre: str = Field(max_length=256)
    destinatario_nif: str = Field(max_length=32)
    destinatario_nombre: str = Field(max_length=256)
    fecha_emision: date
    fecha_notificacion: date | None = None
    modo_notificacion: str | None = Field(default=None, max_length=256)
    leida: bool | None = None
    source_url: str = Field(min_length=1)
    mode: Literal["read"] = "read"


class NotificationsSnapshot(BaseModel):
    """Application DTO for one read-only notifications query result."""

    model_config = STRICT_FROZEN_CONFIG

    rows: tuple[RemoteNotification, ...]
    #: How many items AEAT says it lists; ``None`` when it does not say.
    listed_total: NonNegativeInt | None = None
    captured_at: datetime
    source_url: str = Field(min_length=1)
    mode: Literal["read"] = "read"


class LiveSignedInBrowser(Protocol):
    """One verified AEAT session and the browser already open on it.

    A stage that receives one reads in that browser with that session instead
    of proving the session and starting a browser of its own.
    """

    @property
    def session(self) -> AeatSession:
        """Return the session the sign-in gate and the provider probe have verified."""
        ...

    @property
    def settings(self) -> Settings:
        """Return the settings the session was verified under."""
        ...


class NotificationSnapshotQueryProtocol(Protocol):
    """Read the authenticated notification surface and translate its result."""

    async def fetch(
        self, session: AeatSession, *, settings: Settings, browser: LiveSignedInBrowser | None = None
    ) -> NotificationsSnapshot:
        """Return one application-owned notifications snapshot, read in ``browser`` when one is open."""
        ...

    def open_browser(
        self, session: AeatSession, *, settings: Settings
    ) -> AbstractAsyncContextManager[LiveSignedInBrowser]:
        """Open one browser on ``session`` that the register read and its documents share."""
        ...


NotificationSnapshotRepositoryFactory = Callable[[str], PagedSnapshotRepository[Any]]


@dataclass(frozen=True, slots=True)
class NotificationDocumentsPull:
    """What became of the documents of one register reading, each message counted once.

    Attributes:
        stored: Messages whose PDF this pull downloaded and stored.
        already_held: Messages whose PDF was stored before; AEAT was not asked again.
        not_read: Messages AEAT does not report as read. Their documents are
            never requested: only the person may open them.
        failed: Read messages whose PDF could not be downloaded this time.
    """

    stored: tuple[AeatCertificadoId, ...] = ()
    already_held: tuple[AeatCertificadoId, ...] = ()
    not_read: tuple[AeatCertificadoId, ...] = ()
    failed: tuple[AeatCertificadoId, ...] = ()


class NotificationHeldDocumentProtocol(Protocol):
    """Which message a stored document belongs to and where its bytes are kept."""

    @property
    def certificado_id(self) -> AeatCertificadoId:
        """Return the message the document was served for."""
        ...

    @property
    def attachment_id(self) -> str:
        """Return the stored bytes' content address."""
        ...

    @property
    def byte_size(self) -> int:
        """Return the size of the stored PDF."""
        ...


class NotificationDocumentsProtocol(Protocol):
    """Custody of message documents as the register capture and the message list use it."""

    async def pull_missing(
        self,
        *,
        bucket_id: str,
        session: AeatSession,
        rows: tuple[RemoteNotification, ...],
        browser: LiveSignedInBrowser,
        effect_guard: Callable[[], AbstractAsyncContextManager[None]] | None,
    ) -> NotificationDocumentsPull:
        """Download and store the document of every read message not held yet."""
        ...

    def list_documents(self, *, bucket_id: str) -> tuple[NotificationHeldDocumentProtocol, ...]:
        """Return every stored document of the bucket."""
        ...


@dataclass(frozen=True, slots=True)
class NotificationsPorts:
    """Required live-query and bucket-persistence capabilities for notifications."""

    snapshot_query: NotificationSnapshotQueryProtocol
    snapshot_repository_factory: NotificationSnapshotRepositoryFactory
    documents: NotificationDocumentsProtocol


class NotificationRowProtocol(Protocol):
    """The notification-row facts needed by the custody use case."""

    @property
    def certificado_id(self) -> AeatCertificadoId:
        """Execute this public contract operation."""
        ...

    @property
    def tipo(self) -> str:
        """Execute this public contract operation."""
        ...

    @property
    def fecha_emision(self) -> date:
        """Execute this public contract operation."""
        ...

    @property
    def leida(self) -> bool | None:
        """Execute this public contract operation."""
        ...


class NotificationDocumentProtocol(Protocol):
    """The in-memory document facts needed by the custody use case."""

    @property
    def certificado_id(self) -> AeatCertificadoId:
        """Execute this public contract operation."""
        ...

    @property
    def pdf_bytes(self) -> bytes:
        """Execute this public contract operation."""
        ...

    @property
    def pdf_sha256(self) -> str:
        """Execute this public contract operation."""
        ...

    @property
    def source_url(self) -> object:
        """Execute this public contract operation."""
        ...


# The adapter signatures carry concrete session/row types. ``...`` keeps the
# application port independent of those adapter classes while still requiring
# the callable shape at runtime.
NotificationContentGuard = Callable[..., None]
NotificationDocumentFetcher = Callable[..., Awaitable[NotificationDocumentProtocol]]


__all__ = [
    "LiveSignedInBrowser",
    "NotificationContentGuard",
    "NotificationDocumentFetcher",
    "NotificationDocumentProtocol",
    "NotificationDocumentsProtocol",
    "NotificationDocumentsPull",
    "NotificationHeldDocumentProtocol",
    "NotificationRowProtocol",
    "NotificationSnapshotQueryProtocol",
    "NotificationSnapshotRepositoryFactory",
    "NotificationsPorts",
    "NotificationsSnapshot",
    "RemoteNotification",
    "notified_by_access",
]
