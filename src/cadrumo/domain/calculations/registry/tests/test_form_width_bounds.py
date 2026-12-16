"""Models that read a form width from the registry refuse a value that does not have it."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from pydantic import BaseModel, ValidationError

from .....core.errors.hierarchy import CoreValidationError
from ....contribuyente.family_types import RentaAscendantProfile
from ....filing.software_identity import AeatProductSoftwareIdentity, development_mock_software_identity
from ....modelos.calculation_revision import CalculationRevision
from ....modelos.ledger_filing_snapshot import LedgerEvidenceRow
from ....modelos.perceptor_clave_scope import ClaveScopeToken
from ....prorrata_register.register import ProrrataActivityRow
from ....transactions.m210_income_classification import M210IncomeClassification, default_m210_payer_mode
from ..authority import PinnedAuthorityOperation, bundled_indexed_authority
from ..detail_record_bindings import AtributionMemberObservation
from ..errors import RegistryValidationError
from ..form_codes import require_form_fit, require_form_width, resolve_form_codes
from ..governed_fact_boundary import GovernedFactValidated
from ..withholding_bindings import WithholdingObservation

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as op:
        yield op


def _declared(key: str, *, authority: PinnedAuthorityOperation) -> int:
    return int(resolve_form_codes("form-row-codes", authority=authority).code(key))


def _refused_field(model: type[BaseModel], field: str, value: object) -> bool:
    """Return whether validating ``field`` alone refuses ``value`` with that field's own error."""
    try:
        model.model_validate({field: value})
    except ValidationError as exc:
        return any(error["loc"][0] == field for error in exc.errors())
    return False


def _refused_by_width(
    model: type[BaseModel],
    key: str,
    field: str,
    value: object,
    *,
    authority: PinnedAuthorityOperation,
    **others: object,
) -> bool:
    """Return whether the model's governed-fact validation refuses ``value`` for not having the width ``key`` declares."""
    instance = model.model_construct(None, **{field: value}, **others)
    assert isinstance(instance, GovernedFactValidated)
    try:
        instance.validate_governed_facts(authority)
    except CoreValidationError as exc:
        return key in str(exc)
    return False


def test_a_width_outside_the_declared_set_is_refused(_pinned_authority: PinnedAuthorityOperation) -> None:
    width = _declared("m210.tipo_renta_digits", authority=_pinned_authority)
    assert require_form_width("1" * width, "m210.tipo_renta_digits") == "1" * width
    assert require_form_width(None, "m210.tipo_renta_digits") is None
    with pytest.raises(CoreValidationError, match=r"m210\.tipo_renta_digits"):
        require_form_width("1" * (width + 1), "m210.tipo_renta_digits")


def test_a_value_longer_than_the_declared_field_is_refused(_pinned_authority: PinnedAuthorityOperation) -> None:
    limit = _declared("withholding.subclave_max", authority=_pinned_authority)
    assert require_form_fit("1" * limit, "withholding.subclave_max") == "1" * limit
    with pytest.raises(CoreValidationError, match=r"withholding\.subclave_max"):
        require_form_fit("1" * (limit + 1), "withholding.subclave_max")


@pytest.mark.parametrize(
    ("model", "field", "key"),
    [
        (AtributionMemberObservation, "subclave", "m184.row.subclave_digits"),
        (AtributionMemberObservation, "codigo_provincia", "m184.row.provincia_digits"),
        (WithholdingObservation, "subclave", "withholding.subclave_max"),
        (WithholdingObservation, "codigo_emisor", "withholding.codigo_emisor_max"),
    ],
)
def test_a_binding_row_refuses_a_code_past_the_declared_width(
    model: type[BaseModel],
    field: str,
    key: str,
    _pinned_authority: PinnedAuthorityOperation,
) -> None:
    limit = _declared(key, authority=_pinned_authority)
    assert not _refused_field(model, field, "1" * limit)
    assert _refused_field(model, field, "1" * (limit + 1))


def _rest_of_governed_row(model: type[BaseModel], authority: PinnedAuthorityOperation) -> dict[str, object]:
    """Return the other attributes ``model``'s governed-fact validation reads once the code's width is accepted."""
    if model is M210IncomeClassification:
        return {"payer_mode": default_m210_payer_mode(authority=authority)}
    if model is CalculationRevision:
        return {"filing_instance_evidence": None, "ledger_filing_evidence": None, "rendering_snapshot": None}
    return {}


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (M210IncomeClassification, "official_tipo_renta_code"),
        (LedgerEvidenceRow, "m210_official_tipo_renta_code"),
        (CalculationRevision, "m210_official_tipo_renta_code"),
    ],
)
def test_a_governed_row_refuses_a_tipo_renta_past_the_declared_width(
    model: type[BaseModel],
    field: str,
    _pinned_authority: PinnedAuthorityOperation,
) -> None:
    key = "m210.tipo_renta_digits"
    limit = _declared(key, authority=_pinned_authority)
    rest = _rest_of_governed_row(model, _pinned_authority)
    assert not _refused_by_width(model, key, field, "1" * limit, authority=_pinned_authority, **rest)
    assert _refused_by_width(model, key, field, "1" * (limit + 1), authority=_pinned_authority, **rest)


def test_an_ascendant_past_the_declared_descendant_count_is_refused(
    _pinned_authority: PinnedAuthorityOperation,
) -> None:
    limit = _declared("m100.ascendant_cohabiting_descendants_max", authority=_pinned_authority)
    assert not _refused_field(RentaAscendantProfile, "cohabiting_descendant_count", limit)
    assert _refused_field(RentaAscendantProfile, "cohabiting_descendant_count", limit + 1)


@pytest.mark.parametrize(
    ("field", "key"),
    [
        ("program_identifier", "aeat.aux.program_identifier_width"),
        ("developer_tax_id", "aeat.aux.developer_tax_id_width"),
    ],
)
def test_a_software_identifier_of_another_width_is_refused(
    field: str,
    key: str,
    _pinned_authority: PinnedAuthorityOperation,
) -> None:
    identity = development_mock_software_identity(authority=_pinned_authority)
    assert len(getattr(identity, field)) == _declared(key, authority=_pinned_authority)
    with pytest.raises(ValidationError):
        AeatProductSoftwareIdentity.model_validate({**dict(identity), field: getattr(identity, field) + "0"})


def test_a_perceptor_scope_subclave_of_another_width_is_refused(_pinned_authority: PinnedAuthorityOperation) -> None:
    width = _declared("perceptor.subclave_digits", authority=_pinned_authority)
    assert ClaveScopeToken.parse("A." + "1" * width, authority=_pinned_authority).subclave == "1" * width
    with pytest.raises(RegistryValidationError, match="perceptor clave scope"):
        ClaveScopeToken.parse("A." + "1" * (width + 1), authority=_pinned_authority)


def test_a_prorrata_cnae_of_another_width_is_refused(_pinned_authority: PinnedAuthorityOperation) -> None:
    key = "m303.prorrata.cnae_digits"
    widths = resolve_form_codes("form-row-codes", authority=_pinned_authority).codes(key)
    for width in widths:
        assert not _refused_by_width(
            ProrrataActivityRow, key, "cnae_code", "1" * int(width), authority=_pinned_authority, slot=1
        )
    assert _refused_by_width(
        ProrrataActivityRow,
        key,
        "cnae_code",
        "1" * (max(int(width) for width in widths) + 1),
        authority=_pinned_authority,
        slot=1,
    )
