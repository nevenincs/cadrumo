"""Option B encrypted-SQL roundtrip tests running outside ambient governed-fact scope."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from .....core.errors.hierarchy import CoreValidationError
from .....core.period import Period
from .....core.prorrata_register import ProrrataProvisionalProvenance, ProrrataRegisterRegime
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.irnr_tipo_renta import m210_tipo_renta_code_projection
from .....domain.calculations.registry.schema_references import RegistrySnapshotRef
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_selected_for
from .....domain.calculations.registry.tests.fact_scope import outside_governed_fact_validation
from .....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from .....domain.modelos.errors import ModeloValidationError
from .....domain.modelos.filing_record import ModeloRecordCatalogue
from .....domain.modelos.m156_rows import Modelo156AfiliadoRow, Modelo156MonthlyContribution
from .....domain.modelos.tests.filing_record_test_support import (
    build_iva_settlement_snapshot_for_test,
    build_modelo_filing_record_for_test,
)
from .....domain.modelos.tests.work_unit_catalogue_support import build_work_unit_catalogue
from .....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from .....domain.prorrata_register.register import (
    ProrrataRegister,
    ProrrataRegisterEntry,
    ProrrataRegisterValidationError,
)
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..modelos_calculation import CalculationRevisionCatalogueRepository
from ..modelos_filing import ModeloRecordCatalogueRepository
from ..modelos_work_units import WorkUnitCatalogueRepository
from ..prorrata_register import ProrrataRegisterRepository

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "30330300-0000-4000-8000-000000000901"


def test_modelos_filing_repository_roundtrips_with_explicit_authority(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """ModeloRecordCatalogueRepository reads/writes with explicit authority outside ambient scope."""
    record = build_modelo_filing_record_for_test(
        modelo="303",
        settlement=build_iva_settlement_snapshot_for_test(),
    )
    catalogue = ModeloRecordCatalogue(records={record.filing_record_id: record})

    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
        outside_governed_fact_validation(),
    ):
        repo = ModeloRecordCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        repo.save(catalogue, operation=authority_operation)
        reloaded, revision_id = repo.load_revisioned(operation=authority_operation)
        assert reloaded == catalogue
        assert revision_id

        invalid_record = build_modelo_filing_record_for_test(
            modelo="130",
            settlement=build_iva_settlement_snapshot_for_test(),
        )
        invalid_catalogue = ModeloRecordCatalogue(records={invalid_record.filing_record_id: invalid_record})
        with pytest.raises(ModeloValidationError, match="Modelo 303"):
            repo.save(invalid_catalogue, operation=authority_operation)


def test_modelos_calculation_repository_roundtrips_with_explicit_authority(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """CalculationRevisionCatalogueRepository validates and serializes under explicit authority."""
    valid_code = next(iter(sorted(m210_tipo_renta_code_projection(authority=operation))))
    timestamp = datetime(_HORIZON - 1, 12, 31, tzinfo=UTC)
    ref = RegistrySnapshotRef(
        modelo="156",
        revision_id=revision_selected_for("156", _HORIZON - 1, "0A").id,
        modelo_year=_HORIZON - 1,
        period="0A",
    )
    period = Period.from_year_and_code(_HORIZON - 1, "0A")
    work_unit_id = derive_work_unit_id(
        bucket_id=_BUCKET_ID,
        modelo="156",
        filing_year=_HORIZON - 1,
        period=period,
        revision_id=revision_selected_for("156", _HORIZON - 1, "0A").id,
    )
    work_unit = WorkUnit(
        work_unit_id=work_unit_id,
        bucket_id=_BUCKET_ID,
        modelo="156",
        filing_year=_HORIZON - 1,
        period=period,
        revision_id=revision_selected_for("156", _HORIZON - 1, "0A").id,
        name=f"156-{_HORIZON - 1}-0A",
        created_at=timestamp,
        updated_at=timestamp,
    )
    months = tuple(Modelo156MonthlyContribution(month=month, amount=Decimal("1")) for month in range(1, 13))
    row = Modelo156AfiliadoRow(nif="12345678Z", numero_afiliacion="0" * 12, cotizaciones=months)
    rev_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values={},
        detail_rows=(row,),
        filing_instance_evidence=None,
        source_provenance=(),
        m210_official_tipo_renta_code=valid_code,
    )
    revision = CalculationRevision(
        calculation_revision_id=rev_id,
        work_unit_id=work_unit_id,
        registry_snapshot_ref=ref,
        state=CalculationRevisionState.BORRADOR,
        detail_rows=(row,),
        m210_official_tipo_renta_code=valid_code,
        filing_instance_evidence=None,
        source_provenance=(),
        created_at=timestamp,
        updated_at=timestamp,
    )
    catalogue = CalculationRevisionCatalogue(revisions={rev_id: revision})

    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
        outside_governed_fact_validation(),
    ):
        WorkUnitCatalogueRepository(objects=profile.repository).save(build_work_unit_catalogue((work_unit,)))
        repo = CalculationRevisionCatalogueRepository(objects=profile.repository)
        repo.save(catalogue, operation=operation)
        reloaded, _revision_id = repo.load_revisioned(operation=operation)
        assert reloaded == catalogue

        bad_row = Modelo156AfiliadoRow(nif="12345678Z", numero_afiliacion="0" * 11, cotizaciones=months)
        bad_id = derive_calculation_revision_id(
            work_unit_id=work_unit_id,
            input_values_by_casilla_id={},
            binding_overrides={},
            casilla_values={},
            detail_rows=(bad_row,),
            filing_instance_evidence=None,
            source_provenance=(),
        )
        bad_revision = CalculationRevision(
            calculation_revision_id=bad_id,
            work_unit_id=work_unit_id,
            registry_snapshot_ref=ref,
            state=CalculationRevisionState.BORRADOR,
            detail_rows=(bad_row,),
            filing_instance_evidence=None,
            source_provenance=(),
            created_at=timestamp,
            updated_at=timestamp,
        )
        with pytest.raises(CoreValidationError):
            repo.save(CalculationRevisionCatalogue(revisions={bad_id: bad_revision}), operation=operation)


def test_prorrata_register_repository_roundtrips_with_explicit_authority(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """ProrrataRegisterRepository encodes and decodes under explicit authority outside ambient scope."""
    entry = ProrrataRegisterEntry(
        ejercicio=_HORIZON - 1,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        provisional_percentage=Decimal("75"),
        provisional_provenance=ProrrataProvisionalProvenance.from_registry("aeat_autorizada"),
        authorisation_reference="AEAT-AUTH-2025-0001",
        source_registry_snapshot_refs=(),
    )
    register = ProrrataRegister(entries=(entry,))

    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile,
        outside_governed_fact_validation(),
    ):
        repo = ProrrataRegisterRepository(objects=profile.repository)
        repo.save(register, operation=operation)
        loaded = repo.load(operation=operation)
        assert loaded == register

        invalid_entry = ProrrataRegisterEntry(
            ejercicio=_HORIZON - 1,
            regime=ProrrataRegisterRegime.from_registry("general"),
            especial_transition=None,
            provisional_percentage=Decimal("75"),
            provisional_provenance=ProrrataProvisionalProvenance.from_registry("aeat_autorizada"),
            authorisation_reference=None,
            source_registry_snapshot_refs=(),
        )
        with pytest.raises(ProrrataRegisterValidationError, match="requires an authorisation_reference"):
            repo.save(ProrrataRegister(entries=(invalid_entry,)), operation=operation)
