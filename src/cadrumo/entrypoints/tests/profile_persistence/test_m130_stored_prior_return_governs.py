"""A figure stated for last year's Modelo 100 gives way to that return once the application holds it.

Box 13 of a Modelo 130 is the minoración of RIRPF art. 110.3.c, read from the
previous year's net activity income: 100,00 euros when it was 9.000 euros or
less. While the application holds no Modelo 100 of that year, the filer states
the figure. A Modelo 100 of that year worked here and never presented is no
such return: it is not presented, so the stated figure applies, and the form
says so in the words served beside the statement. Once that return is stored as
presented (or received from the AEAT), the form says the return decides the
carry and a figure can no longer be stated over it. The calculation follows the
same rule, read through the same predicate: the stored return's net income
decides box 13, and the stale statement stays visible as the filer's, marked as
no longer used and withdrawable, never silently winning.

Driven through the production edit and calculation executors and the form
loading service over real encrypted storage, for every supported filing year of
the registry envelope whose previous year it also admits.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority

from ....adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from ....application.calculations.observations_repository import ObservationSourceKind
from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditAdmittedV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ....application.modelo.work_form_field_vocabulary import ModeloFormBindingAddressV1
from ....application.modelo.work_form_models import ModeloFormField, ModeloWorkForm
from ....application.modelo.work_form_prior_value_models import (
    ModeloFormPriorValueAttestation,
    ModeloFormPriorValueRefusal,
)
from ....application.modelo.work_form_service import load_modelo_work_form
from ....application.modelo.work_lifecycle import create_work_unit
from ....core.casilla_id import validated_casilla_id
from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.bindings import RegistryModeloObservation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.registry_observations import (
    registry_grounded_observations,
    revision_id_for_observation,
)
from ...adapter_composition import profile_adapter_composition
from ...adapter_composition_work_ports import build_work_lifecycle_ports
from ..modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PRIOR_NET_INCOME = "irpf.previous_year_economic_activity_net_income"
_STATED = Decimal("30000")
_STORED_NET = Decimal("1092.50")
_CAPTURED_AT = datetime(filing_year_envelope().horizon, 1, 10, 10, 0, tzinfo=UTC)


def _years() -> tuple[int, ...]:
    years = frozenset(filing_year_envelope().years)
    return tuple(sorted(year for year in years if year - 1 in years))


def _form(work: SeededOperatorWork) -> ModeloWorkForm:
    admission = work.admit()
    assert isinstance(admission, ModeloEditAdmittedV1)
    return load_modelo_work_form(
        work.work_unit.bucket_id,
        work.work_unit.modelo,
        work.work_unit.filing_year,
        work.work_unit.period,
        operation=work.operation,
        work_unit_repository=work.ports.work_unit_repository,
        calculation_repository=work.ports.calculation_repository,
        verification_repository=work.ports.verification_repository,
        admission=admission,
        language=OutputLanguage.ES,
    ).form


def _store_last_years_return(work: SeededOperatorWork) -> None:
    """Store last year's Modelo 100 as filed: its activity net income is the 0224 box, the others zero."""
    year = work.work_unit.filing_year - 1
    values = {
        validated_casilla_id(box, surface="m100"): (_STORED_NET if box == "0224" else Decimal("0"))
        for box in ("0224", "1479", "1553", "1577")
    }
    observation = RegistryModeloObservation(
        modelo="100",
        filing_year=year,
        period="0A",
        observations=registry_grounded_observations(modelo="100", filing_year=year, period="0A", casilla_values=values),
    )
    repository = work.ports.observation_repository
    assert isinstance(repository, CalculationObservationRepository)
    with bundled_indexed_authority().operation() as operation:
        repository.save(
            repository.prepare_observation_envelope(
                observation,
                source_kind=ObservationSourceKind.APP_FILING,
                captured_at=_CAPTURED_AT,
                stamped_revision_id=revision_id_for_observation(observation),
                operation=operation,
            )
        )


def _work_last_years_return(work: SeededOperatorWork) -> None:
    """Open last year's Modelo 100 as a declaration worked here, never exported nor registered as presented.

    Its calculation stops on carries this profile never stated, as a declaration still being worked does;
    what it is to the carry is the same either way: a declaration of this application, not a return held.
    """
    year = work.work_unit.filing_year - 1
    period = Period.from_year_and_code(year, "0A")
    create_work_unit(
        bucket_id=work.work_unit.bucket_id,
        modelo="100",
        filing_year=year,
        period=period,
        revision_id=str(work.operation.revision_for_context("100", filing_year=year, period=period.registry_token).id),
        ports=build_work_lifecycle_ports(bucket_id=work.work_unit.bucket_id),
        clock=_CAPTURED_AT,
        operation=work.operation,
    )


def _entry(form: ModeloWorkForm) -> ModeloFormPriorValueAttestation:
    (entry,) = [item for item in form.prior_value_attestations if item.binding_id == _PRIOR_NET_INCOME]
    return entry


def _stated(work: SeededOperatorWork) -> None:
    stated = work.apply(
        binding=(
            ModeloBindingEditIntentV1(
                address=ModeloEditBindingAddressV1(binding_id=_PRIOR_NET_INCOME),
                kind=ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE,
                value=_STATED,
            ),
        )
    )
    assert stated.refusal is None, stated.refusal


def _withdrawal(binding_id: str) -> tuple[ModeloBindingEditIntentV1, ...]:
    return (
        ModeloBindingEditIntentV1(
            address=ModeloEditBindingAddressV1(binding_id=binding_id),
            kind=ModeloEditBindingIntentKind.REMOVE_OVERRIDE,
        ),
    )


def _carry(form: ModeloWorkForm) -> ModeloFormField:
    (field,) = [
        item
        for item in form.fields()
        if isinstance(item.edit_address, ModeloFormBindingAddressV1)
        and item.edit_address.binding_id == _PRIOR_NET_INCOME
    ]
    return field


@pytest.mark.parametrize("year", _years())
def test_the_stored_return_decides_the_minoracion_over_a_figure_stated_before_it_was_held(
    tmp_path: Path, year: int, *, operation: PinnedAuthorityOperation
) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=year, period_code="1T") as quarter,
    ):
        _stated(quarter)
        before = quarter.require_head()
        stated_form = _form(quarter)
        _store_last_years_return(quarter)
        after = quarter.recalculate()
        held_form = _form(quarter)
        withdrawn = quarter.apply(binding=_withdrawal(_PRIOR_NET_INCOME))
        assert withdrawn.refusal is None, withdrawn.refusal
        clean = quarter.require_head()
        clean_form = _form(quarter)

    # Stated above the 12.000 euro limit, the minoración was nil; the box is marked as the filer's figure.
    assert before.casilla_values["13"] == Decimal("0")
    assert _carry(stated_form).stated_prior_value is not None
    applies = _entry(stated_form)
    assert applies.stated and applies.admitted and applies.refusal_reason is None
    assert applies.standing_words is not None and "Se usa la cifra que indicaste" in applies.standing_words

    # The stored return nets 1.092,50, under 9.000: RIRPF art. 110.3.c gives 100,00 euros.
    assert after.casilla_values["13"] == Decimal("100")
    layer = after.operator_layer
    assert layer is not None
    assert Decimal(layer.binding_overrides[_PRIOR_NET_INCOME]) == _STATED
    assert _PRIOR_NET_INCOME in layer.value_attestations
    entry = _entry(held_form)
    assert entry.stated and not entry.admitted
    assert entry.refusal_reason is ModeloFormPriorValueRefusal.SOURCE_HELD
    assert entry.standing_words is not None and "ya no se usa" in entry.standing_words
    assert entry.withdrawal is not None and _PRIOR_NET_INCOME in entry.withdrawal.binding_ids
    carry = _carry(held_form)
    assert carry.stated_prior_value is None
    assert carry.value == _STORED_NET

    assert clean.casilla_values["13"] == Decimal("100")
    assert clean.operator_layer is None or _PRIOR_NET_INCOME not in clean.operator_layer.value_attestations
    cleared = _entry(clean_form)
    assert not cleared.stated and cleared.withdrawal is None and cleared.standing_words is None


@pytest.mark.parametrize("year", _years())
def test_a_return_only_worked_here_leaves_the_stated_figure_deciding_and_says_so(tmp_path: Path, year: int) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=year, period_code="1T") as quarter,
    ):
        _stated(quarter)
        _work_last_years_return(quarter)
        head = quarter.recalculate()
        form = _form(quarter)

    # Last year's 100 is worked here, not presented: the 30.000 stated is over 12.000, so no minoración.
    assert head.casilla_values["13"] == Decimal("0")
    layer = head.operator_layer
    assert layer is not None and Decimal(layer.binding_overrides[_PRIOR_NET_INCOME]) == _STATED
    entry = _entry(form)
    assert entry.stated and entry.admitted
    assert entry.refusal_reason is None and entry.refusal_words is None
    assert entry.standing_words is not None and "no está registrada aquí como presentada" in entry.standing_words
    assert _carry(form).stated_prior_value is not None
