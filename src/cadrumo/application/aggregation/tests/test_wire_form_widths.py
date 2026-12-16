"""Application wire models refuse a code whose width the registry does not declare."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from pydantic import BaseModel, ValidationError

from ....core.errors.hierarchy import CoreValidationError
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.form_codes import resolve_form_codes
from ....domain.calculations.registry.governed_fact_boundary import GovernedFactValidated
from ....domain.transactions.m210_income_classification import m210_payer_modes
from ...ledger.transaction_projection import LedgerM210IncomeProjection
from ...modelo.edit_apply_row_contracts import Modelo210AgrupacionRentaRowWireV1
from ...modelo.invoice_withholding_capture_public import PublicAnnualRecipientDetail
from ..irnr_income_ledger import IrnrIncomeLedgerAggregation, IrnrIncomeObservation
from ..source_mesh import CalculationSourceContext

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


_TIPO_RENTA = "m210.tipo_renta_digits"


def _companions(model: type[BaseModel], operation: PinnedAuthorityOperation) -> dict[str, object]:
    # The M210 wire row's governed validation also checks its payer token, so it
    # needs a declared one beside the code under test.
    if model is Modelo210AgrupacionRentaRowWireV1:
        return {"pagador_mode": m210_payer_modes(authority=operation)[0].value}
    return {}


def _refused(model: type[BaseModel], field: str, value: object, *, operation: PinnedAuthorityOperation) -> bool:
    fields: dict[str, object] = {**_companions(model, operation), field: value}
    instance = model.model_construct(None, **fields)
    assert isinstance(instance, GovernedFactValidated)
    try:
        instance.validate_governed_facts(operation)
    except (CoreValidationError, ValidationError, ValueError):
        return True
    return False


@pytest.mark.parametrize(
    ("model", "field", "key"),
    [
        (LedgerM210IncomeProjection, "official_tipo_renta_code", _TIPO_RENTA),
        (Modelo210AgrupacionRentaRowWireV1, "tipo_renta_code", _TIPO_RENTA),
        (IrnrIncomeObservation, "official_tipo_renta_code", _TIPO_RENTA),
        (IrnrIncomeLedgerAggregation, "selected_official_tipo_renta_code", _TIPO_RENTA),
        (CalculationSourceContext, "m210_official_tipo_renta_code", _TIPO_RENTA),
        (PublicAnnualRecipientDetail, "subclave", "withholding.subclave_max"),
        (PublicAnnualRecipientDetail, "codigo_emisor", "withholding.codigo_emisor_max"),
    ],
)
def test_a_code_past_the_declared_width_is_refused(
    model: type[BaseModel],
    field: str,
    key: str,
    operation: PinnedAuthorityOperation,
) -> None:
    limit = int(resolve_form_codes("form-row-codes", authority=operation).code(key))
    assert not _refused(model, field, "1" * limit, operation=operation)
    assert _refused(model, field, "1" * (limit + 1), operation=operation)
