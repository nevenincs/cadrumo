"""An approval given late in the window survives the page loading that follows it."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ......core.config import Settings
from ......domain.calculations.registry.authority import PinnedAuthorityOperation
from ...browser.tests.real_http_boundary import open_real_browser_session, opened_http_boundary
from ..clave_movil import ClaveMovilAuthProvider
from ..clave_provider_common import default_sede_target_url

if TYPE_CHECKING:
    from playwright.async_api import Route

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter, pytest.mark.usefixtures("operation")]

_APPROVAL_WINDOW_MS = 1_500
_WAITING_HTML = '<span id="spanCodigoVerificacion">ABC</span>'
_REPRESENTATION_HTML = """
    <form id="repForm" action="{target}"><input id="propio" name="representacion" type="radio" checked>
    <label for="propio">Actuar en nombre propio</label>
    <input id="representante" name="representacion" type="radio"></form>
    <button type="submit" form="repForm">Confirmar</button>
"""


async def _wait_for_landing(tmp_path: Path, operation: PinnedAuthorityOperation, *, approve_after_ms: int) -> str:
    """Serve AEAT's waiting page, approve after a delay, land slowly, and return the final page path."""
    settings = Settings(cadrumo_storage_root=tmp_path, cadrumo_browser_navigation_timeout_ms=15_000)
    aeat = settings.external_constants().aeat
    target = default_sede_target_url(settings)
    representation = f"{aeat.domains.www6}{aeat.clave_movil.dialogo_representacion_path}"
    challenge = f"{aeat.domains.www6}{aeat.clave_movil.obtener_clave_movil_non_qr_path}"
    approve = f"<script>setTimeout(() => location.href = '{representation}', {approve_after_ms})</script>"

    async def serve(route: Route) -> None:
        url = route.request.url
        if url.startswith(representation):
            body = _REPRESENTATION_HTML.format(target=target)
        elif url.startswith(target):
            await asyncio.sleep(_APPROVAL_WINDOW_MS / 1000)
            body = "<h1>Mis Expedientes</h1>"
        else:
            body = _WAITING_HTML + approve
        await route.fulfill(content_type="text/html", body=body)

    async with opened_http_boundary() as boundary:
        playwright, session = await open_real_browser_session(
            boundary=boundary, settings=settings, profile_name="late-approval"
        )
        try:
            context = await session.create_context()
            page = await context.new_page()
            await page.route("**/*", serve)
            await page.goto(challenge)
            await ClaveMovilAuthProvider(settings)._wait_for_post_auth_landing(
                page, aeat.sede_paths.expedientes_resumen, _APPROVAL_WINDOW_MS, authority=operation
            )
            return page.url
        finally:
            await session.close()
            await playwright.stop()


@pytest.mark.asyncio
async def test_a_late_approval_is_kept_while_its_landing_loads(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    landed = await _wait_for_landing(tmp_path, operation, approve_after_ms=_APPROVAL_WINDOW_MS - 700)
    assert Settings.external_constants().aeat.sede_paths.expedientes_resumen in landed


@pytest.mark.asyncio
async def test_an_approval_never_given_still_times_out(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    with pytest.raises(TimeoutError):
        await _wait_for_landing(tmp_path, operation, approve_after_ms=60_000)
