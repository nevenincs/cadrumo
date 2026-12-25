"""A stored message's PDF is read whole for its export, and a changed file is not written."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ....core.hashing import sha256_hex
from ..errors import LiveApplicationError
from ..notification_document_export_operation import (
    NotificationDocumentExportRequest,
    stored_message_pdf,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_MESSAGE = "2699000000001"
_PDF = b"%PDF-1.4 synthetic message"


def _stored(data: bytes) -> bytes:
    """Read the PDF of a message whose record names ``_PDF`` while the store holds ``data``."""
    digest = sha256_hex(_PDF)
    record = SimpleNamespace(attachment_id=digest, document_sha256=digest)
    return stored_message_pdf(
        str(uuid4()),
        _MESSAGE,
        documents=cast(Any, SimpleNamespace(show=lambda **_named: record)),
        attachments=cast(Any, SimpleNamespace(read_bytes=lambda _digest: data)),
    )


def test_the_exported_bytes_are_the_stored_ones() -> None:
    assert _stored(_PDF) == _PDF


def test_a_changed_file_is_refused() -> None:
    with pytest.raises(LiveApplicationError):
        _stored(b"another file")


def test_the_file_is_named_by_an_absolute_path() -> None:
    with pytest.raises(ValidationError):
        NotificationDocumentExportRequest(profile_id=uuid4(), certificado_id=_MESSAGE, output_path="message.pdf")
