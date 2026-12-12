"""A negative figure on purchase evidence is sent to the rectifying-invoice record.

Evidence holds non-negative magnitudes, because its renta deduction reads them.
A purchase document with a negative base is a factura rectificativa (RD
1619/2012 art. 15), which the invoice catalogue records with its direction and
the invoice it rectifies, so both the command line and the operation request
refuse the minus sign by naming that record.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import typer
from pydantic import ValidationError
from typer.core import TyperCommand

from cadrumo.application.ledger.evidence_add_operation import LedgerEvidenceAddRequest
from cadrumo.application.ledger.evidence_mutation_operation import LedgerEvidenceUpdatePatch
from cadrumo.tests.english_locale_fixture import english_locale_fixture

from ..ledger_evidence_commands import evidence_add, evidence_update

__all__ = ["english_locale_fixture"]

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _context() -> typer.Context:
    return typer.Context(TyperCommand("evidence"))


@pytest.mark.parametrize(("flag", "field"), [("taxable-base", "taxable_base"), ("iva-amount", "iva_amount")])
def test_evidence_add_sends_a_negative_amount_to_the_rectificativa_record(
    tmp_path: Path, flag: str, field: str
) -> None:
    document = tmp_path / "abono.pdf"
    document.write_bytes(b"%PDF-1.7\n")

    with pytest.raises(typer.BadParameter) as refused:
        evidence_add(_context(), str(document), **{field: "-32.76"})

    message = refused.value.message
    assert flag in message
    assert "-32.76" in message
    assert "factura rectificativa" in message
    # Commands are named by the graph-owned help, so the notice names the record, not a command line.
    assert "--invoice-class" not in message


def test_evidence_update_sends_a_negative_base_to_the_rectificativa_record() -> None:
    with pytest.raises(typer.BadParameter) as refused:
        evidence_update(_context(), "e1", taxable_base="-32.76")

    assert "factura rectificativa" in refused.value.message


def test_a_positive_amount_is_still_admitted_by_the_requests() -> None:
    assert LedgerEvidenceUpdatePatch(taxable_base="32.76").taxable_base == "32.76"


@pytest.mark.parametrize("field", ["taxable_base", "iva_amount"])
def test_the_operation_requests_name_the_rectificativa_record_for_a_negative_amount(field: str) -> None:
    with pytest.raises(ValidationError) as add_refused:
        LedgerEvidenceAddRequest.model_validate(
            {
                "profile_id": "00000000-0000-4000-8000-000000000001",
                "source_path": "abono.pdf",
                "source_directory": ".",
                field: "-32.76",
            }
        )
    with pytest.raises(ValidationError) as update_refused:
        LedgerEvidenceUpdatePatch.model_validate({field: "-32.76"})

    for refused in (add_refused, update_refused):
        assert f"{field} is negative" in str(refused.value)
        assert "RECTIFICATIVA" in str(refused.value)
