"""Typed deadline-window qualifier schema tests."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from .....core.result_disposition import ResultDisposition
from ..authority import PinnedAuthorityOperation
from ..errors import RegistryValidationError
from ..irnr_tipo_renta import m210_tipo_renta_code_projection
from ..schema_deadlines import DeadlineWindowDefinition
from .authored_editions import filing_year_envelope

YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]


def _window(**updates: object) -> DeadlineWindowDefinition:
    payload: dict[str, object] = {
        "id": "dw-qualified",
        "filing_year": YEAR,
        "period": f"{YEAR} 0A",
        "period_kind": "annual",
        "opens_on": date(YEAR, 1, 1),
        "closes_on": date(YEAR, 1, 20),
        "legal_refs": ("legal.test",),
        "source_refs": ("source-test",),
    }
    payload.update(updates)
    return DeadlineWindowDefinition.model_validate(payload)


def test_deadline_window_qualifiers_are_optional_and_typed() -> None:
    assert _window().resultado_scope is None
    assert _window().tipo_renta_scope is None

    qualified = _window(resultado_scope="I", tipo_renta_scope=("01", "35"))

    assert qualified.resultado_scope is ResultDisposition.INGRESO
    assert qualified.tipo_renta_scope == ("01", "35")


@pytest.mark.parametrize("disposition", tuple(ResultDisposition))
def test_deadline_window_accepts_canonical_result_disposition_members(disposition: ResultDisposition) -> None:
    qualified = _window(resultado_scope=disposition)

    assert qualified.resultado_scope is disposition


def test_deadline_window_preserves_official_codes_that_share_one_rate_concept(
    operation: PinnedAuthorityOperation,
) -> None:
    projection = m210_tipo_renta_code_projection(authority=operation)
    assert projection["01"].value == "general"
    assert projection["03"].value == "general"

    qualified = _window(tipo_renta_scope=("01", "03"))

    assert qualified.tipo_renta_scope == ("01", "03")


@pytest.mark.parametrize("conceptual_key", ["general"])
def test_deadline_window_rejects_lossy_conceptual_tipo_authoring(conceptual_key: object) -> None:
    with pytest.raises((RegistryValidationError, ValidationError), match="malformed official Modelo 210 codes"):
        _window(tipo_renta_scope=(conceptual_key,))


@pytest.mark.parametrize("tipo_renta_scope", [(), ("01", "01")])
def test_deadline_window_rejects_invalid_official_tipo_renta_scope(tipo_renta_scope: tuple[str, ...]) -> None:
    with pytest.raises((RegistryValidationError, ValidationError), match="tipo_renta_scope"):
        _window(tipo_renta_scope=tipo_renta_scope)
