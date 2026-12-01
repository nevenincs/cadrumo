"""Verification blocks a return the export would refuse: an unidentified filer, or XML content no file holds."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.deadlines.models import IVARegime

from ....core.authority_grade import RegistryAuthorityGrade
from ....core.period import Period
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.deadlines.models import TaxpayerProfile
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.verification_report import ModeloVerificationFinding, ModeloVerificationFindingSeverity
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ..export_content_findings import EXPORT_IDENTITY_MISSING_KEY
from ..preconditions import ModeloPreconditionFailure
from ..verification_revision_findings import collect_revision_verification_findings
from .advisory_diagnostic_repositories import EmptyTransactionCatalogueRepository
from .invoice_catalogue_fake import InvoiceCatalogueFake

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_T0 = datetime(1980, 1, 15, 12, 0, 0, tzinfo=UTC)
_KEY_PREFIX = "application.modelo.findings.xml_"


def _verification_findings(
    modelo_code: str, period_code: str
) -> tuple[list[ModeloVerificationFinding], dict[int, ModeloPreconditionFailure]]:
    """Run the real revision verification for a filer whose profile holds no identity."""
    modelo = ModeloCode(modelo_code)
    with bundled_indexed_authority().operation() as operation:
        filing_year = max(
            year
            for year in operation.supported_filing_years().years
            if operation.reachable_authority_grade(modelo_code, filing_year=year, period=period_code)
            is RegistryAuthorityGrade.FILING
        )
        period = Period.from_year_and_code(filing_year, period_code)
        revision_id = str(operation.snapshot(modelo_code, filing_year=filing_year, period=period_code).revision.id)
        work_unit = WorkUnit(
            work_unit_id=derive_work_unit_id(
                bucket_id="export-content",
                modelo=modelo,
                filing_year=filing_year,
                period=period,
                revision_id=revision_id,
            ),
            bucket_id="export-content",
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            revision_id=revision_id,
            name=f"{modelo_code}-{filing_year}-{period_code}",
            created_at=_T0,
            updated_at=_T0,
        )
        target = CalculationRevision(
            calculation_revision_id=derive_calculation_revision_id(
                work_unit_id=work_unit.work_unit_id,
                input_values_by_casilla_id={},
                binding_overrides={},
                casilla_values={},
                filing_instance_evidence=None,
                source_provenance=(),
            ),
            work_unit_id=work_unit.work_unit_id,
            registry_snapshot_ref=RegistrySnapshotRef(
                modelo=modelo,
                revision_id=revision_id,
                modelo_year=filing_year,
                period=period_code,
            ),
            state=CalculationRevisionState.BORRADOR,
            input_values_by_casilla_id={},
            casilla_values={},
            observations=(),
            created_at=_T0,
            updated_at=_T0,
            filing_instance_evidence=None,
            source_provenance=(),
        )
        findings, _resolved, _missing, failures = collect_revision_verification_findings(
            work_unit=work_unit,
            target=target,
            profile=TaxpayerProfile(tax_id="X0001500M", iva_regime=IVARegime("GENERAL")),
            transaction_repository=EmptyTransactionCatalogueRepository(bucket_id=work_unit.bucket_id),
            invoice_repository=InvoiceCatalogueFake(),
            rectification_evidence_recordable=False,
            operation=operation,
            work_profile=None,
        )
    return findings, failures


def _content_findings(modelo_code: str, period_code: str) -> list[ModeloVerificationFinding]:
    findings, failures = _verification_findings(modelo_code, period_code)
    matching = [finding for finding in findings if finding.message_locale_key.startswith(_KEY_PREFIX)]
    assert all(failures[id(finding)].scenario_id.endswith("xml_return_content.refused") for finding in matching)
    return matching


@pytest.mark.parametrize(
    ("modelo_code", "period_code"),
    [pytest.param("100", "0A", id="xml-dictionary"), pytest.param("303", "1T", id="fixed-width")],
)
def test_a_return_whose_profile_does_not_identify_the_filer_blocks_naming_each_fact(
    modelo_code: str, period_code: str
) -> None:
    findings, failures = _verification_findings(modelo_code, period_code)
    (finding,) = [finding for finding in findings if finding.message_locale_key == EXPORT_IDENTITY_MISSING_KEY]

    assert finding.severity is ModeloVerificationFindingSeverity.BLOCKING
    assert finding.casilla_id is None
    # No profile is stored: the tax id is owed, and the entity type that decides which name is.
    assert finding.message_facts == {
        "modelo": modelo_code,
        "profile_fields": "identity.tax_id,taxpayer_type.entity_type",
    }
    assert finding.legal_refs
    assert finding.source_refs
    assert failures[id(finding)].scenario_id == "modelo.work.verify.export_identity.missing"


def test_an_xml_return_with_no_identity_is_named_by_the_identity_finding_alone() -> None:
    assert _content_findings("100", "0A") == []


def test_a_fixed_width_return_is_not_judged_by_the_content_check() -> None:
    assert _content_findings("130", "1T") == []
