"""The register capture stores the PDF of every read message, and asks AEAT for no other."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.live import notification_documents
from cadrumo.application.live.notification_documents import NotificationDocumentService
from cadrumo.application.live.notification_ports import NotificationDocumentFetcher, NotificationDocumentsPull

from .....domain.calculations.registry.authority import bundled_indexed_authority
from ....outbound.aeat.sede.errors import SedeNavigationError
from ....outbound.aeat.sede.notifications import RemoteNotification
from .notification_document_support import BUCKET_ID, build_service, read_row, sancion_pdf_bytes, served_document

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_FIRST = "2699000000001"
_SECOND = "2699000000002"
_BROWSER = SimpleNamespace(session=object(), settings=object())


class _Aeat:
    """Serves one distinct PDF per message and records which messages were asked for."""

    def __init__(self, *, refused: frozenset[str] = frozenset()) -> None:
        self.asked: list[str] = []
        self.refused = refused

    async def __call__(self, _session: object, row: RemoteNotification, *, settings: object, browser: object) -> object:
        del settings
        assert browser is _BROWSER
        self.asked.append(row.certificado_id)
        if row.certificado_id in self.refused:
            raise SedeNavigationError("synthetic refusal")
        return served_document(
            certificado_id=row.certificado_id, data=sancion_pdf_bytes((f"Certificado {row.certificado_id}",))
        )


def _service(aeat: _Aeat) -> NotificationDocumentService:
    service = build_service()
    service._document_fetcher = cast(NotificationDocumentFetcher, aeat)
    return service


def _pull(
    service: NotificationDocumentService,
    *rows: RemoteNotification,
    effect_guard: Callable[[], Any] | None = None,
) -> NotificationDocumentsPull:
    with bundled_indexed_authority().operation() as operation:
        return asyncio.run(
            service.pull_missing(
                bucket_id=BUCKET_ID,
                session=_BROWSER.session,
                rows=cast(Any, rows),
                browser=cast(Any, _BROWSER),
                effect_guard=effect_guard,
                operation=operation,
            )
        )


def test_each_read_message_is_downloaded_once_and_opens_from_storage_afterwards(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=notification_documents.__name__)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID):
        aeat = _Aeat()
        service = _service(aeat)
        rows = (read_row(certificado_id=_FIRST), read_row(certificado_id=_SECOND))

        assert _pull(service, *rows) == NotificationDocumentsPull(stored=(_FIRST, _SECOND))
        assert _pull(service, *rows) == NotificationDocumentsPull(already_held=(_FIRST, _SECOND))

        assert aeat.asked == [_FIRST, _SECOND]
        costs = [record.getMessage() for record in caplog.records if "requested=" in record.getMessage()]
        assert [cost.split(" seconds=")[0] for cost in costs] == [
            "notification documents: requested=2",
            "notification documents: requested=0",
        ]
        held = {record.certificado_id: record.document_sha256 for record in service.list_documents(bucket_id=BUCKET_ID)}
        assert held == {
            row.certificado_id: served_document(
                data=sancion_pdf_bytes((f"Certificado {row.certificado_id}",))
            ).pdf_sha256
            for row in rows
        }


@pytest.mark.parametrize("read_state", (False, None))
@pytest.mark.parametrize("tipo", ("notificacion", "comunicacion", "pendiente", "unknown"))
def test_a_message_aeat_does_not_report_as_read_is_never_asked_for(
    tmp_path: Path, read_state: bool | None, tipo: str
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID):
        aeat = _Aeat()
        unread = read_row(certificado_id=_FIRST).model_copy(update={"leida": read_state, "tipo": tipo})

        pulled = _pull(_service(aeat), unread, read_row(certificado_id=_SECOND))

        assert pulled == NotificationDocumentsPull(stored=(_SECOND,), not_read=(_FIRST,))
        assert aeat.asked == [_SECOND]


def test_a_document_aeat_does_not_serve_is_named_and_the_next_one_is_stored(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID):
        service = _service(_Aeat(refused=frozenset({_FIRST})))

        pulled = _pull(service, read_row(certificado_id=_FIRST), read_row(certificado_id=_SECOND))

        assert pulled == NotificationDocumentsPull(stored=(_SECOND,), failed=(_FIRST,))


def test_a_failed_local_write_stops_the_pull_instead_of_reading_as_a_document_not_served(tmp_path: Path) -> None:
    @asynccontextmanager
    async def refusing_guard() -> AsyncGenerator[None]:
        raise OSError("synthetic local write failure")
        yield

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID):
        aeat = _Aeat()
        with pytest.raises(OSError, match="synthetic local write failure"):
            _pull(
                _service(aeat),
                read_row(certificado_id=_FIRST),
                read_row(certificado_id=_SECOND),
                effect_guard=refusing_guard,
            )
        assert aeat.asked == [_FIRST]
