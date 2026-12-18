"""A modelo the aggregate does not add up is refused with the operation that works out its figures."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from pydantic import ValidationError

from cadrumo.core.external_constants import SUPPORTED_OUTPUT_LANGUAGES
from cadrumo.core.i18n.render import lookup_translation
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from ...aggregation.service import PerModeloAggregationCommand
from ...operations.public_period import PublicPeriod
from ..aggregate_contracts import UNSUPPORTED_MODELO_REFUSAL_REASON
from ..aggregate_projection import ModeloAggregateProjection, project_refused_aggregate
from ..aggregate_public import PublicModeloAggregateCommand
from ..operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("6cc00000-0000-4000-8000-000000000004")


_PERIOD = Period.from_year_and_code(filing_year_envelope().horizon, "1T")


@pytest.fixture(scope="module")
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


def _refused(
    operation: PinnedAuthorityOperation, modelo: str, *, reason: str = UNSUPPORTED_MODELO_REFUSAL_REASON
) -> ModeloAggregateProjection:
    command = PublicModeloAggregateCommand.from_domain(PerModeloAggregationCommand(modelo=modelo, period=_PERIOD))
    return project_refused_aggregate(profile_id=_PROFILE, command=command, reason=reason, authority=operation)


@pytest.mark.parametrize(
    ("modelo", "answered_by"),
    [
        pytest.param("303", MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID, id="iva-is-calculated"),
        pytest.param("763", None, id="an-edition-that-computes-nothing"),
        pytest.param("998", None, id="no-such-modelo"),
    ],
)
def test_the_refusal_names_the_calculation_only_where_the_registry_computes_the_modelo(
    operation: PinnedAuthorityOperation, modelo: str, answered_by: str | None
) -> None:
    refused = _refused(operation, modelo)

    assert refused.outcome == "refused"
    assert refused.answered_by_operation == answered_by
    assert refused.period == PublicPeriod.from_period(_PERIOD)


def test_another_refusal_of_a_modelo_the_aggregate_serves_names_no_other_operation(
    operation: PinnedAuthorityOperation,
) -> None:
    refused = _refused(operation, "111", reason="withholding_cadence")

    assert refused.answered_by_operation is None
    with pytest.raises(ValidationError, match="only a refused modelo"):
        ModeloAggregateProjection.model_validate(
            {**refused.model_dump(), "answered_by_operation": MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID}
        )


def test_the_refusal_sentence_is_written_in_every_language() -> None:
    key = "errors.refused.refused_financial_aggregation_unsupported_modelo"
    sentences = {lookup_translation(key, locale=language) for language in SUPPORTED_OUTPUT_LANGUAGES}

    assert len(sentences) == len(SUPPORTED_OUTPUT_LANGUAGES)
    assert key not in sentences
