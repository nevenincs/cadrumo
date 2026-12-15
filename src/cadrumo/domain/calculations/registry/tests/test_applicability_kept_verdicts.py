"""A taxpayer's kept verdicts equal the ones derived afresh, for every modelo and period date.

A verdict reads its reference date only through the impatriado window, part of
its key, and the IS instalment, never kept, so a modelo's other periods reuse it.
"""

from __future__ import annotations

from datetime import date

import pytest

from cadrumo.domain.contribuyente.entity_type import EntityType
from cadrumo.domain.deadlines.models import IrpfSpecialRegime, IVARegime, TaxpayerProfile

from ..applicability import derive_modelo_applicability
from ..applicability_models import ModeloApplicability
from ..authority import PinnedAuthorityOperation
from ..form_codes import form_for_role
from ..irpf_regimes import irpf_special_regime_impatriado_window_years
from .authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def _taxpayers(start_year: int) -> tuple[TaxpayerProfile, ...]:
    return (
        TaxpayerProfile(
            tax_id="X0001500M",
            entity_type=EntityType.from_registry("natural_person"),
            iva_regime=IVARegime("GENERAL"),
            irpf_special_regime=IrpfSpecialRegime.from_registry("impatriado"),
            special_regime_start_date=date(start_year, 1, 15),
        ),
        TaxpayerProfile(
            tax_id="B00015016",
            entity_type=EntityType.from_registry("legal_entity"),
            iva_regime=IVARegime("GENERAL"),
        ),
    )


def _reference_dates(start_year: int, operation: PinnedAuthorityOperation) -> tuple[date, ...]:
    last_year = start_year + irpf_special_regime_impatriado_window_years(authority=operation)
    return tuple(
        date(year, month, day)
        for year in range(start_year, last_year + 1)
        for month, day in ((3, 31), (6, 30), (12, 31))
    )


def test_kept_verdicts_equal_fresh_ones_across_the_window_and_the_instalment(
    operation: PinnedAuthorityOperation,
) -> None:
    start_year = filing_year_envelope().floor
    calls = 0
    for taxpayer in _taxpayers(start_year):
        kept: dict[tuple[str, bool], ModeloApplicability] = {}
        for reference_date in _reference_dates(start_year, operation):
            for modelo in operation.modelo_ids():
                calls += 1
                shared = derive_modelo_applicability(
                    taxpayer, modelo, reference_date=reference_date, operation=operation, verdicts=kept
                )
                fresh = derive_modelo_applicability(
                    taxpayer, modelo, reference_date=reference_date, operation=operation
                )
                assert shared.model_dump() == fresh.model_dump(), (taxpayer.tax_id, modelo, reference_date)
        assert len(kept) < calls
        # The instalment reads its INCN threshold as of each period, so its verdict is derived for each.
        assert not {modelo for modelo, _ in kept} & {form_for_role("sociedades.instalment", authority=operation)}
