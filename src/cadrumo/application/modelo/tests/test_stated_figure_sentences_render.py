"""Every sentence about a figure the filer states reads in words, in every language, with no placeholder left.

Two families say that the filer stated a figure: a carry stated for an earlier
return the product does not hold, or that now disagrees with one, and a box the
calculation leaves open for the filer to state. Each is rendered here from the
facts its producer stores, through the words the export and the form serve,
naming boxes by the number the form prints. A verification report keeps the
facts of the run that made it, so the facts a stated carry stored before its
sentence named the box are rendered too.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final

import pytest

from ....core.aggregation import BindingSourceKind
from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.binding_value_contract import BindingDataType, BindingValueChannel
from ....domain.calculations.registry.formula_runtime import RegistryCalculationUnresolvedOutcome
from ....domain.calculations.registry.formula_runtime_ops import (
    OPERATOR_BOX_CONTEXT_KEY,
    RegistryUnresolvedOutcomeReason,
)
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
)
from ....domain.modelos.work_unit import derive_work_unit_id
from ..finding_message_text import finding_message_text
from ..preconditions import ModeloPreconditionFailure
from ..printed_boxes import box_words_by_casilla_and_binding
from ..value_presentation import money_words
from ..verification_operator_stated_outcomes import append_operator_stated_outcome_findings

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_LANGUAGES: Final = tuple(OutputLanguage)
_YEAR: Final = filing_year_envelope().horizon
_MODELO: Final = "303"
#: The carry of the compensation pending from earlier periods, which a 303 takes from the previous quarter.
_CARRY: Final = "modelo-303-compensacion-pendiente-anteriores"
_STATED_KEYS: Final = (
    "application.modelo.findings.cross_period_dependency_operator_attested",
    "application.modelo.findings.cross_period_dependency_attestation_conflict",
    "application.modelo.findings.cross_period_dependency_operator_attested_set_aside",
)


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as leased:
        yield leased


def _box_words(operation: PinnedAuthorityOperation) -> dict[str, str]:
    snapshot = operation.snapshot(_MODELO, filing_year=_YEAR, period="2T")
    revision_id = snapshot.revision.id
    return box_words_by_casilla_and_binding(
        operation.revision(_MODELO, revision_id), operation.form_layout(_MODELO, revision_id)
    )


def _stated_carry(key: str, facts: Mapping[str, str | int]) -> ModeloVerificationFinding:
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.ADVISORY,
        severity=ModeloVerificationFindingSeverity.WARNING,
        message_locale_key=key,
        message_facts=dict(facts),
        legal_refs=("ley-37-1992:art-99",),
    )


_STATED_AMOUNT: Final = "1250.5"


def _earlier_return_facts(binding: str) -> dict[str, str | int]:
    return {
        "source_modelo": _MODELO,
        "source_filing_year": _YEAR,
        "source_period": "1T",
        "binding_id": binding,
        "value": _STATED_AMOUNT,
        "target_modelo": _MODELO,
        "target_filing_year": _YEAR,
        "target_period": "2T",
    }


def _assert_said_in_words(words: str) -> None:
    assert words.strip()
    assert "%{" not in words, words
    assert "[%" not in words, words
    assert _CARRY not in words, words


@pytest.mark.parametrize("key", _STATED_KEYS)
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_stated_carry_names_the_printed_box_it_fills(
    key: str, language: OutputLanguage, operation: PinnedAuthorityOperation
) -> None:
    box_words = _box_words(operation)
    box = box_words[_CARRY]
    assert box.isdigit()

    words = finding_message_text(
        _stated_carry(key, {**_earlier_return_facts(_CARRY), "stated_binding": _CARRY}),
        language,
        box_words=box_words,
    )

    _assert_said_in_words(words)
    assert f"[{box}]" in words
    # The stated amount is money: the language's marks, two places and the euro sign, never its stored spelling.
    assert money_words(Decimal(_STATED_AMOUNT), language) in words
    assert "€" in words
    assert _STATED_AMOUNT not in words


@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_stated_carry_without_a_source_says_no_calculated_declaration_is_held(language: OutputLanguage) -> None:
    """The figure is stated because nothing calculated, filed or captured is held, which may still be listed as due."""
    words = finding_message_text(
        _stated_carry(_STATED_KEYS[0], {**_earlier_return_facts(_CARRY), "stated_binding": _CARRY}), language
    )
    calculated = {
        OutputLanguage.ES: "declaración calculada",
        OutputLanguage.EN: "calculated declaration",
        OutputLanguage.CA: "declaració calculada",
        OutputLanguage.HU: "kiszámított bevallást",
    }

    assert calculated[language] in words


def test_every_carry_a_filer_can_state_is_money(operation: PinnedAuthorityOperation) -> None:
    """The stated figure is written as euros, so no earlier-return carry the filer may state can be another quantity."""
    stateable = {
        (modelo, binding.id): binding.value.data_type
        for modelo, revision_id in operation.revision_ids()
        for binding in operation.revision(modelo, revision_id).bindings
        if binding.source in {BindingSourceKind.PREVIOUS_FILING, BindingSourceKind.RELATION_PREFILL}
        and binding.value.channel is not BindingValueChannel.ROW_SET
    }

    assert stateable
    assert {key: kind for key, kind in stateable.items() if kind is not BindingDataType.MONEY} == {}


@pytest.mark.parametrize("key", _STATED_KEYS)
@pytest.mark.parametrize("language", _LANGUAGES)
def test_a_stated_carry_stored_before_its_sentence_named_the_box_still_names_it(
    key: str, language: OutputLanguage, operation: PinnedAuthorityOperation
) -> None:
    box_words = _box_words(operation)

    words = finding_message_text(_stated_carry(key, _earlier_return_facts(_CARRY)), language, box_words=box_words)

    _assert_said_in_words(words)
    assert f"[{box_words[_CARRY]}]" in words


@pytest.mark.parametrize("language", _LANGUAGES)
def test_several_carries_stored_in_one_earlier_finding_are_each_named(
    language: OutputLanguage, operation: PinnedAuthorityOperation
) -> None:
    box_words = _box_words(operation)
    other = next(
        binding for binding, box in box_words.items() if box != box_words[_CARRY] and binding.startswith("modelo-303-")
    )
    facts = {**_earlier_return_facts(f"{_CARRY}|{other}"), "value": "0"}

    words = finding_message_text(_stated_carry(_STATED_KEYS[1], facts), language, box_words=box_words)

    _assert_said_in_words(words)
    assert other not in words
    assert box_words[_CARRY] in words
    assert box_words[other] in words


def _open_revision(outcomes: tuple[RegistryCalculationUnresolvedOutcome, ...]) -> CalculationRevision:
    period = Period.from_year_and_code(_YEAR, "2T")
    work_unit_id = derive_work_unit_id(
        bucket_id="13713713-1371-4371-8371-371371371371",
        modelo=ModeloCode(_MODELO),
        filing_year=_YEAR,
        period=period,
        revision_id="stated",
    )
    created_at = datetime(_YEAR, 7, 1, tzinfo=UTC)
    return CalculationRevision(
        calculation_revision_id=derive_calculation_revision_id(
            work_unit_id=work_unit_id,
            input_values_by_casilla_id={},
            binding_overrides={},
            casilla_values={},
            filing_instance_evidence=None,
            source_provenance=(),
        ),
        work_unit_id=work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=_MODELO, revision_id="stated", modelo_year=_YEAR, period=period.registry_token
        ),
        state=CalculationRevisionState.BORRADOR,
        input_values_by_casilla_id={},
        casilla_values={},
        unresolved_outcomes=outcomes,
        created_at=created_at,
        updated_at=created_at,
        filing_instance_evidence=None,
        source_provenance=(),
    )


_OPEN_BOX: Final[CasillaId] = validated_casilla_id("02")
_STATED_BOX: Final[CasillaId] = validated_casilla_id("iva.tipo-02.operador")
_STATED_BOX_WORDS: Final = "02"


@pytest.mark.parametrize("reason", tuple(RegistryUnresolvedOutcomeReason))
@pytest.mark.parametrize("language", _LANGUAGES)
def test_every_box_left_for_the_filer_to_state_reads_in_words(
    reason: RegistryUnresolvedOutcomeReason, language: OutputLanguage
) -> None:
    outcome = RegistryCalculationUnresolvedOutcome(
        casilla_id=_OPEN_BOX,
        reason=reason,
        formula_id="modelo-303-dr303-02-rate",
        op="unresolved_outcome",
        operand_values=(Decimal("50"),),
        legal_refs=("ley-37-1992:art-91",),
        source_refs=("aeat-dr-303-2022",),
        context={OPERATOR_BOX_CONTEXT_KEY: _STATED_BOX},
    )
    findings: list[ModeloVerificationFinding] = []
    failures: dict[int, ModeloPreconditionFailure] = {}
    append_operator_stated_outcome_findings(
        target=_open_revision((outcome,)), findings=findings, failures_by_finding_id=failures
    )

    (finding,) = findings
    words = finding_message_text(finding, language, box_words={_OPEN_BOX: "02", _STATED_BOX: _STATED_BOX_WORDS})

    _assert_said_in_words(words)
    assert reason.value not in words
    assert str(_STATED_BOX) not in words
