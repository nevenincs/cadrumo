"""What the message list says of a message: its dates, its deadline and whether its PDF is held."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..notification_messages_operation import NotificationPdfState, notification_messages
from ..notification_ports import NotificationType, RemoteNotification

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_CERTIFICADO = "2699000000001"
_ISSUED = date(filing_year_envelope().horizon, 4, 20)
_DAYS = 10


def _row(certificado_id: str = _CERTIFICADO, *, changes: dict[str, object] | None = None) -> RemoteNotification:
    row = RemoteNotification(
        certificado_id=certificado_id,
        tipo=NotificationType.PENDIENTE,
        concepto="",
        titular_nif="X0000000Z",
        titular_nombre="TITULAR PRUEBA",
        destinatario_nif="X0000000Z",
        destinatario_nombre="TITULAR PRUEBA",
        fecha_emision=_ISSUED,
        source_url="https://sede.example/notifications",
    )
    return row.model_copy(update=changes or {})


def _only(row: RemoteNotification, *documents: SimpleNamespace, today: date = _ISSUED):
    (message,) = notification_messages((row,), documents, today=today, tacit_rejection_natural_days=_DAYS)
    return message


@pytest.mark.parametrize(("elapsed", "left"), ((0, 10), (9, 1), (10, 0), (30, 0)))
def test_a_waiting_message_states_the_first_day_it_can_count_as_notified(elapsed: int, left: int) -> None:
    message = _only(_row(), today=_ISSUED + timedelta(days=elapsed))

    assert message.notified_not_before == _ISSUED.replace(day=30)
    assert message.days_left_at_least == left
    assert message.pdf_state is NotificationPdfState.NOT_READ_AT_AEAT


@pytest.mark.parametrize(
    "changes",
    (
        {"tipo": NotificationType.NOTIFICACION, "leida": True, "fecha_notificacion": _ISSUED.replace(day=22)},
        {"tipo": NotificationType.NOTIFICACION, "fecha_notificacion": _ISSUED.replace(day=22)},
        {"tipo": NotificationType.COMUNICACION},
        {"tipo": NotificationType.UNKNOWN},
    ),
)
def test_no_term_is_stated_for_a_message_already_notified_or_not_a_notification(changes: dict[str, object]) -> None:
    message = _only(_row(changes=changes))

    assert (message.notified_not_before, message.days_left_at_least) == (None, None)


def test_a_read_message_says_whether_its_pdf_is_held() -> None:
    read = _row(changes={"tipo": NotificationType.NOTIFICACION, "leida": True})
    document = SimpleNamespace(certificado_id=_CERTIFICADO, attachment_id="a" * 64, byte_size=7)

    missing = _only(read)
    held = _only(read, document)

    assert (missing.pdf_state, missing.document_attachment_id) == (NotificationPdfState.NOT_DOWNLOADED, None)
    assert (held.pdf_state, held.document_attachment_id, held.document_byte_size) == (
        NotificationPdfState.HELD,
        "a" * 64,
        7,
    )


def test_messages_are_listed_once_newest_first() -> None:
    older = _row("2699000000001")
    newer = _row("2699000000002", changes={"fecha_emision": _ISSUED + timedelta(days=1)})

    listed = notification_messages((older, newer, older), (), today=_ISSUED, tacit_rejection_natural_days=_DAYS)

    assert [message.certificado_id for message in listed] == ["2699000000002", "2699000000001"]
