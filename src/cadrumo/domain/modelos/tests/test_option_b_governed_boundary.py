"""Option B governed-fact boundary tests for domain/modelos models."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....core.errors.hierarchy import CoreValidationError
from ....core.irnr import M210PayerMode
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_selected_for
from ...calculations.registry.errors import NoRevisionForPeriodError, RegistryValidationError
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ...calculations.registry.irnr_tipo_renta import m210_tipo_renta_code_projection
from ...calculations.registry.schema_references import RegistrySnapshotRef
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ..calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    create_calculation_revision,
    derive_calculation_revision_id,
    validate_calculation_revision,
)
from ..errors import ModeloValidationError
from ..filing_record import (
    validate_modelo_record,
)
from ..m156_rows import (
    Modelo156AfiliadoRow,
    Modelo156MonthlyContribution,
    create_modelo156_afiliado_row,
    validate_modelo156_afiliado_row,
)
from ..perceptor_clave_scope import ClaveScopeToken
from ..row_models import (
    Modelo184MemberRow,
    Modelo210AgrupacionRentaRow,
    Modelo232VinculadaRow,
    Modelo349RectificacionRow,
    validate_modelo184_member_row,
    validate_modelo210_agrupacion_renta_row,
    validate_modelo232_vinculada_row,
    validate_modelo349_rectificacion_row,
)
from .filing_record_test_support import build_iva_settlement_snapshot_for_test, build_modelo_filing_record_for_test

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def _months() -> tuple[Modelo156MonthlyContribution, ...]:
    return tuple(Modelo156MonthlyContribution(month=month, amount=Decimal("1")) for month in range(1, 13))


def test_option_b_m156_constructs_outside_scope_and_validates_explicitly(
    operation: GovernedFactSource,
) -> None:
    """M156 affiliate rows construct without ambient scope and validate explicitly."""
    with outside_governed_fact_validation():
        invalid = Modelo156AfiliadoRow(
            nif="12345678Z",
            numero_afiliacion="0" * 11,
            cotizaciones=_months(),
        )
        with pytest.raises(CoreValidationError):
            validate_modelo156_afiliado_row(invalid, authority=operation)
        valid = create_modelo156_afiliado_row(
            nif="12345678Z",
            numero_afiliacion="0" * 12,
            cotizaciones=_months(),
            authority=operation,
        )
        assert valid.numero_afiliacion == "0" * 12


def test_option_b_row_models_defer_governed_checks_until_explicit_validation(
    operation: GovernedFactSource,
) -> None:
    """Detail rows construct structurally outside scope and validate governed facts with explicit authority."""
    with outside_governed_fact_validation():
        bad_m184 = Modelo184MemberRow(
            nif="12345678A",
            porcentaje=Decimal("100"),
            importe=Decimal("1000"),
            clave="Z",
        )
        with pytest.raises(ValueError, match="not a code"):
            validate_modelo184_member_row(bad_m184, authority=operation)

        good_m184 = Modelo184MemberRow(
            nif="12345678A",
            porcentaje=Decimal("100"),
            importe=Decimal("1000"),
            clave="D",
        )
        assert validate_modelo184_member_row(good_m184, authority=operation) is good_m184

        bad_m232 = Modelo232VinculadaRow(
            nif="A12345678",
            pais="ES",
            tipo_operacion="99",
            importe=Decimal("1"),
        )
        with pytest.raises(ValueError, match="must be blank or one of"):
            validate_modelo232_vinculada_row(bad_m232, authority=operation)

        good_m232 = Modelo232VinculadaRow(
            nif="A12345678",
            pais="ES",
            tipo_operacion="01",
            importe=Decimal("1"),
        )
        assert validate_modelo232_vinculada_row(good_m232, authority=operation) is good_m232

        bad_m349 = Modelo349RectificacionRow(
            codigo_pais="DE",
            nif_comunitario="DE123456789",
            razon_social="Entidad DE",
            clave_operacion="E",
            ejercicio=str(_HORIZON - 1),
            periodo="13",
            base_rectificada=Decimal("1100"),
            base_anterior=Decimal("1000"),
        )
        with pytest.raises(NoRevisionForPeriodError):
            validate_modelo349_rectificacion_row(bad_m349, authority=operation)

        bad_m210 = Modelo210AgrupacionRentaRow(
            source_id="src-1",
            tipo_renta_code="01",
            importe=Decimal("100"),
            tipo_gravamen=Decimal("0.24"),
            pagador_mode=M210PayerMode.from_registry("unknown_payer_mode"),
            deriva_de_bien_derecho=False,
        )
        with pytest.raises((ValueError, CoreValidationError, RegistryValidationError, Exception)):
            validate_modelo210_agrupacion_renta_row(bad_m210, authority=operation)


def test_option_b_calculation_revision_and_filing_record_validate_explicitly(
    operation: GovernedFactSource,
) -> None:
    """CalculationRevision and ModeloRecord enforce governed invariants only on explicit authority."""
    valid_code = next(iter(sorted(m210_tipo_renta_code_projection(authority=operation))))
    timestamp = datetime(_HORIZON - 1, 12, 31, tzinfo=UTC)
    ref = RegistrySnapshotRef(
        modelo="156",
        revision_id=revision_selected_for("156", _HORIZON - 1, "0A").id,
        modelo_year=_HORIZON - 1,
        period="0A",
    )
    with outside_governed_fact_validation():
        bad_rev_id = derive_calculation_revision_id(
            work_unit_id="a" * 64,
            input_values_by_casilla_id={},
            binding_overrides={},
            casilla_values={},
            filing_instance_evidence=None,
            source_provenance=(),
            m210_official_tipo_renta_code="999",
        )
        bad_revision = CalculationRevision(
            calculation_revision_id=bad_rev_id,
            work_unit_id="a" * 64,
            registry_snapshot_ref=ref,
            state=CalculationRevisionState.BORRADOR,
            m210_official_tipo_renta_code="999",
            filing_instance_evidence=None,
            source_provenance=(),
            created_at=timestamp,
            updated_at=timestamp,
        )
        with pytest.raises(CoreValidationError):
            validate_calculation_revision(bad_revision, authority=operation)

        good_rev_id = derive_calculation_revision_id(
            work_unit_id="a" * 64,
            input_values_by_casilla_id={},
            binding_overrides={},
            casilla_values={},
            filing_instance_evidence=None,
            source_provenance=(),
            m210_official_tipo_renta_code=valid_code,
        )
        good_revision = create_calculation_revision(
            calculation_revision_id=good_rev_id,
            work_unit_id="a" * 64,
            registry_snapshot_ref=ref,
            state=CalculationRevisionState.BORRADOR,
            m210_official_tipo_renta_code=valid_code,
            filing_instance_evidence=None,
            source_provenance=(),
            created_at=timestamp,
            updated_at=timestamp,
            authority=operation,
        )
        assert good_revision.m210_official_tipo_renta_code == valid_code

        non_303_record = build_modelo_filing_record_for_test(
            modelo="130",
            settlement=build_iva_settlement_snapshot_for_test(),
        )
        with pytest.raises(ModeloValidationError, match="Modelo 303"):
            validate_modelo_record(non_303_record, authority=operation)

        m303_record = build_modelo_filing_record_for_test(
            modelo="303",
            settlement=build_iva_settlement_snapshot_for_test(),
        )
        assert validate_modelo_record(m303_record, authority=operation) is m303_record

        token = ClaveScopeToken.parse("A.01", authority=operation)
        assert token == ClaveScopeToken(clave="A", subclave="01")
        _ = ValidationError
