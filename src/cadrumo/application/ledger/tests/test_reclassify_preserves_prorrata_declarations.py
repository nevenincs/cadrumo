"""Reclassifying a row must not erase its prorrata declarations.

``command_from_patch`` rebuilds a full command from the stored row plus a
patch, and it carried twenty-odd fields across while omitting three:
``art_104_tres_exclusion`` (LIVA art. 104.Tres), ``input_classification``
(art. 106 prorrata especial) and ``prorrata_sector_id`` (arts. 9.1.c / 101
differentiated sectors). The rebuilt command therefore carried ``None`` for all
three and the write erased them — an operator correcting a category or a note
lost three legal declarations and was told the write succeeded.

The no-op guard could not stop it either: ``mutation_signature`` compares these
fields, so set-to-``None`` read as a genuine change and was let through.

``ManualLedgerTransactionPatch`` does not declare them (they are declared at add
time), so carrying the stored value is the only answer available — which is
precisely why the omission was invisible.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ....core.prorrata_exclusions import Art104TresExclusion
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.iva.prorrata import InputClassification
from ....domain.transactions.enums import BusinessClassification
from ....domain.transactions.models import Transaction
from ..manual_update import command_from_patch
from ..models import ManualLedgerTransactionPatch
from .transaction_row_support import outgoing_manual_row

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET = "b" * 36
_SECTOR = "sector-a"


def _declared_row() -> Transaction:
    transaction = outgoing_manual_row(
        "p",
        amount=Decimal("100.00"),
        currency="EUR",
        counterparty="Proveedor SL",
        description="compra",
        classification=BusinessClassification.BUSINESS,
    )
    return transaction.model_copy(
        update={
            "art_104_tres_exclusion": Art104TresExclusion("direct_iva_cuotas"),
            "input_classification": InputClassification.from_registry("common"),
            "prorrata_sector_id": _SECTOR,
        },
    )


def _rebuild(patch: ManualLedgerTransactionPatch, operation: PinnedAuthorityOperation):
    return command_from_patch(
        bucket_id=_BUCKET,
        current=_declared_row(),
        patch=patch,
        actor="operator",
        source_command="aeat app ledger classify",
        operation=operation,
    )


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("art_104_tres_exclusion", Art104TresExclusion("direct_iva_cuotas")),
        ("input_classification", InputClassification.from_registry("common")),
        ("prorrata_sector_id", _SECTOR),
    ],
)
def test_an_unrelated_edit_keeps_each_prorrata_declaration(
    field: str, expected: object, operation: PinnedAuthorityOperation
) -> None:
    """Each of the three is checked separately.

    One case would pass while the other two were still being erased, which is
    how three fields went missing together in the first place.
    """
    assert getattr(_rebuild(ManualLedgerTransactionPatch(notes="corrected note"), operation), field) == expected


def test_a_reclassification_keeps_them_too(operation: PinnedAuthorityOperation) -> None:
    """The reclassify path is the one an operator actually runs."""
    rebuilt = _rebuild(ManualLedgerTransactionPatch(category_id="office-supplies"), operation)

    assert rebuilt.art_104_tres_exclusion == Art104TresExclusion("direct_iva_cuotas")
    assert rebuilt.input_classification == InputClassification.from_registry("common")
    assert rebuilt.prorrata_sector_id == _SECTOR


def test_a_row_that_declared_none_gains_none(operation: PinnedAuthorityOperation) -> None:
    """Carrying forward must not invent a declaration the row never made."""
    plain = _declared_row().model_copy(
        update={"art_104_tres_exclusion": None, "input_classification": None, "prorrata_sector_id": None},
    )

    rebuilt = command_from_patch(
        bucket_id=_BUCKET,
        current=plain,
        patch=ManualLedgerTransactionPatch(notes="n"),
        actor="operator",
        source_command="aeat app ledger classify",
        operation=operation,
    )

    assert rebuilt.art_104_tres_exclusion is None
    assert rebuilt.input_classification is None
    assert rebuilt.prorrata_sector_id is None


def test_a_carried_declaration_the_registry_does_not_declare_is_refused_when_the_command_is_built(
    operation: PinnedAuthorityOperation,
) -> None:
    """The rebuilt command is validated against the pinned authority, carried fields included."""
    undeclared = _declared_row().model_copy(
        update={"art_104_tres_exclusion": Art104TresExclusion("not_a_declared_exclusion")},
    )

    with pytest.raises(RegistryValidationError, match="not_a_declared_exclusion"):
        command_from_patch(
            bucket_id=_BUCKET,
            current=undeclared,
            patch=ManualLedgerTransactionPatch(notes="n"),
            actor="operator",
            source_command="aeat app ledger classify",
            operation=operation,
        )
