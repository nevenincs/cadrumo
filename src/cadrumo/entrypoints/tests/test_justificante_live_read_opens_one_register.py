"""A receipt capture opens the register once and searches it once at most.

The listing comes from the register reading a sync keeps when that answers the
pair; otherwise the register is opened and stays open, so the form that listed
the row is the one whose button is pressed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import cast

import pytest

from ...application.auth.certificate_secret_backend import CertificateSecretBackendFactory
from ...application.auth.operator_scope_ports import OperatorScopePorts
from ...application.live.expedientes_ports import ExpedientesDeclaration
from ...application.live.filed_register_ledger import FiledRegisterLedger
from ...application.live.filed_register_sweep import (
    FiledRegisterAnswerKind,
    FiledRegisterSweepResult,
    filed_register_answer,
)
from ...core.period import Period
from ...core.time.clock import now, today_madrid
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from .. import justificante_composition as module

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_MODELO = "130"
_YEAR = today_madrid().year - 1
_EXPEDIENTE = f"{_YEAR}13000000001A"
_CSV = "SYNTHETICCSV0001"


def _row() -> ExpedientesDeclaration:
    return ExpedientesDeclaration(
        modelo=_MODELO,
        ejercicio=_YEAR,
        period=Period.from_year_and_code(_YEAR, "1T"),
        expediente_id=_EXPEDIENTE,
        estado="ALTA",
        presented_at=now(),
        justificante_link_text="Ver",
    )


class _Register:
    """An open register that counts what it is asked."""

    def __init__(self) -> None:
        self.opened = self.closed = self.walks = 0
        self.captured: list[str] = []

    async def walk(self, *, modelo: str, ejercicio: int) -> tuple[ExpedientesDeclaration, ...]:
        assert (modelo, ejercicio) == (_MODELO, _YEAR)
        self.walks += 1
        return (_row(),)

    async def capture_justificante(self, declaration: ExpedientesDeclaration) -> tuple[SimpleNamespace, bytes]:
        self.captured.append(declaration.expediente_id)
        return SimpleNamespace(source_url=_CSV, sha256="0" * 64), b"synthetic receipt"


class _Ledger:
    def __init__(self, ledger: FiledRegisterLedger) -> None:
        self._ledger = ledger

    def load(self) -> FiledRegisterLedger:
        return self._ledger

    def store(self, ledger: FiledRegisterLedger) -> None:
        raise AssertionError("a receipt capture keeps no register reading")


def _stored_reading() -> FiledRegisterLedger:
    sweep = FiledRegisterSweepResult(
        answers=(filed_register_answer(_MODELO, _YEAR, FiledRegisterAnswerKind.ROWS, rows=(_row(),)),)
    )
    return FiledRegisterLedger().with_sweep(sweep, asked_at=now(), sign_in_method="certificate")


def _read(monkeypatch: pytest.MonkeyPatch, ledger: FiledRegisterLedger) -> tuple[_Register, list[bool]]:
    """Run the listing, the receipt and the close; return the register and how each opening asked."""
    register = _Register()
    through_engine: list[bool] = []

    async def verified(**_asked: object) -> tuple[object, object]:
        return object(), SimpleNamespace(cadrumo_live_filed_register_questions="engine")

    @asynccontextmanager
    async def playwright(_session: object) -> AsyncGenerator[object]:
        yield object()

    @asynccontextmanager
    async def opened(_session: object, **asked: object) -> AsyncGenerator[_Register]:
        register.opened += 1
        through_engine.append(asked["through_engine"] is True)
        try:
            yield register
        finally:
            register.closed += 1

    monkeypatch.setattr(module, "active_verified_session", verified)
    monkeypatch.setattr(module, "shared_playwright", playwright)
    monkeypatch.setattr(module, "open_declarations_register", opened)
    monkeypatch.setattr(module, "extract_csv_from_url", lambda url: url)
    monkeypatch.setattr(module, "FiledRegisterLedgerRepository", lambda: _Ledger(ledger))

    async def run() -> None:
        read = module.build_justificante_live_read_port(
            cast(CertificateSecretBackendFactory, object()),
            cast(OperatorScopePorts, object()),
            cast(PinnedAuthorityOperation, object()),
        )
        try:
            (listed,) = await read.declarations(modelo=_MODELO, year=_YEAR)
            captured = await read.capture(expediente_id=listed.expediente_id)
            assert (captured.expediente_id, captured.csv) == (_EXPEDIENTE, _CSV)
            assert register.closed == 0
        finally:
            await read.close()

    asyncio.run(run())
    return register, through_engine


def test_a_pair_the_stored_reading_answers_is_not_asked_for_its_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    register, through_engine = _read(monkeypatch, _stored_reading())

    assert (register.opened, register.closed, register.walks) == (1, 1, 0)
    assert (register.captured, through_engine) == ([_EXPEDIENTE], [True])


def test_a_pair_the_stored_reading_lacks_is_listed_and_captured_on_one_open_register(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register, through_engine = _read(monkeypatch, FiledRegisterLedger())

    assert (register.opened, register.closed, register.walks) == (1, 1, 1)
    assert (register.captured, through_engine) == ([_EXPEDIENTE], [True])
