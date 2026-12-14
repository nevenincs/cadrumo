"""A Modelo 100 names every profile fact it is owed at once: up front on the form, and in a refused calculation.

The Modelo 100 reads the taxpayer's birth date for the personal minimum's age
increase (Ley 35/2006 art. 57) and the autonomous community of residence for
the regional scale (art. 74). Neither is a figure the filer states on the
declaration; both live in the profile. A profile stating neither is owed both,
so the to-do list names both before the first calculation, and a calculation
refused for one names the other beside it with a door to each, rather than one
fact per refusal.

Real behaviour throughout: an isolated encrypted profile, the bundled
authority, the production calculation executor and workbench read, every
Modelo 100 year the registry's support envelope admits.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ....application.modelo.work_form_service import load_modelo_work_form
from ....application.modelo.workbench_read import read_modelo_workbench_form
from ....application.operations.next_step import (
    OperationOpenProfileFieldStepV1,
    error_further_steps,
    error_next_step,
)
from ....core.authority_grade import RegistryAuthorityGrade
from ....core.errors.error_codes import resolve_error_message
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.errors import FilingYearOutsideSupportEnvelopeError
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ....domain.user_profile.tests.general_regime_facts import RENTA_UNMARRIED_TAXPAYER_FACTS
from ....domain.user_profile.values import UserProfileFact
from ...adapter_composition import profile_adapter_composition
from ...operation_composition_inputs import build_modelo_workbench_read_ports
from ..modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work
from ..production_operation_registry import production_operation_registry

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BIRTH_DATE = "renta_taxpayer.birth_date"
_CCAA = "tax_residence.ccaa"
#: A taxpayer whose profile states every renta fact but the birth date, and no autonomous community.
_WITHOUT_BIRTH_DATE_OR_CCAA = tuple(fact for fact in RENTA_UNMARRIED_TAXPAYER_FACTS if fact.path != _BIRTH_DATE)


def _renta_years() -> tuple[int, ...]:
    """The Modelo 100 years the envelope admits at calculation grade."""
    support = published_supported_filing_years()
    assert support is not None
    admitted: list[int] = []
    for year in sorted(support.years):
        try:
            published_authority_operation().snapshot(
                "100", filing_year=year, period="0A", grade=RegistryAuthorityGrade.CALCULATION
            )
        except FilingYearOutsideSupportEnvelopeError:
            continue
        admitted.append(year)
    return tuple(admitted)


def _requirement_paths(work: SeededOperatorWork) -> list[str]:
    read = read_modelo_workbench_form(
        work.work_unit_id,
        bucket_id=work.work_unit.bucket_id,
        ports=build_modelo_workbench_read_ports(work.work_unit.bucket_id, work.operation),
        operation=work.operation,
        operation_contracts=production_operation_registry().public_contract_set,
        language=OutputLanguage.ES,
    )
    paths: list[str] = []
    for requirement in read.profile_requirements:
        assert requirement.next_step is not None
        assert requirement.label != requirement.next_step.path, requirement.label
        paths.append(requirement.next_step.path)
    return paths


@pytest.mark.parametrize("year", _renta_years())
def test_the_form_names_every_profile_fact_the_calculation_reads_before_the_first_one(
    tmp_path: Path, year: int
) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(
            tmp_path,
            modelo="100",
            filing_year=year,
            period_code="0A",
            extra_facts=_WITHOUT_BIRTH_DATE_OR_CCAA,
            without_facts=(_BIRTH_DATE, _CCAA),
        ) as renta,
    ):
        paths = _requirement_paths(renta)

    assert {_BIRTH_DATE, _CCAA} <= set(paths), paths
    assert len(paths) == len(set(paths))


@pytest.mark.parametrize("year", _renta_years())
def test_a_profile_stating_them_is_owed_none_of_them(tmp_path: Path, year: int) -> None:
    stated = (UserProfileFact(path=_CCAA, value="madrid"), *RENTA_UNMARRIED_TAXPAYER_FACTS)
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="100", filing_year=year, period_code="0A", extra_facts=stated) as renta,
    ):
        paths = _requirement_paths(renta)

    assert not {_BIRTH_DATE, _CCAA} & set(paths), paths


def _no_carry_pending(work: SeededOperatorWork) -> tuple[ModeloBindingEditIntentV1, ...]:
    """The filer's statements, one per carry the form offers to state, that no earlier-ejercicio carry is pending.

    With no earlier return held, these are what the filer ticks first; only
    then is the calculation refused for the profile facts.
    """
    unit = work.work_unit
    form = load_modelo_work_form(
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
    return tuple(
        ModeloBindingEditIntentV1(
            address=ModeloEditBindingAddressV1(binding_id=binding_id),
            kind=ModeloEditBindingIntentKind.ATTEST_NO_AMOUNT,
        )
        for binding_id in sorted({binding for item in form.carry_attestations for binding in item.binding_ids})
    )


@pytest.mark.parametrize("year", _renta_years())
def test_an_edit_refused_for_profile_facts_names_every_one_with_a_door_to_each(
    tmp_path: Path, year: int, operation: PinnedAuthorityOperation
) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(
            tmp_path,
            modelo="100",
            filing_year=year,
            period_code="0A",
            extra_facts=_WITHOUT_BIRTH_DATE_OR_CCAA,
            without_facts=(_BIRTH_DATE, _CCAA),
        ) as renta,
    ):
        statements = _no_carry_pending(renta)
        assert statements
        applied = renta.apply(binding=statements)
        head = renta.head()

    assert head is None
    refusal = applied.refusal
    assert refusal is not None
    context = refusal.context
    assert context is not None, refusal
    fields = str(context["profile_fields"]).split(", ")
    assert {_BIRTH_DATE, _CCAA} <= set(fields), fields
    assert len(fields) == len(set(fields))
    words = resolve_error_message(refusal, locale="es")
    for path in fields:
        assert path not in words
    first = error_next_step(refusal, OutputLanguage.ES)
    assert isinstance(first, OperationOpenProfileFieldStepV1)
    doors = [first, *error_further_steps(refusal, OutputLanguage.ES)]
    assert [step.path for step in doors if isinstance(step, OperationOpenProfileFieldStepV1)] == fields
