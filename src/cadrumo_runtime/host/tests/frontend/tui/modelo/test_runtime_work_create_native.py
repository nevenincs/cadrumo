"""The TUI work-create handoff shows the ceded redirect the registered operation refuses with.

A real runtime server with a real profile worker serves one password-authenticated
TUI session. The handoff submits work for a tax another administration manages;
the operation refuses it under the ceded code, and the TUI raises that refusal's
own redirect, with no work unit created for the profile.
"""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from importlib.metadata import version
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest

from cadrumo.adapters.persistence.storage.custody.tests.enrollment_support import PROFILE_INPUT, administration_subject
from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.application.modelo.work_create_operation import MODELO_WORK_CREATE_CEDED_REFUSAL_CODE
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.entrypoints.tui.modelo.lifecycle import ModeloLifecycleActionUnavailableError
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.installation import installation
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_client.transport.workbench_generation import read_workbench_generation
from cadrumo_runtime.adapters.tests.profile_worker_support import owner_id
from cadrumo_runtime.adapters.tests.retained_server import RetainedRuntimeTransportServer
from cadrumo_runtime.host.profile_connections import RuntimeProfileConnections

from .....frontend.tui.modelo import runtime_work_create
from ....served_runtime import SyntheticLogin, connect_installed

_HORIZON = filing_year_envelope().horizon

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real native profile workers"),
]

_CEDED = "650"
_PERIOD = Period.from_year_and_code(_HORIZON - 1, "0A")


def _declared_modelos(client: FrontendClient) -> set[str]:
    """The modelos a fresh runtime generation lists for this session's profile."""
    projection = read_workbench_generation(client, output_language=OutputLanguage.EN, timeout=90).declarations
    assert projection.projection is not None
    return {str(item.modelo) for item in projection.projection.declarations}


def _refuse_ceded(human: FrontendClient) -> None:
    handoff = runtime_work_create.compose_runtime_work_create_handoff(
        human, refresh_after_success=lambda: pytest.fail("a refused creation cannot refresh")
    )
    with pytest.raises(ModeloLifecycleActionUnavailableError) as raised:
        handoff(_CEDED, _PERIOD.filing_year, _PERIOD)
    assert raised.value.translated_message == f"cli.app.modelo.work.create_stub_modelo_{_CEDED}_refused"
    context = raised.value.context
    assert context is not None
    assert context["modelo"] == _CEDED
    assert context["refusal_code"] == MODELO_WORK_CREATE_CEDED_REFUSAL_CODE
    assert context["terminal_condition"] == "refused"
    assert context["effect"] == "none"
    assert _CEDED not in _declared_modelos(human)


def test_ceded_modelo_is_refused_by_the_operation_and_shown_with_its_redirect(tmp_path: Path) -> None:
    storage_root = tmp_path / "cadrumo-storage"
    storage_root.mkdir()
    endpoint = WindowsEndpoint(storage_root=storage_root)
    installation_identity = installation(
        storage_root=storage_root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity
    )
    with administration_subject(
        tmp_path, os_owner_id=owner_id(), installation_id=installation_identity.installation_id
    ) as subject:
        profile_id = subject.store.binding.profile_id
        close_active_bucket_session()
        stop, boot = Event(), uuid4()
        profiles = RuntimeProfileConnections(
            storage_root=storage_root,
            storage_identity=endpoint.storage_identity,
            runtime_boot_id=boot,
            stop=stop,
            capture_login=lambda _channel: SyntheticLogin("tui-work-create-ceded-login"),
            secret_store=lambda: subject.native,
        )
        profiles.prepare_registry()
        server = RetainedRuntimeTransportServer(
            endpoint, product_version=version("cadrumo"), stop=stop, profiles=profiles, boot_id=boot
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(server.serve)
            try:
                assert server.ready.wait(3)
                with ExitStack() as cleanup:
                    human = FrontendClient(
                        connect_installed(endpoint), profile_id=profile_id, frontend=OperationFrontendProjection.TUI
                    )
                    cleanup.callback(human.close)
                    password = bytearray(PROFILE_INPUT.encode())
                    human.login_password(password)
                    assert not any(password)
                    _refuse_ceded(human)
            finally:
                primary = sys.exception()
                stop.set()
                try:
                    try:
                        running.result(timeout=20)
                    except Exception:
                        if primary is None:
                            raise
                finally:
                    endpoint.close()
