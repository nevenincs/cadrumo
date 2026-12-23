"""The Cl@ve Movil persisted-session probe proves a stored session and never asks the phone.

A probe is the read path's first step: it must reuse a session AEAT still
accepts, and when AEAT does not accept it the probe must fail without clicking
through the Cl@ve selector, because that click sends a new approval request to
the person's phone. The browser is a double at the provider's browser port;
everything else, the encrypted session store included, is the real provider.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import pytest

from ......application.auth.protocols import (
    BrowserContextPort,
    BrowserContextProvisioner,
    BrowserPagePort,
    BrowserResponsePort,
    BrowserSessionPort,
)
from ......core.config import Settings
from ......domain.calculations.registry.authority import PinnedAuthorityOperation
from ......domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....persistence.storage.tests.secure_sql import isolated_runtime_profile
from .. import session_store
from ..clave_movil import ClaveMovilAuthProvider
from ..clave_movil_metadata import ClaveMovilSessionMetadata
from ..clave_permanente import ClavePermanenteAuthProvider
from ..clave_permanente_metadata import ClavePermanenteSessionMetadata
from .clave_movil_support import CLAVE_SURFACE, DOMAINS, clave_movil_run, clave_movil_settings_for
from .clave_permanente_support import clave_permanente_settings_for

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter, pytest.mark.usefixtures("operation")]

_IDENTITY = "12345678Z"
_STORAGE_STATE: dict[str, object] = {"cookies": [{"name": "synthetic-session"}], "origins": []}


@pytest.fixture(autouse=True)
def _isolated_secure_session_backend(tmp_path: Path):
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="6b1f0c52-5e8a-4d43-9a57-0d2f1c3b7e14"):
        yield


class _Response:
    ok = True
    status = 200


class _Page:
    """Page double that lands every navigation on one fixed URL and records what is driven."""

    def __init__(self, landing_url: str, calls: list[tuple[str, str]]) -> None:
        self._landing_url = landing_url
        self._calls = calls
        self.url = ""

    async def goto(self, url: str, *, timeout: float | None = None) -> BrowserResponsePort | None:
        del timeout
        self._calls.append(("goto", url))
        self.url = self._landing_url
        return _Response()

    async def click(self, selector: str) -> None:
        self._calls.append(("click", selector))

    async def close(self) -> None:
        self._calls.append(("close", ""))


class _Context:
    def __init__(self, landing_url: str, calls: list[tuple[str, str]]) -> None:
        self._landing_url = landing_url
        self._calls = calls

    async def new_page(self) -> BrowserPagePort:
        return _Page(self._landing_url, self._calls)

    async def storage_state(self) -> Mapping[str, object]:
        return _STORAGE_STATE

    async def close(self) -> None:
        self._calls.append(("context-close", ""))


class _BrowserSession:
    def __init__(self, landing_url: str, calls: list[tuple[str, str]]) -> None:
        self._landing_url = landing_url
        self._calls = calls

    async def create_context(
        self,
        *,
        provisioner: BrowserContextProvisioner | None = None,
        storage_state: Mapping[str, object] | None = None,
    ) -> BrowserContextPort:
        assert provisioner is None
        assert storage_state == _STORAGE_STATE
        return _Context(self._landing_url, self._calls)

    async def close(self) -> None:
        self._calls.append(("browser-close", ""))


def _provider(tmp_path: Path, landing_url: str, calls: list[tuple[str, str]]) -> ClaveMovilAuthProvider:
    async def factory(settings: Settings) -> BrowserSessionPort:
        del settings
        return _BrowserSession(landing_url, calls)

    return ClaveMovilAuthProvider(
        clave_movil_settings_for(tmp_path, CADRUMO_CLAVE_MOVIL_DNI_NIE=_IDENTITY),
        browser_session_factory=factory,
    )


def _store_session(
    provider: ClaveMovilAuthProvider, *, landing_url: str | None, signed_in_ago: timedelta = timedelta(minutes=2)
) -> None:
    signed_in_at = datetime.now(UTC).replace(microsecond=0) - signed_in_ago
    metadata = ClaveMovilSessionMetadata(
        identity_nif=_IDENTITY,
        authenticated_at=signed_in_at,
        idle_deadline=signed_in_at + timedelta(minutes=15),
        storage_state_sha256=session_store.storage_state_sha256(_STORAGE_STATE),
        used_non_qr_fallback=False,
        verification_code=None,
        landing_url=landing_url,
    )
    session_store.save(
        provider._storage_state_path(), storage_state=_STORAGE_STATE, metadata=metadata.model_dump(mode="json")
    )


def _selector_landing(settings: Settings) -> str:
    return settings.aeat_clave_sede_access_url_template.format(
        target=quote(settings.aeat_sede_expedientes_path, safe="")
    )


def test_a_session_without_landing_metadata_that_lands_on_the_selector_fails_without_a_click(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    calls: list[tuple[str, str]] = []
    settings = clave_movil_settings_for(tmp_path, CADRUMO_CLAVE_MOVIL_DNI_NIE=_IDENTITY)
    selector = _selector_landing(settings)
    assert CLAVE_SURFACE.selector_access_path_marker in selector
    provider = _provider(tmp_path, selector, calls)
    _store_session(provider, landing_url=None)

    async def run(*, authority: GovernedFactSource) -> None:
        _session, assertion = await provider.probe_persisted_session(authority=authority)
        assert assertion.is_valid is False
        await provider.close()

    clave_movil_run(run(authority=operation))

    assert ("goto", selector) in calls
    assert [call for call in calls if call[0] == "click"] == []
    assert session_store.exists(provider._storage_state_path())


@pytest.mark.parametrize(("non_qr", "browsers"), [(True, 1), (False, 2)])
def test_a_login_after_a_refused_probe_keeps_its_browser_unless_the_person_must_see_one(
    tmp_path: Path, operation: PinnedAuthorityOperation, non_qr: bool, browsers: int
) -> None:
    calls: list[tuple[str, str]] = []
    opened: list[bool] = []
    settings = clave_movil_settings_for(tmp_path, CADRUMO_CLAVE_MOVIL_DNI_NIE=_IDENTITY).model_copy(
        update={"cadrumo_clave_prefer_non_qr": non_qr, "cadrumo_browser_headless": True}
    )

    async def factory(settings: Settings) -> BrowserSessionPort:
        opened.append(settings.cadrumo_browser_headless)
        return _BrowserSession(_selector_landing(settings), calls)

    provider = ClaveMovilAuthProvider(settings, browser_session_factory=factory)
    _store_session(provider, landing_url=None)

    async def run(*, authority: GovernedFactSource) -> None:
        await provider.probe_persisted_session(authority=authority)
        await provider._fresh_login_browser()

    clave_movil_run(run(authority=operation))

    assert opened == [True, False][:browsers]
    assert calls.count(("browser-close", "")) == browsers - 1


def test_a_session_aeat_still_accepts_is_reused_and_its_deadline_refreshed(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    calls: list[tuple[str, str]] = []
    settings = clave_movil_settings_for(tmp_path, CADRUMO_CLAVE_MOVIL_DNI_NIE=_IDENTITY)
    landing = f"{DOMAINS.www6}{settings.aeat_sede_expedientes_path}"
    provider = _provider(tmp_path, landing, calls)
    _store_session(provider, landing_url=landing)
    stored_deadline = provider._load_metadata(
        provider._storage_state_path(), provider._load_persisted(provider._storage_state_path())
    ).idle_deadline

    async def run(*, authority: GovernedFactSource) -> None:
        session, assertion = await provider.probe_persisted_session(authority=authority)
        assert assertion.is_valid is True
        assert session.identity_nif == _IDENTITY
        await provider.close()

    clave_movil_run(run(authority=operation))

    assert [call for call in calls if call[0] in {"goto", "click"}] == [("goto", landing)]
    refreshed = provider._load_metadata(
        provider._storage_state_path(), provider._load_persisted(provider._storage_state_path())
    )
    assert refreshed.idle_deadline > stored_deadline


def test_a_session_past_the_local_deadline_is_probed_live_and_reused_when_aeat_accepts_it(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    calls: list[tuple[str, str]] = []
    settings = clave_movil_settings_for(tmp_path, CADRUMO_CLAVE_MOVIL_DNI_NIE=_IDENTITY)
    landing = f"{DOMAINS.www6}{settings.aeat_sede_expedientes_path}"
    provider = _provider(tmp_path, landing, calls)
    _store_session(provider, landing_url=landing, signed_in_ago=timedelta(hours=2))
    stored_deadline = provider._load_metadata(
        provider._storage_state_path(), provider._load_persisted(provider._storage_state_path())
    ).idle_deadline
    assert stored_deadline <= datetime.now(UTC)

    async def run(*, authority: GovernedFactSource) -> None:
        session, assertion = await provider.probe_persisted_session(authority=authority)
        assert assertion.is_valid is True
        assert session.identity_nif == _IDENTITY
        await provider.close()

    clave_movil_run(run(authority=operation))

    assert [call for call in calls if call[0] in {"goto", "click"}] == [("goto", landing)]
    refreshed = provider._load_metadata(
        provider._storage_state_path(), provider._load_persisted(provider._storage_state_path())
    )
    assert refreshed.idle_deadline > datetime.now(UTC)


def test_a_clave_permanente_session_past_the_local_deadline_is_probed_live_and_reused(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    calls: list[tuple[str, str]] = []
    settings = clave_permanente_settings_for(
        tmp_path, CADRUMO_CLAVE_PERMANENTE_DNI_NIE=_IDENTITY, CADRUMO_CLAVE_PERMANENTE_PASSWORD="never-submitted"
    )
    landing = f"{DOMAINS.www6}{settings.aeat_sede_expedientes_path}"

    async def factory(settings: Settings) -> BrowserSessionPort:
        del settings
        return _BrowserSession(landing, calls)

    provider = ClavePermanenteAuthProvider(settings, browser_session_factory=factory)
    signed_in_at = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    metadata = ClavePermanenteSessionMetadata(
        identity_nif=_IDENTITY,
        authenticated_at=signed_in_at,
        idle_deadline=signed_in_at + timedelta(minutes=15),
        storage_state_sha256=session_store.storage_state_sha256(_STORAGE_STATE),
        landing_url=landing,
    )
    path = provider._storage_state_path()
    session_store.save(path, storage_state=_STORAGE_STATE, metadata=metadata.model_dump(mode="json"))

    async def run(*, authority: GovernedFactSource) -> None:
        session, assertion = await provider.probe_persisted_session(authority=authority)
        assert assertion.is_valid is True
        assert session.identity_nif == _IDENTITY
        await provider.close()

    clave_movil_run(run(authority=operation))

    assert [call for call in calls if call[0] in {"goto", "click"}] == [("goto", landing)]
    refreshed = provider._load_metadata(path, provider._load_persisted(path))
    assert refreshed.idle_deadline > datetime.now(UTC)
