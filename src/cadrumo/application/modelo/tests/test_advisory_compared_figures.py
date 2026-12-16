"""An advisory that compares two figures names the box and both figures.

The Modelo 390 checks its annual result [86] against the results of the year's
settlements ([95] - [97] - [98] - [662]), read at calculation grade in every
supported year, since an edition below filing grade still runs its checks. When they differ, the filer reads the
box and the two figures, not that an integrated check flagged the return.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ....core.casilla_id import validated_casilla_id
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_verification import (
    VerificationFindingKind,
    parse_verification_predicate_expression_memo,
)
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ..finding_message_text import finding_message_text
from ..printed_boxes import revision_box_words
from ..verification_predicates import advisory_predicate_finding, evaluate_advisory_predicate_fires

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_SUPPORT = published_supported_filing_years()
assert _SUPPORT is not None, "the published authority declares no supported filing years"
_YEARS = tuple(_SUPPORT.years)
_RESULT_CHECK = "modelo-390-resultado-liquidacion-equals-resultados-liquidaciones"


@pytest.mark.parametrize("filing_year", _YEARS)
def test_the_annual_result_check_names_the_box_and_both_figures(
    filing_year: int, *, operation: PinnedAuthorityOperation
) -> None:
    revision = operation.reading_snapshot("390", filing_year=filing_year, period="0A").revision
    (predicate,) = (
        item
        for item in revision.verification_predicates or ()
        if item.predicate_id == _RESULT_CHECK and item.finding_kind is VerificationFindingKind.ADVISORY
    )
    result_box, settlements = (
        validated_casilla_id(token, surface="test_advisory_compared_figures")
        for token in parse_verification_predicate_expression_memo(predicate.expression).casilla_ids
    )
    values = {result_box: Decimal("157.50"), settlements: Decimal("197.50")}

    assert evaluate_advisory_predicate_fires(predicate.expression, values, authority=operation)
    finding = advisory_predicate_finding(predicate, values)

    assert finding.message_locale_key == "application.modelo.findings.advisory_boxes_disagree"
    assert finding.casilla_id == result_box
    assert finding.message_facts["casilla_value"] == Decimal("157.50")
    assert finding.message_facts["computed_value"] == Decimal("197.50")
    # The sentence names the box by the number the form prints, as every surface that states a finding does.
    box_words = revision_box_words(operation, "390", revision.id)
    for language in OutputLanguage:
        sentence = finding_message_text(finding, language, box_words=box_words)
        assert "%{" not in sentence and "{" not in sentence, language
        assert "[86]" in sentence, language
    spanish = finding_message_text(finding, OutputLanguage.ES, box_words=box_words)
    assert "157,50" in spanish
    assert "197,50" in spanish


def test_without_the_figures_the_advisory_keeps_its_general_sentence(*, operation: PinnedAuthorityOperation) -> None:
    revision = operation.reading_snapshot("390", filing_year=_YEARS[-1], period="0A").revision
    (predicate,) = (item for item in revision.verification_predicates or () if item.predicate_id == _RESULT_CHECK)

    assert (
        advisory_predicate_finding(predicate).message_locale_key
        == "application.modelo.findings.registry_advisory_predicate_fired"
    )
