"""The API key store against a real encrypted profile and the real OS store of each system.

Every case drives the store through :class:`ApiKeyStorePort`, the door the
key verification and the key acts call. The OS store is the one this system
selects; a case for another system is reported as not run here. Items a case
creates are removed by their exact identifiers and read back as absent; on
Windows the store's listing under the key namespace is also compared with a
capture taken before the case.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import sys
from collections.abc import AsyncGenerator, Callable, Generator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, SecretBytes
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.tests.sealed_profile_world import copied_profile_world, sealed_profile_world
from cadrumo.adapters.persistence.storage.custody import api_key_store as store_module
from cadrumo.adapters.persistence.storage.custody.api_key_form import API_KEY_PREFIX, parse_api_key
from cadrumo.adapters.persistence.storage.custody.api_key_store import API_KEY_WRAP_NAMESPACE, ApiKeyCustodyStore
from cadrumo.adapters.persistence.storage.custody.automation_crypto import generate_api_key
from cadrumo.adapters.persistence.storage.custody.automation_native_identity import (
    CLIENT_NAMESPACE,
    CONTROL_NAMESPACE,
    WRAP_NAMESPACE,
)
from cadrumo.adapters.persistence.storage.custody.automation_store_composition import (
    installed_automation_secret_store,
)
from cadrumo.adapters.persistence.storage.custody.capsule import (
    inventory_committed_profile_custody_capsule,
    load_committed_profile_password_material,
)
from cadrumo.adapters.persistence.storage.custody.paths import profile_custody_path
from cadrumo.adapters.persistence.storage.master_key.active_session import get_active_master_key
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import profile_authority_contexts
from cadrumo.adapters.persistence.storage.tests.profile_session_setup import reset_test_profile_session
from cadrumo.application.operations.models import OperationIdentity, OperationRequest, new_operation_id
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operations.secret_reply import OperationSecretReplies
from cadrumo.application.user_profile.access_contracts import KeyState, ProfileAccessBinding
from cadrumo.application.user_profile.api_key_administration import (
    API_KEY_ADD_DEFINITION_ID,
    API_KEY_DISPLAY_DEFINITION_ID,
    API_KEY_LIST_DEFINITION_ID,
    API_KEY_REMOVE_DEFINITION_ID,
    ApiKeyAddRequest,
    ApiKeyAddResult,
    ApiKeyAdministrationExecutor,
    ApiKeyDisplayRequest,
    ApiKeyListResult,
    ApiKeyProfileRequest,
    ApiKeyRemoveResult,
    ApiKeyRequest,
    ProfileDataKeyLoan,
)
from cadrumo.application.user_profile.api_key_store_port import (
    ApiKeyMetadata,
    ApiKeyStoreError,
    ApiKeyStorePort,
    ApiKeyStoreRefusal,
    IssuedApiKey,
)
from cadrumo.application.user_profile.automation_custody_port import AutomationSecretStore, NativeSecretBackend
from cadrumo.application.user_profile.capsule_archive import export_profile_capsule_archive
from cadrumo.application.user_profile.registration import register_profile_with_credentials
from cadrumo.core.operations import OperationEffect, profile_operation_subject
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.tests.os_keychain_hook import require_os_credential_store
from cadrumo_client.contracts.access_refusals import KeyVerificationOutcome
from cadrumo_client.contracts.access_vocabulary import AccessScope, OperationsMode
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_persistence_adapter,
    pytest.mark.os_keychain,
    pytest.mark.serial,
    pytest.mark.usefixtures("authority_operation"),
]

_CREDENTIAL_INPUT = "synthetic-api-key-store-passphrase"
_CREATED = datetime.fromtimestamp(1_800_000_000, UTC)
_OLD_NAMESPACES = (CONTROL_NAMESPACE, WRAP_NAMESPACE, CLIENT_NAMESPACE)


@dataclass
class _RecordingStore:
    """The real OS store, recording each account a case writes, and lockable like a locked keyring.

    While ``locked`` it refuses as the native backends refuse a locked or
    absent store; it never stands in for the store's own behaviour.
    """

    native: AutomationSecretStore
    written: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])
    locked: bool = False

    @property
    def backend(self) -> NativeSecretBackend:
        return self.native.backend

    def _refuse_when_locked(self) -> None:
        if self.locked:
            raise AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE)

    def read(self, namespace: str, account: str) -> SecretBytes | None:
        self._refuse_when_locked()
        return self.native.read(namespace, account)

    def replace(self, namespace: str, account: str, value: SecretBytes) -> None:
        self._refuse_when_locked()
        self.written.add((namespace, account))
        self.native.replace(namespace, account, value)

    def delete(self, namespace: str, account: str) -> None:
        self._refuse_when_locked()
        self.native.delete(namespace, account)


@dataclass
class _Subject:
    root: Path
    binding: ProfileAccessBinding
    dek: bytes
    native: _RecordingStore
    store: ApiKeyStorePort


def _windows_listing() -> tuple[str, ...]:
    from cadrumo.adapters.persistence.storage.custody.automation_secret_store import WindowsCredentialManager

    return tuple(sorted(name.target for name in WindowsCredentialManager().names(API_KEY_WRAP_NAMESPACE + ":")))


@pytest.fixture
def subject(tmp_path: Path) -> Iterator[_Subject]:
    require_os_credential_store()
    create, decode = profile_authority_contexts()
    world = sealed_profile_world(
        "api key store subject",
        lambda: (
            register_profile_with_credentials(
                label="Api key store test",
                passphrase=_CREDENTIAL_INPUT,
                profile_create_context=create,
                profile_decode_context=decode,
                authority=pinned_operation_for_tests(),
            ).profile_id
        ),
    )
    listing_before = _windows_listing() if sys.platform == "win32" else ()
    native = _RecordingStore(installed_automation_secret_store())
    with copied_profile_world(world, tmp_path, profile_decode_context=decode) as (_, profile_id):
        password = load_committed_profile_password_material(profile_id)
        root = password.capsule_path.parent.parent
        binding = ProfileAccessBinding(
            profile_id=profile_id,
            installation_id=uuid4(),
            os_owner_id="test-os-owner",
            custody_generation=password.envelope.password_generation,
            dek_epoch=UUID(bytes=base64.b64decode(password.envelope.dek_epoch)),
        )
        try:
            yield _Subject(
                root=root,
                binding=binding,
                dek=get_active_master_key(),
                native=native,
                store=ApiKeyCustodyStore(root=root, wrap_store=lambda: native),
            )
        finally:
            reset_test_profile_session()
            native.locked = False
            for namespace, account in sorted(native.written):
                native.native.delete(namespace, account)
                assert native.native.read(namespace, account) is None
    if sys.platform == "win32":
        assert _windows_listing() == listing_before


def _all_eligible() -> AccessScope:
    return AccessScope(
        operations=frozenset(),
        actions=frozenset(),
        disclosures=frozenset(),
        periods=None,
        allow_period_independent=True,
        allow_delegation=False,
        operations_mode=OperationsMode.ALL_ELIGIBLE,
    )


def _metadata(*, expires_at: datetime | None = _CREATED + timedelta(days=30)) -> ApiKeyMetadata:
    return ApiKeyMetadata(label="Outside agent", scope=_all_eligible(), expires_at=expires_at, created_at=_CREATED)


def _issue(subject: _Subject, **metadata: datetime | None) -> IssuedApiKey:
    return subject.store.issue(binding=subject.binding, dek=subject.dek, metadata=_metadata(**metadata))


def _round_trip(subject: _Subject) -> None:
    issued = _issue(subject)
    assert issued.secret.get_secret_value().startswith(API_KEY_PREFIX + b"." + str(issued.key_id).encode() + b".")
    reset_test_profile_session()

    verification = subject.store.verify(issued.secret)
    assert verification.outcome is KeyVerificationOutcome.VERIFIED and verification.secret_matches
    assert verification.key is not None
    assert verification.key.key_id == issued.key_id and verification.key.binding == subject.binding
    assert verification.key.scope.operations_mode is OperationsMode.ALL_ELIGIBLE
    assert verification.key.state is KeyState.USABLE
    with subject.store.unwrap(issued.secret) as dek:
        assert bytes(dek) == subject.dek
    assert not any(dek)

    subject.store.remove(profile_id=subject.binding.profile_id, key_id=issued.key_id)
    assert subject.store.verify(issued.secret).outcome is KeyVerificationOutcome.KEY_ABSENT
    account = f"{store_module.automation_root_digest(subject.root)}/{subject.binding.profile_id}/{issued.key_id}"
    assert subject.native.native.read(API_KEY_WRAP_NAMESPACE, account) is None
    assert subject.store.keys(subject.binding.profile_id) == ()


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows Credential Manager exists only on Windows")
def test_a_key_round_trips_through_the_windows_credential_manager_with_nobody_signed_in(subject: _Subject) -> None:
    assert subject.native.backend is NativeSecretBackend.WINDOWS_CREDENTIAL_MANAGER
    _round_trip(subject)


@pytest.mark.skipif(sys.platform != "linux", reason="the Secret Service store is read only on Linux")
def test_a_key_round_trips_through_the_linux_secret_service_with_nobody_signed_in(subject: _Subject) -> None:
    assert subject.native.backend is NativeSecretBackend.LINUX_DBUS
    _round_trip(subject)


@pytest.mark.skipif(sys.platform != "darwin", reason="the login keychain is read only on macOS")
def test_a_key_round_trips_through_the_macos_login_keychain_with_nobody_signed_in(subject: _Subject) -> None:
    assert subject.native.backend is NativeSecretBackend.MACOS_KEYCHAIN
    _round_trip(subject)


@pytest.mark.skipif(sys.platform != "win32", reason="only the Windows store lists its items")
def test_the_wrap_key_is_held_under_the_new_name_alone(subject: _Subject) -> None:
    before = set(_windows_listing())
    issued = _issue(subject)
    added = set(_windows_listing()) - before
    digest = store_module.automation_root_digest(subject.root)
    assert added == {f"{API_KEY_WRAP_NAMESPACE}:{digest}/{subject.binding.profile_id}/{issued.key_id}"}
    assert not any(target.startswith(old) for target in added for old in _OLD_NAMESPACES)
    assert subject.native.written == {
        (API_KEY_WRAP_NAMESPACE, f"{digest}/{subject.binding.profile_id}/{issued.key_id}")
    }


def test_a_key_of_an_earlier_form_is_refused_by_its_form(subject: _Subject) -> None:
    issued = _issue(subject)
    _, older = generate_api_key()
    current = issued.secret.get_secret_value()
    same_key_older_prefix = SecretBytes(b"cadrumo-api-v1" + current[len(API_KEY_PREFIX) :])
    for presented in (older, same_key_older_prefix, SecretBytes(current + b"A"), SecretBytes(current[:-1] + b"=")):
        assert parse_api_key(presented) is None
        verification = subject.store.verify(presented)
        assert verification.outcome is KeyVerificationOutcome.KEY_ABSENT
        assert verification.key is None and not verification.secret_matches
        with pytest.raises(ApiKeyStoreError) as refused, subject.store.unwrap(presented):
            pass
        assert refused.value.reason is ApiKeyStoreRefusal.KEY_REFUSED


def test_a_wrong_secret_names_the_key_and_lends_nothing(subject: _Subject) -> None:
    issued = _issue(subject)
    raw = issued.secret.get_secret_value()
    wrong = SecretBytes(raw[:-43] + base64.urlsafe_b64encode(bytes(32)).rstrip(b"="))
    verification = subject.store.verify(wrong)
    assert verification.outcome is KeyVerificationOutcome.KEY_MISMATCH and not verification.secret_matches
    assert verification.key is not None and verification.key.key_id == issued.key_id
    with pytest.raises(ApiKeyStoreError) as refused, subject.store.unwrap(wrong):
        pass
    assert refused.value.reason is ApiKeyStoreRefusal.KEY_REFUSED


def test_a_miss_does_the_work_of_a_wrong_secret(subject: _Subject, monkeypatch: pytest.MonkeyPatch) -> None:
    """A key id that names nothing probes, parses, derives and compares as a stored key with a wrong secret does."""
    issued = _issue(subject)
    raw = issued.secret.get_secret_value()
    wrong = SecretBytes(raw[:-43] + base64.urlsafe_b64encode(bytes(32)).rstrip(b"="))
    unknown = SecretBytes(raw.replace(str(issued.key_id).encode(), str(uuid4()).encode()))
    calls: list[str] = []

    def counted[**P, R](name: str, function: Callable[P, R]) -> Callable[P, R]:
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            calls.append(name)
            return function(*args, **kwargs)

        return wrapper

    for name in (
        "read_optional_profile_custody_local_record",
        "_decode_record",
        "api_key_verifier",
        "verifier_matches",
    ):
        monkeypatch.setattr(store_module, name, counted(name, getattr(store_module, name)))

    assert subject.store.verify(wrong).outcome is KeyVerificationOutcome.KEY_MISMATCH
    mismatch = list(calls)
    calls.clear()
    assert subject.store.verify(unknown).outcome is KeyVerificationOutcome.KEY_ABSENT
    assert calls == mismatch
    assert mismatch.count("verifier_matches") == 1


def test_a_locked_store_refuses_the_key_destroys_nothing_and_works_once_readable(subject: _Subject) -> None:
    issued = _issue(subject)
    reset_test_profile_session()
    subject.native.locked = True

    with pytest.raises(ApiKeyStoreError) as refused, subject.store.unwrap(issued.secret):
        pass
    assert refused.value.reason is ApiKeyStoreRefusal.KEY_STORE_UNAVAILABLE
    with pytest.raises(ApiKeyStoreError) as kept:
        subject.store.remove(profile_id=subject.binding.profile_id, key_id=issued.key_id)
    assert kept.value.reason is ApiKeyStoreRefusal.KEY_STORE_UNAVAILABLE
    listed = subject.store.keys(subject.binding.profile_id)
    assert [entry.key.key_id for entry in listed] == [issued.key_id]
    assert listed[0].metadata == _metadata()

    subject.native.locked = False
    with subject.store.unwrap(issued.secret) as dek:
        assert bytes(dek) == subject.dek


def test_no_key_is_added_while_the_store_is_locked(subject: _Subject) -> None:
    subject.native.locked = True
    with pytest.raises(ApiKeyStoreError) as refused:
        _issue(subject)
    assert refused.value.reason is ApiKeyStoreRefusal.KEY_STORE_UNAVAILABLE
    assert subject.store.keys(subject.binding.profile_id) == ()


def test_an_absent_store_is_unavailable_and_not_an_absent_key(subject: _Subject) -> None:
    issued = _issue(subject)

    def absent() -> AutomationSecretStore:
        raise AutomationCustodyError(AutomationCustodyCode.UNSUPPORTED)

    without_store: ApiKeyStorePort = ApiKeyCustodyStore(root=subject.root, wrap_store=absent)
    assert without_store.verify(issued.secret).outcome is KeyVerificationOutcome.VERIFIED
    with pytest.raises(ApiKeyStoreError) as refused, without_store.unwrap(issued.secret):
        pass
    assert refused.value.reason is ApiKeyStoreRefusal.KEY_STORE_UNAVAILABLE
    assert [entry.key.key_id for entry in without_store.keys(subject.binding.profile_id)] == [issued.key_id]
    with subject.store.unwrap(issued.secret) as dek:
        assert bytes(dek) == subject.dek


def test_a_key_without_expiry_and_a_data_key_of_another_profile(subject: _Subject) -> None:
    issued = _issue(subject, expires_at=None)
    verification = subject.store.verify(issued.secret)
    assert verification.key is not None and verification.key.expires_at is None
    with pytest.raises(ApiKeyStoreError) as refused:
        subject.store.issue(binding=subject.binding, dek=bytes(32), metadata=_metadata())
    assert refused.value.reason is ApiKeyStoreRefusal.INVALID
    assert [entry.key.key_id for entry in subject.store.keys(subject.binding.profile_id)] == [issued.key_id]


def test_one_key_is_read_alone_as_the_listing_shows_it_and_not_under_another_profile(subject: _Subject) -> None:
    first, second = _issue(subject), _issue(subject)
    profile_id = subject.binding.profile_id
    listed = {entry.key.key_id: entry for entry in subject.store.keys(profile_id)}
    assert set(listed) == {first.key_id, second.key_id}
    assert subject.store.key(profile_id, first.key_id) == listed[first.key_id]
    assert subject.store.key(profile_id, second.key_id) == listed[second.key_id]
    assert subject.store.key(profile_id, uuid4()) is None
    assert subject.store.key(uuid4(), first.key_id) is None
    subject.store.remove(profile_id=profile_id, key_id=first.key_id)
    assert subject.store.key(profile_id, first.key_id) is None
    assert subject.store.key(profile_id, second.key_id) == listed[second.key_id]
    subject.store.remove(profile_id=profile_id, key_id=second.key_id)


def test_the_signed_in_person_reads_the_key_again_with_the_profile_data_key(subject: _Subject) -> None:
    issued = _issue(subject)
    revealed = subject.store.reveal(profile_id=subject.binding.profile_id, key_id=issued.key_id, dek=subject.dek)
    assert revealed.get_secret_value() == issued.secret.get_secret_value()
    with pytest.raises(ApiKeyStoreError) as refused:
        subject.store.reveal(profile_id=subject.binding.profile_id, key_id=issued.key_id, dek=bytes(32))
    assert refused.value.reason is ApiKeyStoreRefusal.INVALID
    with pytest.raises(ApiKeyStoreError) as absent:
        subject.store.reveal(profile_id=subject.binding.profile_id, key_id=uuid4(), dek=subject.dek)
    assert absent.value.reason is ApiKeyStoreRefusal.KEY_REFUSED


def test_no_record_holds_or_shows_the_key_in_the_clear(subject: _Subject) -> None:
    issued = _issue(subject)
    secret = issued.secret.get_secret_value()
    encoded_secret = secret.rsplit(b".", 1)[1]
    directory = profile_custody_path(subject.binding.profile_id, StorageCategory.PROFILE_API_KEYS, root=subject.root)
    written = b"".join(path.read_bytes() for path in directory.iterdir())
    assert written and encoded_secret not in written
    stored = json.loads(written)
    shown = "".join(
        (
            repr(issued),
            str(issued),
            repr(subject.store.verify(issued.secret)),
            repr(subject.store.keys(subject.binding.profile_id)),
        )
    )
    assert encoded_secret.decode() not in shown
    assert not any(stored[name] in shown for name in ("verifier", "recoverable_copy", "wrapped_dek"))


def test_the_deletion_inventory_counts_a_key_and_the_backup_archive_carries_none_of_it(subject: _Subject) -> None:
    issued = _issue(subject)
    profile_id = subject.binding.profile_id
    inventory = inventory_committed_profile_custody_capsule(profile_id, root=subject.root)
    record_name = f"{issued.key_id}.json"
    assert any(entry.relative_path.endswith(record_name) for entry in inventory.digest_entries)

    archive = subject.root.parent / "backup.cadrumo-bucket.tar.gz"
    export_profile_capsule_archive(profile_id=profile_id, target=archive, root=subject.root)
    record = profile_custody_path(profile_id, StorageCategory.PROFILE_API_KEYS, root=subject.root) / record_name
    stored = json.loads(record.read_bytes())
    expanded = gzip.decompress(archive.read_bytes())
    assert record_name.encode() not in expanded
    for name in ("verifier", "recoverable_copy", "wrapped_dek"):
        assert stored[name].encode() not in expanded


@dataclass
class _Recorder:
    """The supervisor's events, cancellation scope and operand store as the key acts use them."""

    effects: list[OperationEffect] = field(default_factory=list[OperationEffect])
    results: list[BaseModel] = field(default_factory=list[BaseModel])

    async def phase(self, phase_code: str) -> None:
        del phase_code

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)

    @asynccontextmanager
    async def irreversible_section(self) -> AsyncGenerator[None]:
        yield

    async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
        del written_at
        self.results.append(operand)
        return str(len(self.results))


def test_the_persons_key_acts_hand_the_key_only_to_the_secret_reply(subject: _Subject) -> None:
    profile_id = subject.binding.profile_id
    session_id = uuid4()
    replies = OperationSecretReplies()

    @contextmanager
    def lend(identity: OperationIdentity, requested: UUID) -> Generator[ProfileDataKeyLoan]:
        del identity
        assert requested == profile_id
        yield ProfileDataKeyLoan(binding=subject.binding, dek=subject.dek)

    def open_reply(identity: OperationIdentity) -> Callable[[bytearray], None]:
        return lambda payload: replies.deposit(identity.operation_id, session_id, payload)

    executor = ApiKeyAdministrationExecutor(store=subject.store, data_key=lend, secret_reply=open_reply)

    def run(definition_id: str, payload: BaseModel) -> tuple[_Recorder, bytearray | None]:
        subject_ref = profile_operation_subject(str(profile_id))
        identity = OperationIdentity(
            operation_id=new_operation_id(), definition_id=definition_id, subject_ref=subject_ref
        )
        recorder = _Recorder()
        context = SimpleNamespace(identity=identity, events=recorder, operands=recorder, cancellation=recorder)
        request = OperationRequest[BaseModel](definition_id=definition_id, subject_ref=subject_ref, payload=payload)
        asyncio.run(executor.execute(request, cast(OperationExecutorContext, context)))
        return recorder, replies.take(identity.operation_id, session_id)

    added, add_reply = run(API_KEY_ADD_DEFINITION_ID, ApiKeyAddRequest(profile_id=profile_id, label="Outside agent"))
    assert add_reply is not None
    sent = json.loads(add_reply)
    key = SecretBytes(sent["key"].encode())
    result = added.results[-1]
    assert isinstance(result, ApiKeyAddResult) and added.effects[-1] is OperationEffect.UPDATED
    assert sent["kind"] == "api_key" and sent["key_id"] == str(result.key.key_id)
    assert result.key.all_eligible and result.key.expires_at == result.key.created_at + timedelta(days=30)
    assert sent["key"] not in result.model_dump_json() + repr(result)
    assert subject.store.verify(key).outcome is KeyVerificationOutcome.VERIFIED

    claude_code = json.loads(sent["configurations"]["claude_code"])["mcpServers"]["cadrumo"]
    assert claude_code["url"] == "http://127.0.0.1:23745/mcp"
    assert claude_code["headers"] == {"Authorization": f"Bearer {sent['key']}"}

    _, display_reply = run(
        API_KEY_DISPLAY_DEFINITION_ID,
        ApiKeyDisplayRequest(profile_id=profile_id, key_id=result.key.key_id, address="192.0.2.7"),
    )
    assert display_reply is not None
    displayed = json.loads(display_reply)
    assert {name: displayed[name] for name in ("key", "key_id", "kind")} == {
        name: sent[name] for name in ("key", "key_id", "kind")
    }
    assert json.loads(displayed["configurations"]["cursor"])["mcpServers"]["cadrumo"]["url"] == (
        "http://192.0.2.7:23745/mcp"
    )

    listed, _ = run(API_KEY_LIST_DEFINITION_ID, ApiKeyProfileRequest(profile_id=profile_id))
    assert listed.results[-1] == ApiKeyListResult(profile_id=profile_id, keys=(result.key,))

    removed, remove_reply = run(
        API_KEY_REMOVE_DEFINITION_ID, ApiKeyRequest(profile_id=profile_id, key_id=result.key.key_id)
    )
    assert remove_reply is None
    assert removed.results[-1] == ApiKeyRemoveResult(profile_id=profile_id, key_id=result.key.key_id, removed=True)
    assert subject.store.verify(key).outcome is KeyVerificationOutcome.KEY_ABSENT
