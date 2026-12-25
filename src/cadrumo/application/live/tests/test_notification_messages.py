"""What the message list says of a message: its dates, its deadline and whether its PDF is held."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..notification_messages_operation import NotificationPdfState, notification_messages
from ..notification_openings import (
    NotificationNotice,
    NotificationOpening,
    NotificationOpeningOutcome,
    NotificationOpeningRecord,
)
from ..notification_ports import RemoteNotification

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_CERTIFICADO = "2699000000001"
_ISSUED = date(filing_year_envelope().horizon, 4, 20)
_DAYS = 10
_LISTED_AT = datetime.combine(_ISSUED, time(12), tzinfo=UTC)


def _row(certificado_id: str = _CERTIFICADO, *, changes: dict[str, object] | None = None) -> RemoteNotification:
    row = RemoteNotification(
        certificado_id=certificado_id,
        tipo="Notificación",
        concepto="",
        titular_nif="X0000000Z",
        titular_nombre="TITULAR PRUEBA",
        destinatario_nif="X0000000Z",
        destinatario_nombre="TITULAR PRUEBA",
        fecha_emision=_ISSUED,
        source_url="https://sede.example/notifications",
    )
    return row.model_copy(update=changes or {})


def _accepted(outcome: NotificationOpeningOutcome, *, at: datetime) -> NotificationOpeningRecord:
    return NotificationOpeningRecord(
        certificado_id=_CERTIFICADO,
        bucket_id=str(UUID(int=1)),
        openings=(
            NotificationOpening(
                accepted_at=at,
                notice_version="1",
                language=OutputLanguage.ES,
                notice_text="Aviso",
                outcome=outcome,
            ),
        ),
    )


def _only(
    row: RemoteNotification,
    *documents: SimpleNamespace,
    today: date = _ISSUED,
    record: NotificationOpeningRecord | None = None,
    opening_available: bool = True,
):
    (message,) = notification_messages(
        (row,),
        documents,
        () if record is None else (record,),
        listed_at=_LISTED_AT,
        opening_available=opening_available,
        today=today,
        tacit_rejection_natural_days=_DAYS,
    )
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
        {"tipo": "Notificación", "leida": True, "fecha_notificacion": _ISSUED.replace(day=22)},
        {"tipo": "Notificación", "fecha_notificacion": _ISSUED.replace(day=22)},
        {"tipo": "Comunicación"},
        {"tipo": ""},
    ),
)
def test_no_term_is_stated_for_a_message_already_notified_or_not_a_notification(changes: dict[str, object]) -> None:
    message = _only(_row(changes=changes))

    assert (message.notified_not_before, message.days_left_at_least) == (None, None)


def test_a_read_message_says_whether_its_pdf_is_held() -> None:
    read = _row(changes={"tipo": "Notificación", "leida": True})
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

    listed = notification_messages(
        (older, newer, older),
        (),
        (),
        listed_at=_LISTED_AT,
        opening_available=True,
        today=_ISSUED,
        tacit_rejection_natural_days=_DAYS,
    )

    assert [message.certificado_id for message in listed] == ["2699000000002", "2699000000001"]


def test_a_waiting_message_can_be_opened_here_once_its_page_is_known() -> None:
    assert _only(_row()).open_notice is NotificationNotice.ACCESS
    assert _only(_row(), opening_available=False).open_notice is None
    assert _only(_row(changes={"leida": True})).open_notice is None


@pytest.mark.parametrize(
    "changes",
    (
        # Already notified without having been opened: the notice of access would not be true of it.
        {"fecha_notificacion": _ISSUED, "leida": False},
        {"tipo": "Comunicación"},
        {"tipo": ""},
        {"tipo": "", "concepto": "*** Pendiente de notificar ***"},
    ),
)
def test_an_unread_message_that_does_not_wait_opens_under_the_notice_of_what_is_listed(
    changes: dict[str, object],
) -> None:
    assert _only(_row(changes=changes)).open_notice is NotificationNotice.LISTED


@pytest.mark.parametrize(
    ("outcome", "accepted_after_listing", "openable"),
    (
        (NotificationOpeningOutcome.OPENED, False, False),
        (NotificationOpeningOutcome.UNKNOWN, True, False),
        (NotificationOpeningOutcome.UNKNOWN, False, True),
        (NotificationOpeningOutcome.PAGE_NOT_RECOGNISED, True, True),
    ),
)
def test_an_attempt_that_may_have_opened_the_message_closes_it_until_a_newer_listing(
    outcome: NotificationOpeningOutcome, accepted_after_listing: bool, openable: bool
) -> None:
    at = _LISTED_AT + timedelta(minutes=1 if accepted_after_listing else -1)
    message = _only(_row(), record=_accepted(outcome, at=at))

    assert (message.open_notice is not None) is openable
    assert message.opening is not None
    assert (message.opening.accepted_at, message.opening.notice_text, message.opening.outcome) == (at, "Aviso", outcome)
    # Once opened it no longer waits, whatever the older listing says.
    assert (message.notified_not_before is None) is (outcome is NotificationOpeningOutcome.OPENED)
