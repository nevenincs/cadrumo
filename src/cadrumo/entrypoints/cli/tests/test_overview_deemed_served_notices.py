"""Tests for the rechazo-tácito notice surfaced on the overview.

A DEHu notification left unopened for the Ley 39/2015 art. 43.2 window is
legally served -- every downstream plazo already running -- even though the
taxpayer never read it. That consequence attaches to the notification's
delivery state. These tests pin the notice that reports it, its legal-catalogue
provenance, and that an in-window or already-read notification stays silent.
"""

from __future__ import annotations

from datetime import date

import pytest

from ....application.overview.calendar_models import OverviewCalendarEvent, OverviewCalendarEventType
from ....core.json_contract import NoticeSeverity, ResolvedNoticeAction
from ....core.notificacion_estado_servicio import NotificacionEstadoServicio
from ....domain.calculations.registry.tests.published_authority import (
    published_legal_evidence_text,
    published_legal_reference,
)
from ..overview_rendering import overview_deemed_served_notification_notices

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


def _notificacion(
    *,
    reference_id: str,
    estado: NotificacionEstadoServicio | None,
) -> OverviewCalendarEvent:
    return OverviewCalendarEvent(
        event_type=OverviewCalendarEventType.MESSAGE,
        event_date=date(2025, 3, 12),
        source="aeat_sede_notifications",
        summary="AEAT notificación",
        reference_id=reference_id,
        status="unread",
        notificacion_estado_servicio=estado,
    )


def test_deemed_served_notifications_emit_one_warning_notice_with_legal_provenance() -> None:
    """Lapsed notifications produce one warning notice citing art. 43.2 and the certificados."""
    events = (
        _notificacion(reference_id="2596230606502", estado=NotificacionEstadoServicio.RECHAZO_TACITO),
        _notificacion(reference_id="2596230606501", estado=NotificacionEstadoServicio.RECHAZO_TACITO),
        _notificacion(reference_id="2596230606503", estado=NotificacionEstadoServicio.EN_PLAZO),
    )

    notices = overview_deemed_served_notification_notices(events, legal_ref="ley-39-2015:art-43.2")

    assert len(notices) == 1
    notice = notices[0]
    assert notice.code == "overview.notificacion.rechazo_tacito"
    assert notice.severity is NoticeSeverity.WARNING
    assert isinstance(notice.action, ResolvedNoticeAction)

    context = notice.context or {}
    assert context["legal_ref"] == "ley-39-2015:art-43.2"
    assert context["count"] == "2"
    # Only the lapsed rows, sorted, and never the in-window one.
    assert context["certificado_ids"] == "2596230606501,2596230606502"


def test_deemed_served_legal_ref_resolves_against_the_registry_catalogue() -> None:
    """The provenance the notice hands the operator is a real, corpus-backed entry."""
    notice = overview_deemed_served_notification_notices(
        (_notificacion(reference_id="2596230606502", estado=NotificacionEstadoServicio.RECHAZO_TACITO),),
        legal_ref="ley-39-2015:art-43.2",
    )[0]
    legal_ref = str((notice.context or {})["legal_ref"])
    reference = published_legal_reference(legal_ref)
    assert reference.id == legal_ref, f"the notice cites {legal_ref!r}, absent from the registry legal catalogue"
    assert published_legal_evidence_text(legal_ref).strip()
    assert reference.article == "43.2"


@pytest.mark.parametrize(
    "estado",
    [
        None,
        NotificacionEstadoServicio.NO_ENTREGADA,
        NotificacionEstadoServicio.ACCEDIDA,
        NotificacionEstadoServicio.EN_PLAZO,
    ],
)
def test_notifications_not_deemed_served_emit_no_notice(estado: NotificacionEstadoServicio | None) -> None:
    """Only the deemed-served state qualifies; the surface does not flag every message."""
    events = (_notificacion(reference_id="2596230606502", estado=estado),)

    assert overview_deemed_served_notification_notices(events) == []


def test_no_events_emit_no_notice() -> None:
    assert overview_deemed_served_notification_notices(()) == []
