"""Malformed-value parity between modelo aux transport rows and their canonical models.

The work-history and Modelo 190 breakdown transport rows redeclared
their fields as free strings and unconstrained integers while the canonical
models they project close the same axes to enums, hex-64 identities, bounded
identifiers, aware timestamps, and non-negative magnitudes. A value the
canonical model refuses could therefore still cross the CLI envelope.

Each test here asserts the transport row now refuses what its canonical
counterpart refuses, and — the control that makes the refusals meaningful —
that a well-formed row still validates and still renders the same JSON wire
shape (enum values as their strings, timestamps as ISO text).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from ....core.aggregation import RetencionClave
from ....domain.buckets.event import BucketEventObjectType, BucketEventType
from ..modelo_aux_payloads import (
    WithholdingClaveBreakdownPayload,
    WorkUnitHistoryEventPayload,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_HEX64 = "a" * 64
_WHEN = datetime(2026, 4, 1, 10, 30, tzinfo=UTC)


def _event(**overrides: Any) -> WorkUnitHistoryEventPayload:
    fields: dict[str, Any] = {
        "event_id": _HEX64,
        "occurred_at": _WHEN,
        "event_type": BucketEventType.MODELO_WORK_UNIT_CREATED,
        "object_type": BucketEventObjectType.WORK_UNIT,
        "object_id": "wu-1",
        "actor": "cadrumo.app.modelo.calculate",
        "payload": {},
    }
    fields.update(overrides)
    return WorkUnitHistoryEventPayload(**fields)  # type: ignore[arg-type]


class TestWithholdingClaveBreakdown:
    """Modelo 190 per-clave counts and monetary totals."""

    def test_well_formed_row_validates(self) -> None:
        row = WithholdingClaveBreakdownPayload(
            clave=RetencionClave.from_registry("a"),
            percepcion_count=2,
            percibido_total="1200.00",
            retencion_total="180.00",
        )
        assert row.model_dump(mode="json")["clave"] == RetencionClave.from_registry("a").value

    def test_negative_perception_count_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            WithholdingClaveBreakdownPayload(
                clave=RetencionClave.from_registry("a"),
                percepcion_count=-1,
                percibido_total="1200.00",
                retencion_total="180.00",
            )

    @pytest.mark.parametrize("total", ["not-decimal", "NaN", "Infinity", "-1.00", "1.234,56", "1e3"])
    def test_non_decimal_or_negative_total_is_refused(self, total: str) -> None:
        with pytest.raises(ValidationError):
            WithholdingClaveBreakdownPayload(
                clave=RetencionClave.from_registry("a"),
                percepcion_count=1,
                percibido_total=total,
                retencion_total="180.00",
            )


class TestWorkUnitHistoryEvent:
    """Work-unit history rows projected from canonical bucket events."""

    def test_well_formed_event_renders_wire_shape(self) -> None:
        wire = _event().model_dump(mode="json")
        assert wire["event_type"] == BucketEventType.MODELO_WORK_UNIT_CREATED.value
        assert wire["occurred_at"].startswith("2026-04-01T10:30")

    def test_bogus_event_id_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            _event(event_id="bad")

    def test_non_date_occurred_at_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            _event(occurred_at="not-date")

    def test_bogus_event_type_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            _event(event_type="bogus")

    def test_bogus_object_type_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            _event(object_type="bogus")

    def test_empty_object_id_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            _event(object_id="")

    def test_actor_at_persisted_boundary_is_preserved(self) -> None:
        actor = "x" * 128
        assert _event(actor=actor).model_dump(mode="json")["actor"] == actor

    @pytest.mark.parametrize("actor", ["", "x" * 129])
    def test_out_of_bounds_actor_is_refused(self, actor: str) -> None:
        with pytest.raises(ValidationError):
            _event(actor=actor)
