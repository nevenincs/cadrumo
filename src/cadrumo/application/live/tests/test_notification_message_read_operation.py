"""One message is read with its PDF's text page by page, unchanged, and a changed file is not read."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from types import SimpleNamespace
from typing import Any, cast

import pytest

from ....core.hashing import sha256_hex
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .. import notification_message_read_operation as module
from ..errors import LiveApplicationError, LiveApplicationInputError
from ..notification_message_read_operation import (
    MESSAGE_PAGES_PER_READ,
    NotificationMessageReadPublicResultV1,
    read_notification_message,
)
from ..notification_messages_operation import NotificationMessagesPublicResultV1, notification_messages
from ..notification_ports import RemoteNotification

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET = "11111111-1111-4111-8111-111111111111"
_MESSAGE = "2699000000001"
_LISTED_AT = datetime.combine(date(filing_year_envelope().horizon, 4, 20), time(12), tzinfo=UTC)
_PDF = b"%PDF-1.4 synthetic message"


def _read(
    monkeypatch: pytest.MonkeyPatch,
    *,
    texts: tuple[str, ...] | None,
    first_page: int = 1,
    certificado_id: str = _MESSAGE,
    stored: bytes = _PDF,
) -> NotificationMessageReadPublicResultV1:
    """Read a listed message whose PDF has ``texts``; ``None`` means no PDF is stored."""
    row = RemoteNotification(
        certificado_id=_MESSAGE,
        tipo="Notificación",
        concepto="*** Asunto tal cual ***",
        titular_nif="X0000000Z",
        titular_nombre="TITULAR PRUEBA",
        destinatario_nif="X0000000Z",
        destinatario_nombre="TITULAR PRUEBA",
        fecha_emision=_LISTED_AT.date(),
        leida=True,
        source_url="https://sede.example/notifications",
    )
    held = SimpleNamespace(certificado_id=_MESSAGE, attachment_id=sha256_hex(_PDF), byte_size=len(_PDF))
    listed = NotificationMessagesPublicResultV1(
        bucket_id=_BUCKET,
        captured_at=_LISTED_AT,
        listed_at_aeat=1,
        messages=notification_messages(
            (row,),
            () if texts is None else (held,),
            (),
            listed_at=_LISTED_AT,
            opening_available=True,
            today=_LISTED_AT.date(),
            tacit_rejection_natural_days=10,
        ),
        access_notice_version="1",
    )
    monkeypatch.setattr(module, "read_notification_messages", lambda *_args, **_kwargs: listed)
    return read_notification_message(
        _BUCKET,
        certificado_id=certificado_id,
        first_page=first_page,
        ports=cast(Any, object()),
        opening_ports=cast(Any, object()),
        attachments=cast(Any, SimpleNamespace(read_bytes=lambda _digest: stored)),
        page_texts=lambda _pdf: texts or (),
        authority=cast(Any, object()),
    )


def test_the_text_and_the_fields_are_served_as_the_aeat_gave_them(monkeypatch: pytest.MonkeyPatch) -> None:
    read = _read(monkeypatch, texts=("Página uno\nLínea", ""))

    assert (read.message.subject, read.message.tipo) == ("*** Asunto tal cual ***", "Notificación")
    assert [(page.page, page.text) for page in read.pages] == [(1, "Página uno\nLínea"), (2, "")]
    assert (read.page_count, read.next_page) == (2, None)


def test_a_message_without_a_stored_pdf_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    read = _read(monkeypatch, texts=None)

    assert (read.page_count, read.pages, read.next_page) == (None, (), None)


def test_a_long_document_is_read_on_from_the_page_named(monkeypatch: pytest.MonkeyPatch) -> None:
    texts = tuple(str(number) for number in range(1, MESSAGE_PAGES_PER_READ + 3))
    first = _read(monkeypatch, texts=texts)
    assert (len(first.pages), first.next_page) == (MESSAGE_PAGES_PER_READ, MESSAGE_PAGES_PER_READ + 1)

    rest = _read(monkeypatch, texts=texts, first_page=MESSAGE_PAGES_PER_READ + 1)
    assert [page.text for page in (*first.pages, *rest.pages)] == list(texts)
    assert rest.next_page is None


def test_an_unlisted_message_a_missing_page_and_a_changed_file_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(LiveApplicationInputError):
        _read(monkeypatch, texts=("a",), certificado_id="2699000000009")
    with pytest.raises(LiveApplicationInputError):
        _read(monkeypatch, texts=("a",), first_page=2)
    with pytest.raises(LiveApplicationError):
        _read(monkeypatch, texts=("a",), stored=b"another file")
