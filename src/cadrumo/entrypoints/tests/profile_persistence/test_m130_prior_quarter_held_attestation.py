"""A figure stated over an earlier Modelo 130 quarter the application holds names that quarter and its door.

Box 05 of a later quarter carries the pagos fraccionados of the earlier ones
(RIRPF art. 110.3.c). Where the application holds no earlier quarter, the filer's
stated figure stands in for it. Where it holds one recorded as presented here,
that record decides the carry, so the statement is refused under its own code,
naming the quarter and binding its declaration to the door that records the
return the AEAT holds; recording the filed figures through that door makes the
later quarter carry them.

Real behaviour throughout: an isolated encrypted profile, the bundled authority,
the production edit executor, external-filing import and calculation, with the
year taken from the published support envelope.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....application.modelo.action_errors import ModeloEditPriorValueSourceHeldError
from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ....application.modelo.external_import_actions import import_external_filing_evidence
from ....core.casilla_id import validated_casilla_id
from ....core.operator_action_enums import ActionArgumentStatus
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ....domain.modelos.filing_record import (
    AeatConfirmationState,
    ExternalEvidenceKind,
    FilingDeclarationKind,
    FilingOrigin,
    ModeloRecord,
    derive_filing_record_id,
)
from ....domain.modelos.filing_repository import upsert_filing_record
from ...adapter_composition import profile_adapter_composition
from ..modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PRIOR_PAYMENTS = "modelo-130-pagos-fraccionados-anteriores"
_STATED = Decimal("412.50")
_FILED = Decimal("300.00")
_ACTOR = "operator-test"


def _year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.floor + 1


@contextmanager
def _second_quarter(tmp_path: Path) -> Generator[SeededOperatorWork]:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=_year(), period_code="2T") as work,
    ):
        yield work


def _attest(work: SeededOperatorWork, value: Decimal) -> object:
    intent = ModeloBindingEditIntentV1(
        address=ModeloEditBindingAddressV1(binding_id=_PRIOR_PAYMENTS),
        kind=ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE,
        value=value,
    )
    return work.apply(binding=(intent,)).refusal


def _present_locally(first: SeededOperatorWork) -> None:
    """Record the first quarter's own calculation as presented here, its AEAT confirmation pending."""
    revision = first.recalculate()
    unit = first.work_unit
    record_id = derive_filing_record_id(
        work_unit_id=unit.work_unit_id, calculation_revision_id=revision.calculation_revision_id, filed_by=_ACTOR
    )
    filings = first.ports.filing_repository
    filings.save(
        upsert_filing_record(
            filings.load(operation=published_authority_operation()),
            ModeloRecord(
                filing_record_id=record_id,
                work_unit_id=unit.work_unit_id,
                calculation_revision_id=revision.calculation_revision_id,
                bucket_id=unit.bucket_id,
                modelo=unit.modelo,
                filing_year=unit.filing_year,
                period=unit.period,
                filed_at=unit.updated_at,
                filed_by=_ACTOR,
                origin=FilingOrigin.LOCAL,
                confirmation=AeatConfirmationState.PENDIENTE,
                declaration_kind=FilingDeclarationKind.ORIGINAL,
            ),
        ),
        operation=published_authority_operation(),
    )


def test_a_figure_stated_where_no_earlier_quarter_is_held_is_carried(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with _second_quarter(tmp_path) as work:
        work.sibling("1T").recalculate()
        refusal = _attest(work, _STATED)
        carried = work.require_head().input_values_by_casilla_id.get("05")

    assert refusal is None
    assert carried is not None and Decimal(str(carried)) == _STATED


def test_a_figure_stated_over_a_locally_presented_quarter_names_it_and_binds_its_declaration_to_the_door(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with _second_quarter(tmp_path) as work:
        first = work.sibling("1T")
        _present_locally(first)
        refusal = _attest(work, _STATED)
        head = work.head()

    assert isinstance(refusal, ModeloEditPriorValueSourceHeldError)
    assert refusal.context is not None
    assert refusal.context["source"] == f"130 1T {_year()}"
    failure = refusal.precondition_failure
    assert failure is not None
    verdict = failure.verdict
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.modelo.filing_record.import"
    bound = {item.argument_name: item for item in verdict.argument_bindings}
    assert bound["work_unit_id"].status is ActionArgumentStatus.RESOLVED
    assert bound["work_unit_id"].value == first.work_unit.work_unit_id
    assert {name for name, item in bound.items() if item.status is ActionArgumentStatus.MISSING} == {"evidence_kind"}
    assert "evidence_reference_id" not in bound
    # Nothing was recorded.
    assert head is None or _PRIOR_PAYMENTS not in head.binding_overrides


def test_the_filed_figures_recorded_through_the_door_are_carried_into_the_later_quarter(tmp_path: Path) -> None:
    with _second_quarter(tmp_path) as work:
        first = work.sibling("1T")
        _present_locally(first)
        ports = work.ports
        import_external_filing_evidence(
            work_unit_id=first.work_unit.work_unit_id,
            casilla_values={
                validated_casilla_id("07", surface="filed first quarter"): _FILED,
                validated_casilla_id("19", surface="filed first quarter"): _FILED,
            },
            evidence_kind=ExternalEvidenceKind.AEAT_CSV_REGISTER,
            evidence_reference_id=f"SYNTHETICCSV130{_year()}1T",
            work_unit_repository=ports.work_unit_repository,
            calculation_repository=ports.calculation_repository,
            filing_repository=ports.filing_repository,
            bucket_event_repository=ports.bucket_event_repository,
            observation_repository=ports.observation_repository,
            operation=work.operation,
        )
        carried = work.recalculate().input_values_by_casilla_id.get("05")

    assert carried is not None and Decimal(str(carried)) == _FILED
