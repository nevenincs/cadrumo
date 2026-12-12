"""The published capture scope equals the live derivation over the real registry, for every supported year."""

from __future__ import annotations

import pytest

from ..authority import PinnedAuthorityOperation
from ..authority_store import SQLiteAuthorityReader
from ..capture_scope import (
    borrador_import_year,
    declares_previous_filing_reads,
    derive_capture_scope,
    filed_register_read_modelos,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_the_published_capture_scope_is_the_live_derivation_over_the_supported_envelope(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Every recorded answer is what the derivation says now, and every supported year was swept.

    Compared as recorded, whatever the derivation closure: a recorded answer
    that differs from today's derivation is a stale publication, which the
    currency check reports and publication repairs.
    """
    reader = authority_operation.reader
    assert isinstance(reader, SQLiteAuthorityReader)
    record = reader.capture_scope_record()
    assert record is not None, "the published authority carries no capture scope; republish it"

    derived = derive_capture_scope(authority_operation)

    years = authority_operation.supported_filing_years().years
    assert set(record.scope.filed_register_modelos) == set(years)
    assert record.scope == derived.scope
    assert record.contract == derived.contract


def test_each_recorded_answer_is_the_single_question_the_runtime_would_ask(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The sweep's batched answers match the per-question derivations a runtime miss runs."""
    scope = derive_capture_scope(authority_operation).scope
    years = sorted(authority_operation.supported_filing_years().years)

    for year in years:
        assert (
            frozenset(filed_register_read_modelos(authority_operation, (year,))) == scope.filed_register_modelos[year]
        )
        assert borrador_import_year(authority_operation, year) is (year in scope.borrador_import_years)
    assert scope.filed_register_modelos_for(years, registry_order=authority_operation.modelo_ids()) == (
        filed_register_read_modelos(authority_operation, years)
    )
    declaring = sorted(key for key, declares in scope.previous_filing_reads.items() if declares)
    assert declaring
    for modelo, year, period in declaring[:: max(1, len(declaring) // 25)]:
        assert declares_previous_filing_reads(authority_operation, modelo, year, period)
