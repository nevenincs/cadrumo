"""Registry contract for operator-supplied local observation errors."""

from __future__ import annotations

from decimal import Decimal

import pytest

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....domain.calculations.registry.schema import ModeloRevision
from ....domain.calculations.registry.tests.authored_editions import newest_authored_edition
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ..action_errors import ModeloLocalObservationError
from ..local_observation_actions import canonical_casilla_values

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_M200_AMBIGUOUS_PRINTED_NUMBER: CasillaId = validated_casilla_id(
    "00562",
    surface="_M200_AMBIGUOUS_PRINTED_NUMBER",
)
_M200_ECPN_REUSED_PRINTED_NUMBER_CASILLA: CasillaId = validated_casilla_id(
    "DP200010:00562",
    surface="_M200_ECPN_REUSED_PRINTED_NUMBER_CASILLA",
)
_M200_LIQUIDACION_REUSED_PRINTED_NUMBER_CASILLA: CasillaId = validated_casilla_id(
    "DP200014:00562",
    surface="_M200_LIQUIDACION_REUSED_PRINTED_NUMBER_CASILLA",
)


def _casillas_printing(revision: ModeloRevision, number: str) -> tuple[CasillaId, ...]:
    """Return, in id order, every casilla of the revision that carries the printed number."""
    return tuple(sorted(casilla.id for casilla in revision.casillas if casilla.number == number))


def test_local_observation_refuses_ambiguous_printed_number_with_canonical_candidates() -> None:
    snapshot = published_snapshot("200", filing_year=newest_authored_edition("200"), period="0A")

    with pytest.raises(ModeloLocalObservationError) as exc_info:
        canonical_casilla_values(
            revision=snapshot.revision,
            casilla_values={_M200_AMBIGUOUS_PRINTED_NUMBER: Decimal("1")},
        )

    candidates = _casillas_printing(snapshot.revision, _M200_AMBIGUOUS_PRINTED_NUMBER)
    assert {_M200_ECPN_REUSED_PRINTED_NUMBER_CASILLA, _M200_LIQUIDACION_REUSED_PRINTED_NUMBER_CASILLA} <= set(
        candidates
    )
    context = exc_info.value.context
    assert context is not None
    assert context["revision_id"] == snapshot.revision.id
    assert context["refused_casilla_count"] == 1
    ambiguous = str(context["ambiguous_casillas"])
    assert ambiguous.startswith(f"{_M200_AMBIGUOUS_PRINTED_NUMBER!r} is ambiguous; candidate casilla.id values: ")
    assert set(candidates) <= set(ambiguous.split(": ", 1)[1].split(", "))
