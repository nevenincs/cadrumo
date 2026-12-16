"""Editable docs runtime host and its isolated, recorded profile-worker script.

This fixture uses native transport and real encrypted profile workers. Its
explicit login observation and unavailable automation secret store are test
controls. The three sign-out journeys additionally use synthetic shared receipt
custody; none establish native credential-store or installed-wheel acceptance.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from threading import Event
from typing import Self, override
from uuid import UUID, uuid4

import keyring
import keyring.backends.null
import keyring.core
import pytest
from pydantic import BaseModel, Field

from cadrumo.adapters.outbound.fx.tests.recorded_ecb_rates import recorded_ecb_rate_provider
from cadrumo.application.exchange_rate_provider import bind_exchange_rate_provider_factory
from cadrumo.application.user_profile.access_contracts import LoginEligibility, OsLoginContext
from cadrumo.application.user_profile.automation_custody_port import NativeSecretBackend
from cadrumo.core.config import load_settings, override_settings
from cadrumo.core.models import STRICT_FROZEN_CONFIG
from cadrumo.core.time.clock import frozen_clock
from cadrumo.domain.calculations.registry.authority import (
    IndexedRegistryAuthority,
    PinnedAuthorityOperation,
)
from cadrumo.domain.calculations.registry.authority_location import bundled_authority_descriptor_path
from cadrumo.domain.calculations.registry.authority_store import AUTHORITY_DESCRIPTOR_FILENAME
from cadrumo.domain.calculations.registry.governed_fact_boundary import (
    GovernedProjectionCache,
    create_governed_model,
    load_governed_model_json,
    require_explicit_authority,
)
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.filing import software_identity
from cadrumo.entrypoints.adapter_composition import profile_adapter_composition
from cadrumo.tests.authority_run_snapshot import freeze_authority_root
from cadrumo_client.contracts.access_vocabulary import Availability
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.contracts import (
    ByteChannel,
    RefusalCode,
    RefusalError,
)
from cadrumo_client.transport.posix_endpoint import PosixEndpoint
from cadrumo_client.transport.windows import WindowsEndpoint
from cadrumo_runtime.adapters.server import RuntimeListener
from cadrumo_runtime.adapters.tests.retained_server import RetainedRuntimeTransportServer
from cadrumo_runtime.host.profile_connections import RuntimeProfileConnections
from cadrumo_runtime.host.worker import run

# The native worker runs this trusted fixture as a bare script with ``-I``.
# Isolated mode omits the checkout root, so its dev-only sibling needs the
# same explicit bootstrap as the other standalone development entrypoints.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from dev.dependency_observation.observation import active_observation
from dev.docs.sequences.observed_journals import WORKER_SCRIPT_NAME, prepare_worker_journals
from dev.docs.sequences.receipt_fixture import RECEIPT_FIXTURE_DIRECTORY, SequenceReceiptKeyring

_SANDBOX_INSTANT_CACHE: GovernedProjectionCache[str, datetime] = GovernedProjectionCache()


def sandbox_instant(*, authority: GovernedFactSource) -> datetime:
    """The frozen instant: 1 April, 09:00 UTC, of the newest filing year ``authority`` supports."""
    return _SANDBOX_INSTANT_CACHE.get_or_compute(
        authority,
        "sandbox_instant",
        lambda: datetime(authority.supported_filing_years().horizon, 4, 1, 9, 0, 0, tzinfo=UTC),
    )


class _SequenceRuntimeTransportServer(RetainedRuntimeTransportServer):
    """Pin the fixture clock in the host's separate connection threads too."""

    def __init__(
        self,
        listener: RuntimeListener,
        *,
        product_version: str,
        stop: Event,
        profiles: RuntimeProfileConnections,
        boot_id: UUID,
        frozen_instant: datetime,
    ) -> None:
        super().__init__(listener, product_version=product_version, stop=stop, profiles=profiles, boot_id=boot_id)
        self._frozen_instant = frozen_instant

    @override
    def _connection(self, channel: ByteChannel) -> None:
        with frozen_clock(self._frozen_instant):
            super()._connection(channel)


EXPORT_VERSION_FILE = "docs-export-version.json"
_EXPORT_VERSION_BYTES = 256
WORKER_SCRIPT: ContextVar[Path | None] = ContextVar("sequence_worker_script", default=None)


@contextmanager
def sequence_worker_script(script: Path) -> Generator[None]:
    """Select a trusted instrumented copy for this developer sequence scope."""
    token = WORKER_SCRIPT.set(script.resolve(strict=True))
    try:
        yield
    finally:
        WORKER_SCRIPT.reset(token)


class _RecordedExportVersion(BaseModel):
    """A public export control for this trusted fixture, never installed metadata."""

    model_config = STRICT_FROZEN_CONFIG
    package_version: str = Field(min_length=1, max_length=32)

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate the package version against the canonical AEAT Aux/VERSION contract."""
        require_explicit_authority(authority, subject="_RecordedExportVersion")
        with pytest.MonkeyPatch.context() as selected:
            selected.setattr(software_identity, "PACKAGE_VERSION", self.package_version)
            software_identity.aeat_aux_version(authority=authority)
        return self


@contextmanager
def export_version_authority(sandbox_root: Path) -> Generator[PinnedAuthorityOperation]:
    """Validate against the exact public generation copied for this sandbox."""
    authority = IndexedRegistryAuthority(sandbox_root / "docs-authority" / AUTHORITY_DESCRIPTOR_FILENAME)
    try:
        with authority.operation() as operation:
            yield operation
    finally:
        authority.close()


def publish_export_version(sandbox_root: Path) -> None:
    with export_version_authority(sandbox_root) as operation:
        recorded = create_governed_model(
            _RecordedExportVersion,
            authority=operation,
            package_version=software_identity.PACKAGE_VERSION,
        )
    with (sandbox_root / EXPORT_VERSION_FILE).open("x", encoding="utf-8") as destination:
        destination.write(recorded.model_dump_json())


@contextmanager
def recorded_export_version(sandbox_root: Path) -> Generator[None]:
    with (sandbox_root / EXPORT_VERSION_FILE).open("rb") as source:
        raw = source.read(_EXPORT_VERSION_BYTES + 1)
    if len(raw) > _EXPORT_VERSION_BYTES:
        raise ValueError("recorded documentation export version exceeds its finite limit")
    with export_version_authority(sandbox_root) as operation:
        recorded = load_governed_model_json(_RecordedExportVersion, raw, authority=operation)
    with pytest.MonkeyPatch.context() as selected:
        selected.setattr(software_identity, "PACKAGE_VERSION", recorded.package_version)
        yield


class _UnavailableSecretStore:
    """Refuse every automation facility access without resolving a native provider."""

    @property
    def backend(self) -> NativeSecretBackend:
        raise AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE)

    def read(self, namespace: str, account: str) -> None:
        raise AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE)

    def replace(self, namespace: str, account: str, value: object) -> None:
        raise AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE)

    def delete(self, namespace: str, account: str) -> None:
        raise AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE)


class SequenceLoginObservation:
    """Explicit fixture login facts; native transport still verifies the peer."""

    def __init__(self, owner: str, login_id: str) -> None:
        self.owner, self.login_id = owner, login_id

    # Logout is pushed, as for a Windows desktop session, so nothing is observed on an interval.
    logout_pushed = True

    def observe(self, *, credential_facilities: Availability) -> OsLoginContext:
        return OsLoginContext(
            login_id=self.login_id,
            os_owner_id=self.owner,
            active=True,
            unattended=LoginEligibility.INELIGIBLE,
            credential_facilities=credential_facilities,
        )


@contextmanager
def _worker_composition() -> Generator[None]:
    """Compose recorded dependencies after the canonical worker verifies its parent."""
    root = Path(load_settings().cadrumo_storage_root)
    # The isolated child carries no authority setting: it reads the generation the
    # sandbox published beside its storage, here at its composition entry rather
    # than at import, so its argument parser answers before that generation exists.
    published = IndexedRegistryAuthority(root.parent / "docs-authority" / AUTHORITY_DESCRIPTOR_FILENAME)
    try:
        with published.operation() as operation:
            instant = sandbox_instant(authority=operation)
    finally:
        published.close()
    previous_backend = keyring.core._keyring_backend
    receipt_root = root / RECEIPT_FIXTURE_DIRECTORY
    keyring.set_keyring(
        SequenceReceiptKeyring(receipt_root) if receipt_root.is_dir() else keyring.backends.null.Keyring()
    )
    try:
        with (
            override_settings(
                cadrumo_authority_root=root.parent / "docs-authority",
                cadrumo_output_language="en",
                cadrumo_live_tests_enabled="",
                cadrumo_live_tests_google="",
            ),
            recorded_export_version(root.parent),
            frozen_clock(instant),
            bind_exchange_rate_provider_factory(recorded_ecb_rate_provider),
            profile_adapter_composition(automation_secrets_store=_UnavailableSecretStore()),
        ):
            yield
    finally:
        keyring.core._keyring_backend = previous_backend


@contextmanager
def sequence_runtime(
    root: Path, *, frozen_instant: datetime, signed_in_profile: UUID | None = None
) -> Generator[RetainedRuntimeTransportServer]:
    """Serve the sandbox's exact endpoint, its connections at ``frozen_instant``, before any frontend connects."""
    from cadrumo_runtime.adapters.tests.profile_worker_support import NativeRuntimeFixtureOwner

    # The parent carries a published authority in its Python settings context.
    # A fresh isolated child cannot inherit that context. Give the trusted
    # fixture script the same public generation through the existing snapshot
    # owner, without widening the native launch environment. Keep public bytes
    # beside private storage: Windows storage ACL propagation changes metadata
    # that the immutable authority reader correctly refuses after admission.
    selected = bundled_authority_descriptor_path().resolve(strict=True)
    staged = freeze_authority_root(selected.parent, root.parent / "docs-publication-stage")
    if staged is None:
        raise RefusalError(RefusalCode.UNAVAILABLE)
    authority_root = root.parent / "docs-authority"
    sandbox_root = root.resolve(strict=True).parent
    if not staged.resolve(strict=True).is_relative_to(sandbox_root) or not authority_root.resolve().is_relative_to(
        sandbox_root
    ):
        raise RefusalError(RefusalCode.PEER_UNTRUSTED)
    staged.rename(authority_root)
    publish_export_version(sandbox_root)
    endpoint = WindowsEndpoint(storage_root=root) if sys.platform == "win32" else PosixEndpoint(storage_root=root)
    stop, boot = Event(), uuid4()
    owner = NativeRuntimeFixtureOwner(endpoint, stop, timeout=25)
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docs-runtime")
    owner.executor = pool
    primary: BaseException | None = None
    journals = prepare_worker_journals(root)
    try:
        profiles = RuntimeProfileConnections(
            storage_root=root,
            storage_identity=endpoint.storage_identity,
            runtime_boot_id=boot,
            stop=stop,
            capture_login=lambda channel: SequenceLoginObservation(channel.peer.os_owner_id, str(boot)),
            secret_store=_UnavailableSecretStore,
            worker_script=_worker_script(journals),
        )
        profiles.prepare_registry()
        server = _SequenceRuntimeTransportServer(
            endpoint,
            product_version=version("cadrumo"),
            stop=stop,
            profiles=profiles,
            boot_id=boot,
            frozen_instant=frozen_instant,
        )
        context = copy_context()

        def serve() -> None:
            context.run(server.serve)

        running = pool.submit(serve)
        owner.running = running
        owner.server = server
        # Poll terminal state without imposing an elapsed startup deadline.
        # A slow host can finish binding; a failed server still reports its
        # original exception instead of leaving the readiness wait parked.
        while not server.ready.wait(0.1):
            if running.done():
                running.result()
                raise RefusalError(RefusalCode.ENDPOINT_NOT_READY)
        if signed_in_profile is not None:
            _establish_synthetic_sign_in(signed_in_profile)
        yield server
    except BaseException as error:
        primary = error
        raise
    finally:
        owner.close_from_sync(task_name="docs-runtime-close", primary_error=primary)
        observation = active_observation()
        if observation is not None and journals is not None:
            observation.harvest(journals)


def _worker_script(journals: Path | None) -> Path:
    """Select the worker script: a scoped override, else this fixture, observed when the check is.

    An override is an instrumented copy that installs no observer, so its
    workers' reads are unknown and the check's observation is incomplete.
    """
    selected = WORKER_SCRIPT.get()
    if selected is not None:
        observation = active_observation()
        if observation is not None:
            observation.note_incomplete(f"unobserved worker script {selected.name}")
        return selected
    if journals is not None:
        return (journals / WORKER_SCRIPT_NAME).resolve()
    return Path(__file__).resolve()


def _establish_synthetic_sign_in(profile_id: UUID) -> None:
    """Mint real runtime-owned proof for the fixture's explicit sign-out scenario."""
    from cadrumo.core.operations import OperationFrontendProjection
    from cadrumo_client.transport.installed_client import open_installed_client

    client = asyncio.run(open_installed_client(profile_id=profile_id, frontend=OperationFrontendProjection.CLI))
    proof = bytearray(load_settings().cadrumo_dev_test_database_password.get_secret_value(), "utf-8")
    try:
        admitted = client.login_password(proof, persist_receipt=True)
        if admitted.human_login is None or not admitted.human_login.session_persisted:
            raise RefusalError(RefusalCode.INVALID_FRAME)
    finally:
        proof[:] = bytes(len(proof))
        client.close()


if __name__ == "__main__":
    raise SystemExit(run(composition_factory=_worker_composition))
