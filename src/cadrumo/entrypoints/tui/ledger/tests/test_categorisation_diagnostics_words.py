"""Classifier diagnostics read as a person's report: grouped counts, a priced cost, percentages, no zero noise."""

from __future__ import annotations

from uuid import UUID

import pytest
from textual.widgets import Input

from .....application.ledger.llm_diagnostics_operation import (
    LedgerLlmDiagnosticsProjection,
    LedgerLlmDiagnosticsReportSnapshot,
    LedgerLlmUsageCostProviderSnapshot,
)
from .....application.operations.public_scalar import PublicDecimal
from .....core.config import override_settings
from .....core.i18n.render import tr
from .....core.operations import OperationEffect
from ...tests.settling import settle
from ..categorisation_diagnostics import LedgerDiagnosticsScreen, read_threshold, totals_text
from .categorisation_memory_doors import MemoryCategorisationProfile, categorisation_controller
from .categorisation_pilot import press, text, type_into
from .workspace_fixtures import WorkspaceHostApp

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PROFILE = UUID("41414141-4141-4141-8141-414141414141")


def _report(*, cost: str | None, tokens: tuple[int, int], unpriced: int) -> LedgerLlmDiagnosticsProjection:
    threshold = PublicDecimal(decimal="0.5")
    usage = (
        LedgerLlmUsageCostProviderSnapshot(
            provider="lector-local",
            calls=1250,
            cache_hits=0,
            input_tokens=tokens[0],
            output_tokens=tokens[1],
            total_tokens=sum(tokens),
            cost_estimate_usd=None if cost is None else PublicDecimal(decimal=cost),
            unpriced_calls=unpriced,
        ),
    )
    return LedgerLlmDiagnosticsProjection(
        profile_id=_PROFILE,
        operation_id="ledger.llm-diagnostics",
        outcome="completed",
        effect=OperationEffect.NONE,
        since=None,
        until=None,
        low_confidence_threshold=threshold,
        report=LedgerLlmDiagnosticsReportSnapshot(
            since=None,
            until=None,
            low_confidence_threshold=threshold,
            usage_providers=usage,
            total_calls=1250,
            total_cache_hits=0,
            total_input_tokens=tokens[0],
            total_output_tokens=tokens[1],
            total_cost_estimate_usd=None if cost is None else PublicDecimal(decimal=cost),
            total_unpriced_calls=unpriced,
            confidence_providers=(),
            total_classified=0,
            total_low_confidence=0,
        ),
    )


def test_a_priced_report_reads_in_spanish_words_without_cache_or_text_piece_lines() -> None:
    with override_settings(cadrumo_output_language="es"):
        lines = totals_text(_report(cost="1234.5", tokens=(0, 0), unpriced=0)).splitlines()

    # Written out by hand: Spanish grouping and decimal comma, a percentage with a hard space before the sign.
    assert lines == [
        "Llamadas: 1.250",
        "Coste estimado: 1.234,50 USD",
        "Clasificaciones sugeridas: 0 · con confianza inferior al 50\u00a0%: 0",
    ]


def test_an_unknown_cost_and_unpriced_calls_are_said_and_counted_text_is_not() -> None:
    with override_settings(cadrumo_output_language="es"):
        lines = totals_text(_report(cost=None, tokens=(12000, 3000), unpriced=7)).splitlines()

    assert "Coste estimado: desconocido" in lines
    assert "Llamadas sin precio: 7" in lines
    assert not any("12.000" in line or "3.000" in line for line in lines)


def test_a_cost_of_zero_is_not_said() -> None:
    with override_settings(cadrumo_output_language="es"):
        lines = totals_text(_report(cost="0", tokens=(0, 0), unpriced=0)).splitlines()
        cost = tr("tui.ledger.categorisation.diagnostics.totals.cost", cost="").removesuffix(" ")

    assert lines[0] == "Llamadas: 1.250"
    assert not any(line.startswith(cost) for line in lines)
    assert not any("USD" in line for line in lines)


@pytest.mark.parametrize(("typed", "fraction"), [("50", "0.5"), ("87,5", "0.875"), ("12.5 %", "0.125"), ("", "0.5")])
def test_a_typed_percentage_is_sent_as_the_fraction_the_operation_takes(typed: str, fraction: str) -> None:
    assert read_threshold(typed).decimal == fraction


@pytest.mark.parametrize("typed", ["101", "-1", "half", "0.5.1"])
def test_a_threshold_that_is_no_percentage_is_refused_in_words(typed: str) -> None:
    with override_settings(cadrumo_output_language="es"), pytest.raises(ValueError, match="porcentaje entre 0 y 100"):
        read_threshold(typed)


@pytest.mark.asyncio
async def test_the_threshold_field_shows_a_percentage_and_sends_its_fraction() -> None:
    profile = MemoryCategorisationProfile()
    door = profile.doors().llm_diagnostics
    screen = LedgerDiagnosticsScreen(categorisation_controller(selected=None), door=door)
    with override_settings(cadrumo_output_language="es"):
        async with WorkspaceHostApp(screen).run_test(size=(120, 60)) as pilot:
            await settle(pilot)
            shown = screen.query_one("#categorisation-diagnostics-threshold", Input).value
            label = text(screen, "#categorisation-diagnostics-threshold-label")
            type_into(screen, "#categorisation-diagnostics-threshold", "75")
            await press(pilot, screen, "categorisation-diagnostics-read")
            sent = door.requests[-1].low_confidence_threshold.decimal
            type_into(screen, "#categorisation-diagnostics-threshold", "0,5 de 1")
            await press(pilot, screen, "categorisation-diagnostics-read")
            refusal = text(screen, "#ledger-refusal")
            reads = len(door.requests)

    assert shown == "50\u00a0%"
    assert label == "Umbral de confianza baja"
    assert sent == "0.75"
    assert "porcentaje" in refusal
    assert reads == 2
