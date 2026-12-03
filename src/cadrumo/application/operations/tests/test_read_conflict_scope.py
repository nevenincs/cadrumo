"""Which shipped operations exclude one another on their subject.

A read leaves no effect, so two reads of one profile run together; an
operation that may change records keeps excluding its definition's other
invocations on the same subject.
"""

from __future__ import annotations

import pytest

from ....core.operations import OperationEffect
from ..capabilities import OperationConflictScope
from ..contract_manifest import load_operation_contract_manifest
from ..registry import OperationPublicDefinitionContractV1

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_READ_EFFECTS = frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN})


def _contract(definition_id: str) -> OperationPublicDefinitionContractV1:
    return load_operation_contract_manifest().entries[definition_id].contract


@pytest.mark.parametrize("definition_id", ["ledger.status", "ledger.preflight", "ledger.list", "ledger.check"])
def test_the_ledger_reads_a_page_asks_together_exclude_no_other_read(definition_id: str) -> None:
    contract = _contract(definition_id)
    assert contract.permitted_effects <= _READ_EFFECTS
    assert contract.conflict_scope is OperationConflictScope.NONE


@pytest.mark.parametrize("definition_id", ["ledger.link", "ledger.unlink", "ledger.update"])
def test_a_ledger_write_still_excludes_its_other_invocations_on_the_subject(definition_id: str) -> None:
    assert _contract(definition_id).conflict_scope is OperationConflictScope.DEFINITION_SUBJECT


def test_no_shipped_operation_that_may_change_records_excludes_nothing() -> None:
    unguarded = sorted(
        definition_id
        for definition_id, entry in load_operation_contract_manifest().entries.items()
        if entry.contract.conflict_scope is OperationConflictScope.NONE
        and not entry.contract.permitted_effects <= _READ_EFFECTS
    )
    assert unguarded == []
