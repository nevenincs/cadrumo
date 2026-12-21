"""A worker's secure-object writes check the pinned storage root once per call, never across calls.

A write call resolves its session keys once for every object it seals and every
route it digests. These tests pin both halves of that on real SQLite, a real
``BucketSession``, real AEAD and a real worker binding: the root identity is
checked again by every call, so a root replaced between two calls refuses the
second with the custody refusal and commits nothing; and one call's checks do
not grow with the number of objects and routes it writes.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from os import stat_result
from pathlib import Path
from uuid import uuid4

import pytest

from cadrumo.application.user_profile.access_contracts import ProfileAccessBinding
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity

from ......core.classification.policies import SensitivityClass
from ......core.secure_object_write import SecureObjectRoute, SecureObjectWrite
from ......core.time.clock import wall_now
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...master_key import active_session as active_session_module
from ...master_key.active_session import activate_session
from ...master_key.bucket_session import BucketSession
from ...master_key.profile_worker_binding import ProfileWorkerBindingOwner
from ...tests.engine_bootstrap import bootstrap_sqlite_engine
from ..secure_objects import SecureObjectRepository

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_NAMESPACE = "cadrumo.worker.root.identity"
_T0 = datetime(_HORIZON, 10, 1, 9, 0, 0, tzinfo=UTC)


def _write(key: str, *, routes: int = 0) -> SecureObjectWrite:
    return SecureObjectWrite(
        namespace=_NAMESPACE,
        object_key=key,
        classification=SensitivityClass.FINANCIAL,
        schema_version=1,
        written_at=_T0,
        payload=f"payload-{key}".encode(),
        routes=tuple(SecureObjectRoute(lookup_key=f"{key}-lookup-{index}", value=key) for index in range(routes)),
    )


@contextmanager
def _worker_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[SecureObjectRepository, Path, BucketSession]]:
    """Yield a repository under a session whose storage root a worker binding pins.

    The binding owner is a fresh one put where the session accessors read it,
    so the process-wide single-assignment owner is never bound by the test.
    """
    root = (tmp_path / "storage-root").resolve()
    root.mkdir()
    identity = ProfileWorkerIdentity(
        worker_id=uuid4(),
        runtime_boot_id=uuid4(),
        binding=ProfileAccessBinding(
            profile_id=uuid4(),
            installation_id=uuid4(),
            os_owner_id="test-owner",
            custody_generation=1,
            dek_epoch=uuid4(),
        ),
    )
    owner = ProfileWorkerBindingOwner()
    owner.bind(identity, storage_root=root)
    monkeypatch.setattr(active_session_module, "profile_worker_binding", owner)
    opened_at = wall_now()
    session = BucketSession.open_resumed(
        bucket_id=str(identity.binding.profile_id),
        dek=bytes(range(32)),
        idle_minutes=60,
        opened_at=opened_at,
        idle_deadline=opened_at + timedelta(minutes=60),
        absolute_deadline=opened_at + timedelta(minutes=60),
        storage_root=root,
    )
    engine = bootstrap_sqlite_engine(tmp_path / "secure-objects.db")
    try:
        with activate_session(session):
            yield SecureObjectRepository(engine=engine), root, session
    finally:
        session.close()
        engine.dispose()


def _replace(root: Path) -> None:
    root.rename(root.with_name("displaced-root"))
    root.mkdir()


def _stored_keys(repo: SecureObjectRepository) -> set[str]:
    return {
        key
        for key in ("first", "second")
        if repo.load(_NAMESPACE, key, expected_class=SensitivityClass.FINANCIAL, max_supported_version=1) is not None
    }


def test_a_root_replaced_between_two_batches_refuses_the_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _worker_repository(tmp_path, monkeypatch) as (repo, root, _session):
        repo.apply_batch((_write("first", routes=2),))
        assert repo.routed_values_many(_NAMESPACE, ["first-lookup-0"]) == {"first-lookup-0": ("first",)}
        _replace(root)

        with pytest.raises(AutomationCustodyError) as refused:
            repo.apply_batch((_write("second", routes=2),))
        assert refused.value.reason is AutomationCustodyCode.CONFLICT

        with pytest.raises(AutomationCustodyError):
            repo.save(
                namespace=_NAMESPACE,
                object_key="second",
                classification=SensitivityClass.FINANCIAL,
                schema_version=1,
                written_at=_T0,
                payload=b"payload-second",
            )
        with pytest.raises(AutomationCustodyError):
            repo.routed_values_many(_NAMESPACE, ["first-lookup-0"])


def test_nothing_from_the_refused_batch_is_committed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    displaced: list[Path] = []
    with _worker_repository(tmp_path, monkeypatch) as (repo, root, _session):
        repo.apply_batch((_write("first"),))
        _replace(root)
        displaced.append(root.with_name("displaced-root"))
        with pytest.raises(AutomationCustodyError):
            repo.apply_batch((_write("second"),))
        # Restoring the pinned directory restores its identity, so the store can be read again.
        root.rmdir()
        displaced[0].rename(root)
        assert _stored_keys(repo) == {"first"}


def test_one_batch_checks_the_root_a_fixed_number_of_times_however_many_objects_it_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DISCRIMINATING against a check per object digest, payload and route.

    The count is the same for a batch of one object and a batch of forty with
    three routes each, so it cannot be per object or per route.
    """
    original_stat = Path.stat
    with _worker_repository(tmp_path, monkeypatch) as (repo, root, _session):
        checked: list[Path] = []

        def stat(self: Path, *, follow_symlinks: bool = True) -> stat_result:
            if self == root:
                checked.append(self)
            return original_stat(self, follow_symlinks=follow_symlinks)

        counts: list[int] = []
        with monkeypatch.context() as patch:
            patch.setattr(Path, "stat", stat)
            for batch in ((_write("single", routes=3),), tuple(_write(f"row-{n}", routes=3) for n in range(40))):
                checked.clear()
                repo.apply_batch(batch)
                counts.append(len(checked))
        assert counts[0] == counts[1]
        assert 1 <= counts[1] <= 4
        assert len(repo.routed_values_many(_NAMESPACE, [f"row-{n}-lookup-2" for n in range(40)])) == 40
