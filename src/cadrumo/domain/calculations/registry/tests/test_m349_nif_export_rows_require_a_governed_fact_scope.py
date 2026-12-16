"""Modelo 349 NIF export rows are normalised under the authority the caller passes."""

from __future__ import annotations

from decimal import Decimal

import pytest

from ..authority import bundled_indexed_authority
from ..errors import RegistryValidationError
from ..ids import BindingId
from ..invoice_row_materialization import normalise_m349_nif_export_rows

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_NIF: BindingId = "iva-349-operador-row-nif"
_COUNTRY: BindingId = "iva-349-operador-row-codigo-pais"


def _rows(nif: str) -> dict[tuple[BindingId, int], Decimal | str]:
    return {(_NIF, 0): nif, (_COUNTRY, 0): "DE"}


def test_a_well_formed_row_is_normalised() -> None:
    with bundled_indexed_authority().operation() as operation:
        normalised = normalise_m349_nif_export_rows(_rows("DE123456789"), authority=operation)

    assert normalised[(_NIF, 0)] == "123456789"


def test_a_malformed_identifier_is_still_a_registry_validation_refusal() -> None:
    with bundled_indexed_authority().operation() as operation, pytest.raises(RegistryValidationError):
        normalise_m349_nif_export_rows(_rows("DE12"), authority=operation)
