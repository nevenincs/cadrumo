"""Non-QR Cl@ve Movil fallback: the DNI/NIE contraste form is driven per identity kind."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from ......core.config import Settings
from ......domain.calculations.registry.authority import PinnedAuthorityOperation
from ......domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ..clave_movil import ClaveMovilAuthProvider
from ..clave_movil_support import ClaveMovilConfigurationError
from .clave_movil_support import CLAVE_SURFACE, clave_movil_run

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter, pytest.mark.usefixtures("operation")]

_NIE = "X0001500M"
_DNI = "12345678Z"
_SOPORTE = "E12345678"
_FECHA = (date.today() + timedelta(days=3650)).isoformat()

type _Call = tuple[str, str, object]


class _RecordingPage:
    """Page double recording every driven call; ``content`` serves benign HTML."""

    url = "https://example.invalid/"

    def __init__(self) -> None:
        self.calls: list[_Call] = []

    async def goto(self, url: str, *, timeout: float | None = None) -> None:
        self.calls.append(("goto", url, timeout))

    async def close(self) -> None:
        self.calls.append(("close", "", None))

    async def click(self, selector: str) -> None:
        self.calls.append(("click", selector, None))

    async def fill(self, selector: str, value: str) -> None:
        self.calls.append(("fill", selector, value))

    async def type(self, selector: str, value: str) -> None:
        self.calls.append(("type", selector, value))

    async def wait_for_selector(self, selector: str, *, timeout: float | None = None) -> None:
        self.calls.append(("wait", selector, timeout))

    async def content(self) -> str:
        return "<html><body>ready</body></html>"


def _provider(
    tmp_path: Path, *, dni_fecha: str | None = None, nie_soporte: str | None = None
) -> ClaveMovilAuthProvider:
    settings = Settings(
        cadrumo_storage_root=tmp_path / "storage",
        cadrumo_clave_prefer_non_qr=True,
        cadrumo_clave_movil_dni_fecha=dni_fecha,
        cadrumo_clave_movil_nie_soporte=None if nie_soporte is None else SecretStr(nie_soporte),
    )
    return ClaveMovilAuthProvider(settings)


def _drive(
    provider: ClaveMovilAuthProvider, page: _RecordingPage, identity: str, *, authority: GovernedFactSource
) -> None:
    clave_movil_run(provider._drive_non_qr_fallback(page, identity, authority=authority))


def test_nie_types_soporte_and_never_touches_the_dni_date(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    provider = _provider(tmp_path, nie_soporte=_SOPORTE)
    page = _RecordingPage()
    timeout = provider._navigation_timeout_ms

    _drive(provider, page, _NIE, authority=operation)

    surface = CLAVE_SURFACE
    assert page.calls == [
        ("wait", surface.nif_input_selector, timeout),
        ("fill", surface.nif_input_selector, ""),
        ("type", surface.nif_input_selector, _NIE),
        ("wait", surface.nie_soporte_visible_selector, timeout),
        ("type", surface.nie_soporte_input_selector, _SOPORTE),
        ("wait", surface.continue_button_visible_selector, timeout),
        ("click", surface.continue_button_selector, None),
    ]


def test_dni_types_the_date_and_never_touches_the_soporte(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    provider = _provider(tmp_path, dni_fecha=_FECHA)
    page = _RecordingPage()
    timeout = provider._navigation_timeout_ms

    _drive(provider, page, _DNI, authority=operation)

    surface = CLAVE_SURFACE
    assert page.calls == [
        ("wait", surface.nif_input_selector, timeout),
        ("fill", surface.nif_input_selector, ""),
        ("type", surface.nif_input_selector, _DNI),
        ("wait", surface.dni_fecha_visible_selector, timeout),
        ("type", surface.dni_fecha_input_selector, _FECHA),
        ("wait", surface.continue_button_visible_selector, timeout),
        ("click", surface.continue_button_selector, None),
    ]


def test_nie_without_soporte_refuses_before_typing_contraste_or_continuing(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    provider = _provider(tmp_path)
    page = _RecordingPage()
    timeout = provider._navigation_timeout_ms

    with pytest.raises(ClaveMovilConfigurationError):
        _drive(provider, page, _NIE, authority=operation)

    surface = CLAVE_SURFACE
    assert page.calls == [
        ("wait", surface.nif_input_selector, timeout),
        ("fill", surface.nif_input_selector, ""),
        ("type", surface.nif_input_selector, _NIE),
        ("wait", surface.nie_soporte_visible_selector, timeout),
    ]
