"""The record designs' codes and widths reach these rows from the registry, and still refuse."""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....core.errors.hierarchy import CoreValidationError
from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...calculations.registry.governed_fact_boundary import load_governed_model
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ..m156_rows import Modelo156AfiliadoRow, Modelo156MonthlyContribution
from ..row_models import Modelo232VinculadaRow

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _vinculada(**codes: str) -> Modelo232VinculadaRow:
    return Modelo232VinculadaRow.model_validate({"nif": "B00015016", "pais": "ES", "importe": Decimal("1"), **codes})


def _afiliado(numero: str, *, authority: GovernedFactSource) -> Modelo156AfiliadoRow:
    months = tuple(Modelo156MonthlyContribution(month=month, amount=Decimal("1")) for month in range(1, 13))
    return load_governed_model(
        Modelo156AfiliadoRow,
        {"nif": "12345678Z", "numero_afiliacion": numero, "cotizaciones": months},
        authority=authority,
    )


def test_modelo_232_accepts_the_published_codes_and_a_blank(operation: GovernedFactSource) -> None:
    row = load_governed_model(
        Modelo232VinculadaRow,
        {
            "nif": "B00015016",
            "pais": "ES",
            "importe": Decimal("1"),
            "tipo_vinculacion": "a",
            "tipo_operacion": "11",
            "metodo": "1e",
        },
        authority=operation,
    )
    assert (row.tipo_vinculacion, row.tipo_operacion, row.metodo) == ("A", "11", "1E")
    assert _vinculada().tipo_vinculacion == ""


@pytest.mark.parametrize(
    "codes",
    [{"tipo_vinculacion": "Z"}, {"tipo_operacion": "12"}, {"metodo": "CUP"}],
)
def test_modelo_232_refuses_a_code_the_design_does_not_publish(
    codes: dict[str, str],
    operation: GovernedFactSource,
) -> None:
    with pytest.raises((ValidationError, ValueError), match="must be blank or one of"):
        load_governed_model(
            Modelo232VinculadaRow,
            {"nif": "B00015016", "pais": "ES", "importe": Decimal("1"), **codes},
            authority=operation,
        )


def test_modelo_156_refuses_a_membership_number_of_another_width(operation: GovernedFactSource) -> None:
    assert _afiliado("0" * 12, authority=operation).numero_afiliacion == "0" * 12
    with pytest.raises((ValidationError, CoreValidationError)):
        _afiliado("0" * 11, authority=operation)


def test_a_client_outside_every_scope_keeps_the_technical_bound_only() -> None:
    row = contextvars.Context().run(_vinculada, tipo_operacion="99")
    assert row.tipo_operacion == "99"
