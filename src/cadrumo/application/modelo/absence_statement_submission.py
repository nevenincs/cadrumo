"""Stage a statement that nothing is pending, or that there is none, as one edit of the declaration.

The work form serves a statement for every family of figures that holds no value and that the
filer can state holds nothing (:mod:`.work_form_carry_attestation`): an amount carried from an
earlier ejercicio, or the work-income boxes no payer certificate fills. A frontend that makes the
statement without drawing the form stages exactly what the form names, one ``attest_no_amount``
intent per binding, against the baseline its form read admitted, so the statement is checked and
applied by the edit contract like any change the window stages. A statement of a family stated row
by row names its row on every intent it stages. A declaration with nothing left to state is refused
before anything is staged, in the words of the family asked about.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from ...core.absence_attestation_family import (
    PRIOR_CARRY_FAMILIES,
    RECORDS_NONE_FAMILIES,
    ROW_GRAIN_FAMILIES,
    AbsenceAttestationFamily,
)
from ...domain.calculations.registry.ids import BindingId
from ...domain.modelos.errors import ModeloError
from ..operator_actions.models import PreconditionVerdict
from .edit_contract import ModeloEditMutationFamily
from .edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditBaselineV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
    ModeloEditSubmissionV1,
)
from .refusal_door_verdicts import operator_choice_verdict
from .work_form_models import ModeloFormCarryAttestation

# A row family's carries are amounts earlier ejercicios left pending, so its refusal takes the carries' words.
_WORDED_FAMILIES: Final[frozenset[AbsenceAttestationFamily]] = (
    PRIOR_CARRY_FAMILIES
    | ROW_GRAIN_FAMILIES
    | RECORDS_NONE_FAMILIES
    | {AbsenceAttestationFamily.RENTA_TRABAJO_INCOME_NOT_STATED}
)
if frozenset(AbsenceAttestationFamily) != _WORDED_FAMILIES:
    raise ValueError("every statement family needs the words of its nothing-open refusal")


def _nothing_open_reason(family: AbsenceAttestationFamily) -> str:
    """The catalogue reason of the refusal that ``family`` has nothing left to state, in its own words."""
    if family is AbsenceAttestationFamily.RENTA_TRABAJO_INCOME_NOT_STATED:
        return "trabajo_income_nothing_open"
    if family.records_none:
        return "records_none_nothing_open"
    return "prior_carries_nothing_open"


def _nothing_open_verdict(family: AbsenceAttestationFamily) -> str:
    """The decision reason of the same refusal."""
    if family is AbsenceAttestationFamily.RENTA_TRABAJO_INCOME_NOT_STATED:
        return "work_income_nothing_open"
    if family.records_none:
        return "records_none_nothing_open"
    return "prior_carry_nothing_open"


type _StatedAddress = tuple[BindingId, str | None]
"""A binding the statement answers and the row it names, ``None`` for a declaration-wide carry."""


class ModeloAbsenceStatementNothingOpenError(ModeloError):
    """The declaration holds no figure of the asked family that the statement could answer.

    Every figure already holds a value, from a stored earlier return, an entry or an earlier
    statement, or the declaration reads none. Nothing was staged.
    """

    def __init__(
        self,
        *,
        modelo: str,
        filing_year: int,
        family: AbsenceAttestationFamily,
        precondition_verdict: PreconditionVerdict,
    ) -> None:
        """Name the declaration the filer asked about, in the words of the family."""
        super().__init__(
            translated_message=f"application.modelo.errors.{_nothing_open_reason(family)}",
            context={"modelo": modelo, "filing_year": filing_year},
            precondition_verdict=precondition_verdict,
        )


def absence_statement_submission(
    baseline: ModeloEditBaselineV1,
    attestations: Iterable[ModeloFormCarryAttestation],
    *,
    family: AbsenceAttestationFamily,
) -> ModeloEditSubmissionV1:
    """One ``attest_no_amount`` intent for each binding the form's statements of ``family`` name, against ``baseline``.

    Statements of another family are left out, so one family's wording never states another's figures.
    A statement that names a row puts its row on each of its intents. Raises
    :class:`ModeloAbsenceStatementNothingOpenError` when the form serves no statement of the family, so
    no empty edit is ever submitted.
    """
    addresses = sorted(
        {
            (binding_id, attestation.row_identity)
            for attestation in attestations
            if attestation.family is family
            for binding_id in attestation.binding_ids
        },
        key=lambda address: (address[0], address[1] or ""),
    )
    return _stated_absence(baseline, addresses, family=family)


def prior_carry_absence_submission(
    baseline: ModeloEditBaselineV1, attestations: Iterable[ModeloFormCarryAttestation]
) -> ModeloEditSubmissionV1:
    """One ``attest_no_amount`` intent for each carry the form's statements of any earlier-ejercicio family name.

    One statement may cover several carry families at once, because the calculation refuses while any
    family stays unstated; statements of a family outside ``PRIOR_CARRY_FAMILIES`` are left out.
    Raises :class:`ModeloAbsenceStatementNothingOpenError` in the carries' words when no carry is open.
    """
    addresses: list[_StatedAddress] = sorted(
        {
            (binding_id, None)
            for attestation in attestations
            if attestation.family in PRIOR_CARRY_FAMILIES
            for binding_id in attestation.binding_ids
        }
    )
    return _stated_absence(baseline, addresses, family=AbsenceAttestationFamily.RENTA_NEGATIVE_GENERAL_BASES_PENDING)


def _stated_absence(
    baseline: ModeloEditBaselineV1, addresses: list[_StatedAddress], *, family: AbsenceAttestationFamily
) -> ModeloEditSubmissionV1:
    """The edit stating each of ``addresses`` holds nothing, refused in ``family``'s words when there is none."""
    if not addresses:
        raise ModeloAbsenceStatementNothingOpenError(
            modelo=str(baseline.modelo),
            filing_year=baseline.filing_year,
            family=family,
            precondition_verdict=operator_choice_verdict(_nothing_open_verdict(family)),
        )
    return ModeloEditSubmissionV1(
        baseline=baseline,
        mutation_family=ModeloEditMutationFamily.CALCULATE,
        binding_intents=tuple(
            ModeloBindingEditIntentV1(
                address=ModeloEditBindingAddressV1(binding_id=binding_id, row_identity=row_identity),
                kind=ModeloEditBindingIntentKind.ATTEST_NO_AMOUNT,
            )
            for binding_id, row_identity in addresses
        ),
    )


__all__ = [
    "ModeloAbsenceStatementNothingOpenError",
    "absence_statement_submission",
    "prior_carry_absence_submission",
]
