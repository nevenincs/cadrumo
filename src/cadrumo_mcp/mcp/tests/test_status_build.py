"""Status names the build it runs as, so evidence an agent gathers ties to one build."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import pytest

from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.product_version import installed_product_version

from .. import runtime_adapter as runtime_adapter_module
from ..runtime_adapter import RuntimeMcpAdapter
from ..runtime_admission import McpAdmission
from ..service_build import service_build
from .admitted_lease import AdmittedLease

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_PACKAGE_BUILD_ID = "2026120808"


@pytest.fixture
def packaged_interpreter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run this process as the interpreter of a native package whose build record names a build."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "package-manifest.json").write_text("{}", encoding="utf-8")
    record = {"version": installed_product_version(), "build_id": _PACKAGE_BUILD_ID, "build_type": "release"}
    (data / "build.json").write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    service_build.cache_clear()
    try:
        yield
    finally:
        service_build.cache_clear()


@pytest.mark.anyio
@pytest.mark.usefixtures("packaged_interpreter")
@pytest.mark.parametrize("admission", [McpAdmission.DOOR, McpAdmission.KEY])
async def test_status_names_the_package_build_under_door_and_key_admission(
    admission: McpAdmission, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_id, key_id = uuid4(), uuid4()
    lease = AdmittedLease(profile_id)

    async def open_credential_client(*, credential_reference: UUID, **_binding: object) -> AdmittedLease:
        assert credential_reference == key_id
        return lease

    monkeypatch.setattr(runtime_adapter_module, "open_installed_credential_client", open_credential_client)
    if admission is McpAdmission.DOOR:
        adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, lease), door=True)
    else:
        adapter = RuntimeMcpAdapter(profile_id=profile_id, client=None)
        await adapter.bootstrap_reference(key_id)
    try:
        assert adapter.admission is admission
        reply = await adapter.call("status", {})
    finally:
        await adapter.close()

    assert reply["session"] == admission.value
    assert reply["build"] == {"version": installed_product_version(), "build_id": _PACKAGE_BUILD_ID}
