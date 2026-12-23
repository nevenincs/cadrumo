"""A submitted file that cannot be fetched is noted on its return; an ended session is not.

The note marks a return whose file AEAT did not give. A session AEAT ended says
nothing about the file, so it travels on and stops the capture, and the return
is asked for again on the next one.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import cast

import pytest

from ......application.live.expedientes_ports import ExpedientesDeclaration
from ......core.period import Period
from ......domain.calculations.registry.authority import PinnedAuthorityOperation
from ......domain.calculations.registry.schema import RegistrySnapshot
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...playwright import BrowserContext, Locator, Page
from .. import declarations_capture as module
from ..declarations_fetch import READ_GUARD_POLICY
from ..errors import JustificanteFetchError, SedeError, SedeFailureMode, SedeNavigationError

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

_YEAR = filing_year_envelope().horizon
_PERIOD = Period.from_year_and_code(_YEAR, "1T")
_EXPEDIENTE = f"{_YEAR}30300000001A"


def _noted(monkeypatch: pytest.MonkeyPatch, failure: SedeError) -> dict[str, str]:
    """Capture a row's submitted file whose fetch fails with ``failure``; return what is noted on the return."""

    async def fails(**_asked: object) -> tuple[object, bytes]:
        raise failure

    monkeypatch.setattr(module, "capture_submitted_file_artefact", fails)
    metadata: dict[str, str] = {}
    asyncio.run(
        module._capture_submitted_file_if_available(
            context=cast(BrowserContext, object()),
            page=cast(Page, object()),
            row_locator=cast(Locator, object()),
            declaration=ExpedientesDeclaration(
                modelo="303",
                ejercicio=_YEAR,
                period=_PERIOD,
                expediente_id=_EXPEDIENTE,
                estado="ALTA",
                presented_at=datetime(_YEAR, 4, 20, tzinfo=UTC),
                archive_link_text="Ver",
                archive_cell_index=8,
            ),
            read_policy=READ_GUARD_POLICY,
            snapshot=cast(RegistrySnapshot, object()),
            operation=cast(PinnedAuthorityOperation, object()),
            observation_key=("303", _YEAR, _PERIOD, _EXPEDIENTE),
            artefact_sink=None,
            metadata=metadata,
        )
    )
    return metadata


def test_a_file_aeat_did_not_give_is_noted_on_its_return(monkeypatch: pytest.MonkeyPatch) -> None:
    noted = _noted(monkeypatch, JustificanteFetchError("synthetic fetch failure"))

    assert noted == {"submitted_file_capture_error": "synthetic fetch failure"}


def test_an_ended_session_is_not_noted_as_a_file_aeat_did_not_give(monkeypatch: pytest.MonkeyPatch) -> None:
    ended = SedeNavigationError("synthetic session end", failure_mode=SedeFailureMode.SESSION_ENDED)

    with pytest.raises(SedeNavigationError) as raised:
        _noted(monkeypatch, ended)

    assert raised.value is ended
