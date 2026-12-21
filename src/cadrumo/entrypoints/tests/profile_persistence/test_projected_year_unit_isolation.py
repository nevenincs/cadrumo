"""A declaration for a year no edition authors leaves every other declaration usable.

A Modelo 303 for the year before its oldest edition is created through the
production door; the registry carries the nearest edition across that year, so
the unit exists like any other. While it is held, a first-quarter Modelo 130 of
the same profile still calculates and builds its form, and the 303 form itself
builds and says the year is carried from another edition. The guard a ledger
write runs against sealed declarations reads each stored revision's state and
cited transactions without any modelo authority. Real behaviour
throughout: an isolated encrypted profile, the bundled authority, the production
creation door, calculation and form service, with every year taken from the
published registry.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ....application.modelo.work_form_models import ModeloWorkForm
from ....application.modelo.work_form_service import load_modelo_work_form
from ....application.modelo.work_lifecycle import create_work_unit
from ....core.authority_grade import RegistryAuthorityGrade
from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.schema_references import TemporalProjectionDirection
from ....domain.calculations.registry.tests.authored_editions import authored_revisions, filing_year_envelope
from ....domain.modelos.calculation_revision_source_reference import CalculationRevisionSourceReference
from ....domain.modelos.work_unit import WorkUnit
from ...adapter_composition import profile_adapter_composition
from ...adapter_composition_work_ports import build_work_lifecycle_ports
from ..modelo_operator_work_storage import SEEDED_AT, SeededOperatorWork, seeded_operator_work

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_M303 = "303"


def _year_before_the_oldest_303_edition() -> int:
    return authored_revisions(_M303)[0].valid_from.year - 1


def _create_projected_303(work: SeededOperatorWork) -> WorkUnit:
    year = _year_before_the_oldest_303_edition()
    period = Period.from_year_and_code(year, "3T")
    revision = work.operation.revision_for_context(_M303, filing_year=year, period=period.registry_token)
    return create_work_unit(
        bucket_id=work.work_unit.bucket_id,
        modelo=_M303,
        filing_year=year,
        period=period,
        revision_id=str(revision.id),
        ports=build_work_lifecycle_ports(bucket_id=work.work_unit.bucket_id),
        clock=SEEDED_AT,
        operation=work.operation,
    )


def _form(work: SeededOperatorWork, unit: WorkUnit) -> ModeloWorkForm:
    return load_modelo_work_form(
        unit.bucket_id,
        unit.modelo,
        unit.filing_year,
        unit.period,
        operation=work.operation,
        work_unit_repository=work.ports.work_unit_repository,
        calculation_repository=work.ports.calculation_repository,
        verification_repository=work.ports.verification_repository,
        admission=work.admit(),
        language=OutputLanguage.EN,
    ).form


def test_a_projected_303_unit_leaves_another_modelo_calculable_and_its_form_readable(tmp_path: Path) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=filing_year_envelope().horizon) as work,
    ):
        projected = _create_projected_303(work)
        revision = work.recalculate()
        form = _form(work, work.work_unit)
        projected_form = _form(work, projected)

    assert revision.work_unit_id == work.work_unit_id
    assert str(form.modelo) == "130"
    assert projected_form.year_projection.direction is TemporalProjectionDirection.BACKWARD
    assert projected_form.year_projection.reachable_grade is not RegistryAuthorityGrade.FILING
    assert projected_form.year_projection.words is not None


def test_the_ledger_guard_reads_each_revision_reference_the_catalogue_holds(tmp_path: Path) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=filing_year_envelope().horizon) as work,
    ):
        _create_projected_303(work)
        work.recalculate()
        references = work.ports.calculation_repository.load_source_references()
        catalogue = work.ports.calculation_repository.load(operation=work.operation)

    assert references, "no stored revision, so this proves nothing"
    assert {reference.calculation_revision_id: reference for reference in references} == {
        revision.calculation_revision_id: CalculationRevisionSourceReference(
            calculation_revision_id=revision.calculation_revision_id,
            work_unit_id=revision.work_unit_id,
            state=revision.state,
            source_transaction_ids=tuple(revision.source_transaction_ids),
        )
        for revision in catalogue.values()
    }
