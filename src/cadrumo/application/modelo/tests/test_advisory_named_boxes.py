"""An advisory check names the boxes it read and what it found, never only that a check flagged the return.

The Modelo 100 checks that a general base liquidable [0505] holding an amount
leaves a cuota resultante [0595] determined. When the cuota stays at zero, the
filer reads both boxes, by the numbers the form prints, in every language.
Every other advisory check of every modelo, read at calculation grade in every
supported year, is worded with its own boxes too.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.errors import RegistrySnapshotError, RegistryValidationError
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
_GENERAL_KEY = "application.modelo.findings.registry_advisory_predicate_fired"


def _ids(expression: str) -> tuple[CasillaId, ...]:
    return tuple(
        validated_casilla_id(token, surface="test_advisory_named_boxes")
        for token in parse_verification_predicate_expression_memo(expression).casilla_ids
    )


def test_a_zero_cuota_beside_a_positive_base_names_both_boxes(*, operation: PinnedAuthorityOperation) -> None:
    named = 0
    for filing_year in _YEARS:
        revision = operation.reading_snapshot("100", filing_year=filing_year, period="0A").revision
        for predicate in revision.verification_predicates or ():
            if predicate.finding_kind is not VerificationFindingKind.ADVISORY:
                continue
            if predicate.expression != 'implies_nonzero(["0505", "0595"])':
                continue
            base, cuota = _ids(predicate.expression)
            values = {base: Decimal("21000.00"), cuota: Decimal(0)}

            assert evaluate_advisory_predicate_fires(predicate.expression, values, authority=operation)
            finding = advisory_predicate_finding(predicate, values)

            assert finding.message_locale_key == "application.modelo.findings.advisory_box_zero_while_source_positive"
            assert finding.casilla_id == cuota
            box_words = revision_box_words(operation, "100", revision.id)
            for language in OutputLanguage:
                sentence = finding_message_text(finding, language, box_words=box_words)
                assert "%{" not in sentence and "{" not in sentence, language
                assert "[0595]" in sentence and "[0505]" in sentence, (language, sentence)
            named += 1
    assert named, "no supported year's 100 checks the cuota against the base"


@pytest.mark.parametrize("filing_year", _YEARS)
def test_every_advisory_check_with_boxes_names_them(filing_year: int, *, operation: PinnedAuthorityOperation) -> None:
    general: list[tuple[str, str]] = []
    checked = 0
    for modelo_id in operation.modelo_ids():
        revisions = operation.modelo_directory(modelo_id).revisions
        periods = dict.fromkeys(p for meta in revisions for p in meta.period_selector.periods_for_year(filing_year))
        for period in periods:
            try:
                revision = operation.reading_snapshot(modelo_id, filing_year=filing_year, period=period).revision
            except (RegistrySnapshotError, RegistryValidationError, ValueError):
                continue
            box_words = revision_box_words(operation, modelo_id, revision.id)
            for predicate in revision.verification_predicates or ():
                if predicate.finding_kind is not VerificationFindingKind.ADVISORY or not _ids(predicate.expression):
                    continue
                finding = advisory_predicate_finding(predicate, dict.fromkeys(_ids(predicate.expression), Decimal(1)))
                checked += 1
                if finding.message_locale_key == _GENERAL_KEY:
                    general.append((modelo_id, predicate.predicate_id))
                for language in OutputLanguage:
                    sentence = finding_message_text(finding, language, box_words=box_words)
                    assert "%{" not in sentence and "{" not in sentence, (modelo_id, predicate.predicate_id, language)
            break
    assert checked
    assert not general, general
