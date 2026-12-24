"""A register walk reaching a year below the support floor walks that year like any other.

Each year of a listing is one authenticated walk of the AEAT register. The port
here stands in for the remote register only and counts the sessions opened.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import override

import pytest

from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..filed_capture_queries import list_filed_data, list_filed_data_bulk
from ..filed_data_capture import capture_filed_data_bulk
from ..filed_data_ports import (
    DeferredFiledObservation,
    FiledArtefactSink,
    FiledDataRegisterPort,
    FiledRegisterDeclarationProtocol,
)
from ..filed_observation_ports import FiledObservationProtocol
from .filed_observation_test_support import (
    UnavailableFiledDataCapturePort,
    in_memory_filed_observation_test_bundle,
    nothing_held,
    nothing_stored,
)
from .walked_register_questions import TEST_SIGN_IN_METHOD, WalkedRegisterQuestions, walked_question_forms

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


class _EmptyRegister:
    """A register session whose every walk finds no declaration."""

    @property
    def walk_timeout_ms(self) -> int:
        return 1

    sign_in_method = TEST_SIGN_IN_METHOD

    @property
    def question_forms(self) -> tuple[WalkedRegisterQuestions]:
        return walked_question_forms(self)

    async def walk(self, *, modelo: str, ejercicio: int) -> tuple[FiledRegisterDeclarationProtocol, ...]:
        del modelo, ejercicio
        return ()

    async def capture_observation(
        self, declaration: FiledRegisterDeclarationProtocol, *, artefact_sink: FiledArtefactSink | None = None
    ) -> FiledObservationProtocol:
        raise AssertionError("a listing captures no observation")

    async def capture_observation_deferred(
        self, declaration: FiledRegisterDeclarationProtocol
    ) -> DeferredFiledObservation:
        raise AssertionError("a listing captures no observation")


class _CountingRegisterPort(UnavailableFiledDataCapturePort):
    """Remote register stand-in that counts the sessions it opens."""

    def __init__(self) -> None:
        self.opened = 0

    @override
    @asynccontextmanager
    async def open_register(self, *, operation: str, **_kwargs: object) -> AsyncGenerator[FiledDataRegisterPort]:
        del operation
        self.opened += 1
        yield _EmptyRegister()


def test_a_range_reaching_below_the_floor_walks_the_register() -> None:
    envelope = filing_year_envelope()
    single_port = _CountingRegisterPort()
    bulk_port = _CountingRegisterPort()

    with bundled_indexed_authority().operation() as operation:
        single = asyncio.run(
            list_filed_data(
                held_observation=nothing_held,
                stored_figures=nothing_stored,
                filed_data_port=single_port,
                modelo="303",
                year_from=envelope.floor - 1,
                year_to=envelope.floor,
                authority_operation=operation,
            )
        )
        asyncio.run(
            list_filed_data_bulk(
                held_observation=nothing_held,
                stored_figures=nothing_stored,
                filed_data_port=bulk_port,
                year_from=envelope.floor - 1,
                year_to=envelope.floor,
                operation=operation,
            )
        )

    assert single_port.opened > 0
    assert bulk_port.opened > 0
    assert (single.year_from, single.year_to) == (envelope.floor - 1, envelope.floor)


def test_a_range_inside_the_envelope_opens_its_register_session() -> None:
    envelope = filing_year_envelope()
    port = _CountingRegisterPort()

    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            list_filed_data(
                held_observation=nothing_held,
                stored_figures=nothing_stored,
                filed_data_port=port,
                modelo="303",
                year_from=envelope.horizon,
                year_to=envelope.horizon,
                authority_operation=operation,
            )
        )

    assert port.opened == 1
    assert report.year_from == report.year_to == envelope.horizon


def test_a_discovered_pair_below_the_floor_is_walked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    envelope = filing_year_envelope()
    port = _CountingRegisterPort()

    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=port,
                output_root=tmp_path,
                ports=in_memory_filed_observation_test_bundle().ports,
                pairs=(("303", envelope.horizon), ("303", envelope.floor - 1)),
                dry_run=True,
                operation=operation,
            )
        )

    assert report.failures == ()
    walked = {(outcome.modelo, outcome.year) for outcome in report.pair_outcomes if outcome.walk_attempted}
    assert walked == {("303", envelope.horizon), ("303", envelope.floor - 1)}
