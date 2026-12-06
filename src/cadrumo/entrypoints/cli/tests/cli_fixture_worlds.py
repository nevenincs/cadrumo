"""Application-owned ports for CLI test worlds and admitted invocation."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Literal, Protocol, Unpack
from uuid import UUID

import pytest
from click.testing import Result

from cadrumo_client.contracts.enrollment_proposal import EnrollmentProposal

from ....application.user_profile.automation_custody_port import AutomationSecretStore
from ....core.config import load_settings
from ....tests.cli_fixture_ports import ClickInvokeKwargs, CliInvocation

type BackendKind = Literal["active", "recorded_fx", "inventory", "surface", "validation", "sessionless"]


class HumanProbeSession(Protocol):
    """Admitted profile command interface for declaration assertions."""

    @property
    def profile_id(self) -> UUID: ...

    def invoke(self, args: Sequence[str], **kwargs: Unpack[ClickInvokeKwargs]) -> Result: ...


type ProfileSeeder = Callable[..., HumanProbeSession]


class ApiProbeSession(HumanProbeSession, Protocol):
    """Own-grant API inputs, interpreted by the tax assertion owner."""

    @property
    def grant_id(self) -> UUID: ...

    @property
    def key_id(self) -> UUID: ...

    @property
    def proposal(self) -> EnrollmentProposal: ...


class RegisteredCliProfile(Protocol):
    """Profile registration inputs retained by a host-owned native scenario."""

    @property
    def label(self) -> str | None: ...

    @property
    def passphrase(self) -> str: ...

    @property
    def storage_root(self) -> Path: ...

    def register(self, *, label: str, facts: Mapping[str, str]) -> None: ...
    def observe_failures(self, callback: Callable[[object], None]) -> None: ...


class CliWorldProvider(Protocol):
    """Own runtime setup and custody behind fixture lifetime ports."""

    def human_probe(
        self, tmp_path: Path, *, client_native_store: AutomationSecretStore | None = None
    ) -> AbstractContextManager[HumanProbeSession]: ...
    def api_probe(self, tmp_path: Path) -> AbstractContextManager[ApiProbeSession]: ...
    def native_profile(self, tmp_path: Path) -> AbstractContextManager[RegisteredCliProfile]: ...
    def profile_server(self, storage_root: Path) -> AbstractContextManager[None]: ...
    def seeded_profile(
        self, *, label: str, facts: Mapping[str, str] | None = None, complete: bool = True
    ) -> HumanProbeSession: ...
    def backend(self, kind: BackendKind, tmp_path: Path) -> AbstractContextManager[None]: ...
    def seeded_origin(
        self,
        *,
        seed: Callable[..., object],
        tmp_path_factory: pytest.TempPathFactory,
        invoke_cli: CliInvocation,
        name: str,
        origin_name: str,
    ) -> AbstractContextManager[object]: ...
    def seeded_copy(
        self,
        *,
        seed: Callable[..., object],
        request: pytest.FixtureRequest,
        tmp_path: Path,
        name: str,
        origin_name: str,
    ) -> AbstractContextManager[None]: ...
    def create_surface_profile(self, label: str = "operator", *, log_in: bool = True) -> None: ...
    def active_bucket_id(self) -> str: ...
    def set_profile_axis(self, key: str, value: str) -> None: ...


_PROVIDER: ContextVar[CliWorldProvider | None] = ContextVar("cli-fixture-world-provider", default=None)
_INVOKE: ContextVar[CliInvocation | None] = ContextVar("cli-fixture-joined-invocation", default=None)


@contextmanager
def bind_cli_fixture_ports(provider: CliWorldProvider, invoke: CliInvocation) -> Generator[None]:
    """Retain the injected world and invocation ports for one fixture lifetime."""
    provider_token = _PROVIDER.set(provider)
    invoke_token = _INVOKE.set(invoke)
    try:
        yield
    finally:
        _INVOKE.reset(invoke_token)
        _PROVIDER.reset(provider_token)


def cli_world_provider() -> CliWorldProvider:
    """Read the explicit repository-provided world port."""
    provider = _PROVIDER.get()
    if provider is None:
        raise RuntimeError("CLI scenario requires the injected cli_world_provider fixture")
    return provider


def invoke_joined_cli(args: Sequence[str], **kwargs: Unpack[ClickInvokeKwargs]) -> Result:
    """Invoke the CLI through its injected admitted-operator callback."""
    invoke = _INVOKE.get()
    if invoke is None:
        raise RuntimeError("CLI scenario requires the injected invoke_cli fixture")
    return invoke(args, **kwargs)


@contextmanager
def _secret_test_pipe(payload: Mapping[str, str]) -> Generator[int]:
    read_end, write_end = os.pipe()
    try:
        with os.fdopen(write_end, "w", encoding="utf-8") as stream:
            json.dump(dict(payload), stream)
        yield read_end
    finally:
        with suppress(OSError):
            os.close(read_end)


def invoke_filing_import(
    invoke: CliInvocation,
    *,
    work_unit_id: str,
    evidence_kind: str,
    evidence_reference_id: str,
    casilla_values: str | None = None,
    options: Sequence[str] = (),
    output_format: str = "json",
) -> Result:
    """Use distinct OS pipes because the test runner's synthetic stdin has no file descriptor."""
    passphrase = load_settings().cadrumo_dev_test_database_password.get_secret_value()
    payload = {"evidence_reference_id": evidence_reference_id}
    if casilla_values is not None:
        payload["casilla_values"] = casilla_values
    with _secret_test_pipe({"profile_passphrase": passphrase}) as profile_fd, _secret_test_pipe(payload) as command_fd:
        result = invoke(
            [
                "--profile", "operator", "--profile-secrets-fd", str(profile_fd), "--format", output_format,
                "--language", "en", "app", "modelo", "filing-record", "import", work_unit_id,
                "--evidence-kind", evidence_kind, "--secrets-fd", str(command_fd), *options,
            ],
        )  # fmt: skip
    assert passphrase not in result.output
    return result
