"""The projected calendar event carries its art. 43.2 service state.

Asserts that a persisted DEHu notification snapshot projects onto an
:class:`~cadrumo.application.overview.OverviewCalendarEvent` carrying the typed
:class:`~cadrumo.core.NotificacionEstadoServicio` service state, computed against
the caller-supplied ``as_of`` rather than an ambient clock, so a stored snapshot
reprojects identically on any day.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import output_language, tr
from ....core.notificacion_estado_servicio import NotificacionEstadoServicio
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...live.notification_ports import RemoteNotification
from ...live.notifications import PersistedNotificationsSnapshot
from ...modelo.value_presentation import date_words
from ..calendar_events import calendar_events_from_notification_snapshots
from ..calendar_models import OverviewCalendarRange
from .calendar_test_support import BUCKET_ID, SOURCE_URL

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon

PUESTA_A_DISPOSICION = date(_YEAR, 3, 12)
_RANGE = OverviewCalendarRange(from_date=date(_YEAR, 3, 1), to_date=date(_YEAR, 3, 31))


def _snapshot(*, leida: bool | None, fecha_notificacion: date | None = PUESTA_A_DISPOSICION):
    row = RemoteNotification(
        certificado_id="2596230606601",
        tipo="Notificación",
        concepto="*** Pendiente de notificar ***",
        titular_nif="B12345678",
        titular_nombre="Test S.L.",
        destinatario_nif="B12345678",
        destinatario_nombre="Test S.L.",
        fecha_emision=date(_YEAR, 3, 10),
        fecha_notificacion=fecha_notificacion,
        modo_notificacion="DEH" if fecha_notificacion is not None else None,
        leida=leida,
        source_url=SOURCE_URL,
    )
    return PersistedNotificationsSnapshot(
        snapshot_id="b" * 64,
        bucket_id=BUCKET_ID,
        captured_at=datetime(_YEAR, 3, 13, 10, 0, tzinfo=UTC),
        source_url=SOURCE_URL,
        rows=(row,),
        persisted_at=datetime(_YEAR, 3, 13, 10, 5, tzinfo=UTC),
    )


def _project_one(*, leida: bool | None, as_of: date, fecha_notificacion: date | None = PUESTA_A_DISPOSICION):
    with bundled_indexed_authority().operation() as operation:
        events = calendar_events_from_notification_snapshots(
            (_snapshot(leida=leida, fecha_notificacion=fecha_notificacion),), _RANGE, as_of=as_of, operation=operation
        )
    assert len(events) == 1
    return events[0]


def test_a_ten_day_lapsed_row_projects_as_deemed_rejected() -> None:
    """Ten dias naturales without access reaches the calendar as RECHAZO_TACITO."""
    event = _project_one(leida=False, as_of=date(_YEAR, 3, 22))

    assert event.notificacion_estado_servicio is NotificacionEstadoServicio.RECHAZO_TACITO


def test_a_nine_day_row_projects_as_still_inside_the_window() -> None:
    """One day earlier the same row is still EN_PLAZO, so the projection is not constant."""
    event = _project_one(leida=False, as_of=date(_YEAR, 3, 21))

    assert event.notificacion_estado_servicio is NotificacionEstadoServicio.EN_PLAZO


def test_an_accessed_row_projects_as_accedida_past_the_window() -> None:
    """Access serves the notification, so a long-elapsed read row is never deemed rejected."""
    event = _project_one(leida=True, as_of=date(_YEAR, 3, 31))

    assert event.notificacion_estado_servicio is NotificacionEstadoServicio.ACCEDIDA


@pytest.mark.parametrize("as_of_day", [11, 19, 20, 31])
def test_a_waiting_row_names_its_earliest_day_of_service_and_never_claims_it(as_of_day: int) -> None:
    """A waiting row carries only its issue date, so the ten days give a lower bound.

    Issued on day 10, it can count as notified on day 20 at the earliest. The
    state stays EN_PLAZO after that day: AEAT, not the calendar, says when it
    was served.
    """
    event = _project_one(leida=None, as_of=date(_YEAR, 3, as_of_day), fecha_notificacion=None)

    assert event.notificacion_estado_servicio is NotificacionEstadoServicio.EN_PLAZO
    assert event.notified_not_before == date(_YEAR, 3, 20)
    assert date_words(date(_YEAR, 3, 20), OutputLanguage(output_language())) in event.summary
    assert "*** Pendiente de notificar ***" in event.summary


def test_a_waiting_row_with_a_long_subject_keeps_its_date() -> None:
    """The elided summary loses the end of the subject, never the date."""
    snapshot = _snapshot(leida=None, fecha_notificacion=None)
    row = snapshot.rows[0].model_copy(update={"concepto": "Notificación " * 19})
    with bundled_indexed_authority().operation() as operation:
        (event,) = calendar_events_from_notification_snapshots(
            (snapshot.model_copy(update={"rows": (row,)}),), _RANGE, as_of=date(_YEAR, 3, 13), operation=operation
        )

    assert date_words(date(_YEAR, 3, 20), OutputLanguage(output_language())) in event.summary


def test_a_communication_without_a_date_names_no_day_of_service() -> None:
    """A plain communication is notified by neither access nor lapse."""
    snapshot = _snapshot(leida=None, fecha_notificacion=None)
    row = snapshot.rows[0].model_copy(update={"tipo": "Comunicación"})
    with bundled_indexed_authority().operation() as operation:
        (event,) = calendar_events_from_notification_snapshots(
            (snapshot.model_copy(update={"rows": (row,)}),), _RANGE, as_of=date(_YEAR, 3, 13), operation=operation
        )

    assert event.notified_not_before is None
    assert event.summary == row.concepto


@pytest.mark.parametrize("stored_tipo", ["notificacion", "pendiente"])
def test_a_row_stored_with_an_earlier_kind_word_still_names_its_earliest_day(stored_tipo: str) -> None:
    """Snapshots already on a profile hold the words an earlier version chose for the kind."""
    snapshot = _snapshot(leida=None, fecha_notificacion=None)
    row = RemoteNotification.model_validate_json(
        snapshot.rows[0].model_copy(update={"tipo": stored_tipo}).model_dump_json()
    )
    with bundled_indexed_authority().operation() as operation:
        (event,) = calendar_events_from_notification_snapshots(
            (snapshot.model_copy(update={"rows": (row,)}),), _RANGE, as_of=date(_YEAR, 3, 13), operation=operation
        )

    assert event.notified_not_before == date(_YEAR, 3, 20)


@pytest.mark.parametrize(
    "concepto",
    ["Requerimiento de documentación relativa al IVA", "Diligencia de embargo de cuentas", "Texto sin sentido"],
)
def test_the_subject_of_a_message_changes_nothing_but_its_summary(concepto: str) -> None:
    """Two messages that differ only in their subject are the same event with another text."""
    snapshot = _snapshot(leida=False)
    row = snapshot.rows[0].model_copy(update={"concepto": concepto})
    with bundled_indexed_authority().operation() as operation:
        (event,) = calendar_events_from_notification_snapshots(
            (snapshot.model_copy(update={"rows": (row,)}),), _RANGE, as_of=date(_YEAR, 3, 13), operation=operation
        )

    assert event.summary == concepto
    assert event == _project_one(leida=False, as_of=date(_YEAR, 3, 13)).model_copy(update={"summary": concepto})


def test_a_message_without_a_subject_says_so() -> None:
    """Nothing is put in the place of a subject the AEAT leaves empty."""
    snapshot = _snapshot(leida=False)
    row = snapshot.rows[0].model_copy(update={"concepto": "", "tipo": ""})
    with bundled_indexed_authority().operation() as operation:
        (event,) = calendar_events_from_notification_snapshots(
            (snapshot.model_copy(update={"rows": (row,)}),), _RANGE, as_of=date(_YEAR, 3, 13), operation=operation
        )

    assert event.summary == tr("application.overview.calendar.event.message_subject_not_stated")


def test_a_notified_row_names_no_earliest_day() -> None:
    """AEAT's own date of notification replaces the lower bound."""
    assert _project_one(leida=False, as_of=date(_YEAR, 3, 21)).notified_not_before is None


def test_the_projection_reads_as_of_and_not_an_ambient_clock() -> None:
    """The same stored snapshot yields different states for different ``as_of`` values.

    This is the property that makes the projection reproducible. If the builder
    read a clock instead of the argument, both calls would return the same state
    and this assertion would fail regardless of which state that was.
    """
    inside = _project_one(leida=False, as_of=date(_YEAR, 3, 21))
    lapsed = _project_one(leida=False, as_of=date(_YEAR, 3, 22))

    assert inside.notificacion_estado_servicio is not lapsed.notificacion_estado_servicio
