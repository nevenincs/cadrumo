"""A Modelo 130 quarter whose sale was collected above its invoice waits on that movement, not on the criterion.

The records are those of the quarter without an imputation criterion: a sale of base
2.000,00 + 21 % IVA, so 2.420,00 to collect, and a purchase of base 100,00. The sale and
its receipt both fall inside the quarter's window, and the movement states no base.

Collected at 2.420,00, the invoice supplies the base and box 01 is 2.000,00. Collected at
2.437,60, nothing recorded says what the other 17,60 are, under either criterion of RIRPF
art. 7. Box 01 and the retenciones of box 06 stay unresolved, and the words on them count
the movement to open instead of asking for the criterion, which would settle nothing.
The expenses do not depend on that receipt and are still worked out.

Synthetic records only; the real source mesh, encrypted store and published authority.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.modelo.calculation_notes import fact_locale_key
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.modelos.calculation_revision_sources import CalculationNoteSentence
from cadrumo.domain.user_profile.values import UserProfileFact

from .test_m130_quarter_without_imputation_criterion import (
    _CRITERION,
    _INCOME,
    _WITHHOLDING,
    _calculate,
    _year,
    secure_objects,
)

__all__ = ["secure_objects"]

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _declared(criterion: str) -> tuple[UserProfileFact, ...]:
    year = _year()
    return (
        UserProfileFact.model_validate(
            {"path": _CRITERION, "value": criterion, "valid_from": date(year, 1, 1), "valid_to": date(year, 12, 31)}
        ),
    )


@pytest.mark.parametrize("facts", [(), _declared("devengo")], ids=["undeclared", "devengo"])
def test_a_sale_collected_above_its_invoice_names_the_movement_on_its_boxes(
    secure_objects: SecureObjectRepository, facts: tuple[UserProfileFact, ...], *, operation: PinnedAuthorityOperation
) -> None:
    year = _year()
    quarter = _calculate(
        secure_objects,
        operation,
        sale_paid=date(year, 9, 18),
        purchase_paid=date(year, 9, 20),
        sale_cash=Decimal("2437.60"),
        facts=facts,
    )

    assert quarter.flagged == {_INCOME: "01", _WITHHOLDING: "06"}
    assert quarter.box("01") is None
    assert quarter.box("gastos-deducibles-previos") == Decimal("100.00")
    words = tr(fact_locale_key(CalculationNoteSentence.LEDGER_ROWS_UNPLACED), locale=OutputLanguage.ES.value, count="1")
    assert quarter.line("01").message == words
    assert quarter.line("06").message == words
