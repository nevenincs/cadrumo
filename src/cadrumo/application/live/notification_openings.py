"""What the person accepted before Cadrumo opened one unread AEAT message, and what came of it.

Opening an unread message at the AEAT is the act that notifies the taxpayer.
Only the person may decide it, for one message, after accepting a notice that
names that effect. The acceptance is written before the message is opened and
is kept with the message, so what was accepted, when and in which words can be
shown later.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final, Protocol

from pydantic import BaseModel, Field, model_validator

from ...core.config import Settings
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...core.identity.aeat_certificado import AeatCertificadoId
from ...core.identity.bucket import BucketId
from ...core.models import STRICT_FROZEN_CONFIG
from ..auth.session_types import AeatSession
from .errors import LiveApplicationInputError
from .notification_ports import NotificationDocumentProtocol, RemoteNotification, notified_by_access
from .snapshot_base import SnapshotNotFoundError, SnapshotRepository

ACCESS_NOTICE_VERSION: Final = "1"
"""The version of the legal notice's text. Any change to the words of any language raises it."""

_NOTICE_KEYS: Final = (
    "desktop.aeat_sync.messages.notice.act",
    "desktop.aeat_sync.messages.notice.effect",
    "desktop.aeat_sync.messages.notice.periods",
    "desktop.aeat_sync.messages.notice.acceptance",
)


def access_notice_text(language: OutputLanguage) -> str:
    """Return the notice in ``language`` in the words the desktop shows, one paragraph per line."""
    return "\n".join(tr(key, locale=language.value) for key in _NOTICE_KEYS)


class NotificationOpeningOutcome(StrEnum):
    """What came of opening one message after the person accepted the notice."""

    #: The AEAT served the message and its PDF is stored.
    OPENED = "opened"
    #: The AEAT page was not the one this act was built for, so nothing was
    #: pressed and the message is as it was.
    PAGE_NOT_RECOGNISED = "page_not_recognised"
    #: The message may have been opened at the AEAT, and no PDF was stored.
    UNKNOWN = "unknown"


class NotificationOpening(BaseModel):
    """One acceptance and the attempt it was spent on."""

    model_config = STRICT_FROZEN_CONFIG

    accepted_at: datetime
    notice_version: str = Field(min_length=1, max_length=16)
    language: OutputLanguage
    notice_text: str = Field(min_length=1)
    outcome: NotificationOpeningOutcome


class NotificationOpeningRecord(BaseModel):
    """Every acceptance given for one message, the oldest first."""

    model_config = STRICT_FROZEN_CONFIG

    certificado_id: AeatCertificadoId
    bucket_id: BucketId
    openings: tuple[NotificationOpening, ...] = Field(min_length=1)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _nothing_follows_an_opened_message(self) -> NotificationOpeningRecord:
        if any(opening.outcome is NotificationOpeningOutcome.OPENED for opening in self.openings[:-1]):
            raise ValueError("a message that was opened is not opened again")
        return self

    @property
    def snapshot_id(self) -> str:
        """Return the record's storage address, which is its message."""
        return self.certificado_id

    @property
    def last(self) -> NotificationOpening:
        """Return the newest attempt."""
        return self.openings[-1]


class NotificationOpeningNotFoundError(SnapshotNotFoundError):
    """Raised when no acceptance is stored for the requested message."""


type NotificationOpeningRepositoryFactory = Callable[[str], SnapshotRepository[NotificationOpeningRecord]]


def notification_opening_object_key(bucket_id: str, certificado_id: str) -> str:
    """Build the secure-object key of one message's acceptances."""
    trimmed_bucket, trimmed_certificado = bucket_id.strip(), certificado_id.strip()
    if not trimmed_bucket:
        raise LiveApplicationInputError(translated_message="application.live.notifications.errors.bucket_id_blank")
    if not trimmed_certificado:
        raise LiveApplicationInputError(translated_message="application.live.notifications.errors.certificado_id_blank")
    return f"notification-opening:{trimmed_bucket}:{trimmed_certificado}"


def stored_opening(
    repository: SnapshotRepository[NotificationOpeningRecord], certificado_id: str
) -> NotificationOpeningRecord | None:
    """Return the acceptances stored for one message, or ``None``."""
    try:
        return repository.load(certificado_id)
    except NotificationOpeningNotFoundError:
        return None


def may_be_opened(
    row: RemoteNotification, *, listed_at: datetime, held: bool, record: NotificationOpeningRecord | None
) -> bool:
    """Tell whether the person may open ``row`` from Cadrumo, as the newest register reading shows it.

    It must still wait to be opened: the notice says that opening it notifies
    the person, which is not true of one the AEAT already counts as notified.
    An attempt whose outcome is unknown closes the message until a newer
    reading shows it still waiting, because it may have been opened.
    """
    if held or row.leida is True or row.fecha_notificacion is not None or not notified_by_access(row.tipo):
        return False
    if record is None:
        return True
    match record.last.outcome:
        case NotificationOpeningOutcome.OPENED:
            return False
        case NotificationOpeningOutcome.UNKNOWN:
            return listed_at > record.last.accepted_at
        case NotificationOpeningOutcome.PAGE_NOT_RECOGNISED:
            return True


class NotificationAccessPage(Protocol):
    """The AEAT page of one unread message, recognised and with nothing pressed."""

    async def press(self) -> NotificationDocumentProtocol | None:
        """Press the AEAT's own control once and return the document it serves.

        This is the act that notifies the person. ``None`` means nothing was
        sent, so the message is as it was. An error means it may have been
        opened. It is never pressed a second time.
        """
        ...


class NotificationAccessPages(Protocol):
    """Open the AEAT page of an unread message without opening the message."""

    @property
    def available(self) -> bool:
        """Whether the page of an unread message is known, so that it can be recognised."""
        ...

    def open_page(
        self, session: AeatSession, row: RemoteNotification, *, settings: Settings
    ) -> AbstractAsyncContextManager[NotificationAccessPage | None]:
        """Yield the recognised page, or ``None`` when it is not the page this act was built for."""
        ...


@dataclass(frozen=True, slots=True)
class NotificationOpeningPorts:
    """The stored acceptances and the AEAT page they are given for."""

    repository_factory: NotificationOpeningRepositoryFactory
    pages: NotificationAccessPages


class NotificationOpeningPortsFactory(Protocol):
    """Compose the opening ports under the profile that is open."""

    def __call__(self) -> NotificationOpeningPorts:
        """Return the ports of the active profile."""
        ...


__all__ = [
    "ACCESS_NOTICE_VERSION",
    "NotificationAccessPage",
    "NotificationAccessPages",
    "NotificationOpening",
    "NotificationOpeningNotFoundError",
    "NotificationOpeningOutcome",
    "NotificationOpeningPorts",
    "NotificationOpeningPortsFactory",
    "NotificationOpeningRecord",
    "NotificationOpeningRepositoryFactory",
    "access_notice_text",
    "may_be_opened",
    "notification_opening_object_key",
    "stored_opening",
]
