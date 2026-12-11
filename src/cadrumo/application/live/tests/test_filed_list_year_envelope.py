"""A register listing reaching a year the support envelope refuses is refused before any session opens.

Each year of a listing is one authenticated walk of the AEAT register, so the
range is checked against the registry's declared filing years first. The port
here stands in for the remote register only and counts the sessions opened.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import override

import pytest

from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..errors import LiveApplicationInputError
from ..filed_capture_queries import list_filed_data, list_filed_data_bulk
from ..filed_data_ports import (
    DeferredFiledObservation,
    FiledArtefactSink,
    FiledDataRegisterPort,
    FiledRegisterDeclarationProtocol,
)
from ..filed_observation_ports import FiledObservationProtocol
from .filed_observation_test_support import UnavailableFiledDataCapturePort

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


class _EmptyRegister:
    """A register session whose every walk finds no declaration."""

    @property
    def walk_timeout_ms(self) -> int:
        return 1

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


def _refusal_of_single(port: _CountingRegisterPort, *, year_from: int, year_to: int) -> LiveApplicationInputError:
    with bundled_indexed_authority().operation() as operation, pytest.raises(LiveApplicationInputError) as refused:
        asyncio.run(
            list_filed_data(
                filed_data_port=port,
                modelo="303",
                year_from=year_from,
                year_to=year_to,
                authority_operation=operation,
            )
        )
    return refused.value


def test_a_range_reaching_below_the_floor_is_refused_before_any_register_session() -> None:
    envelope = filing_year_envelope()
    single_port = _CountingRegisterPort()
    bulk_port = _CountingRegisterPort()

    single = _refusal_of_single(single_port, year_from=envelope.floor - 1, year_to=envelope.horizon)
    with bundled_indexed_authority().operation() as operation, pytest.raises(LiveApplicationInputError) as bulk:
        asyncio.run(
            list_filed_data_bulk(
                filed_data_port=bulk_port,
                year_from=envelope.floor - 1,
                year_to=envelope.floor,
                operation=operation,
            )
        )

    assert (single_port.opened, bulk_port.opened) == (0, 0)
    for refusal in (single, bulk.value):
        assert refusal.translated_message == "live.errors.year_range_outside_support_envelope"
        assert refusal.context is not None
        assert refusal.context["floor"] == envelope.floor
        assert refusal.context["year_from"] == envelope.floor - 1


def test_a_range_inside_the_envelope_opens_its_register_session() -> None:
    envelope = filing_year_envelope()
    port = _CountingRegisterPort()

    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            list_filed_data(
                filed_data_port=port,
                modelo="303",
                year_from=envelope.horizon,
                year_to=envelope.horizon,
                authority_operation=operation,
            )
        )

    assert port.opened == 1
    assert report.year_from == report.year_to == envelope.horizon
