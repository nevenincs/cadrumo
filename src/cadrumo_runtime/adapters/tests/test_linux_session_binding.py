"""The shared Linux session binding rule and the native facts the runtime feeds it."""

from __future__ import annotations

import ctypes
import errno
import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest

from cadrumo_client.contracts.contracts import RefusalCode, RefusalError

from .. import linux_logind_bus, linux_logind_native
from ..linux_login_models import SessionRecord, SessionReference
from ..linux_session_binding import (
    Binding,
    BindingFacts,
    BindingRefusal,
    BindingVia,
    ScopeKind,
    SessionBindingRefusedError,
    SessionFacts,
    bind_session,
)

pytestmark = [pytest.mark.hex_outbound_adapter]

_BOOT = UUID("11111111-1111-4111-8111-111111111111")
# The manager decides on the same facts with the same rule; both suites run this table.
_CASES = Path(__file__).resolve().parents[4] / "native" / "manager" / "src" / "session_binding_cases.json"


def _facts(document: dict[str, object]) -> BindingFacts:
    scope = cast(dict[str, str], document["scope"])
    sessions = cast(list[dict[str, object]] | None, document["sessions"])
    return BindingFacts(
        expected_uid=cast(int, document["expected_uid"]),
        owner_uid=cast(int, document["owner_uid"]),
        scope=ScopeKind(scope["kind"]),
        scope_session=scope.get("session"),
        system_unit=cast(str | None, document["system_unit"]),
        user_unit=cast(str | None, document["user_unit"]),
        sessions=None
        if sessions is None
        else tuple(
            SessionFacts(
                cast(str, row["id"]),
                cast(int, row["uid"]),
                cast(str, row["class"]),
                cast(str, row["type"]),
                cast(bool, row["remote"]),
                cast(str, row["state"]),
            )
            for row in sessions
        ),
        boot_before=cast(str, document["boot_before"]),
        boot_after=cast(str, document["boot_after"]),
    )


def _shared_cases() -> list[dict[str, object]]:
    return cast(list[dict[str, object]], json.loads(_CASES.read_text(encoding="utf-8")))


@pytest.mark.unit
@pytest.mark.parametrize("case", _shared_cases(), ids=lambda case: cast(str, case["name"]))
def test_every_shared_case_reaches_the_binding_the_manager_reaches(case: dict[str, object]) -> None:
    facts = _facts(cast(dict[str, object], case["facts"]))
    expected = cast(dict[str, object], case["expected"])
    if "bound" in expected:
        bound = cast(dict[str, str], expected["bound"])
        assert bind_session(facts) == Binding(bound["session"], BindingVia(bound["via"]))
    else:
        with pytest.raises(SessionBindingRefusedError) as refused:
            bind_session(facts)
        assert refused.value.reason is BindingRefusal(expected["refused"])


@pytest.mark.unit
def test_the_shared_table_covers_every_refusal_and_both_ways_of_binding() -> None:
    reached = {
        str(cast(dict[str, object], case["expected"]).get("refused"))
        for case in _shared_cases()
        if "refused" in cast(dict[str, object], case["expected"])
    }
    assert reached == {reason.value for reason in BindingRefusal}
    vias = {
        cast(dict[str, str], cast(dict[str, object], case["expected"])["bound"])["via"]
        for case in _shared_cases()
        if "bound" in cast(dict[str, object], case["expected"])
    }
    assert vias == {via.value for via in BindingVia}


class _PidfdLibrary:
    """Native pidfd queries of one process: its owner, session scope and units."""

    def __init__(self, *, owner: int = 1000, session: int | bytes = -errno.ENODATA) -> None:
        self.owner = owner
        self.session = session
        self.units: dict[str, int | bytes] = {
            "sd_pidfd_get_unit": b"user@1000.service",
            "sd_pidfd_get_user_unit": b"app-gnome-cadrumo-4242.scope",
        }
        self.buffers: list[ctypes.Array[ctypes.c_char]] = []
        self.freed: list[int] = []

    def _text(self, value: int | bytes, output: object) -> int:
        if isinstance(value, int):
            return value
        buffer = ctypes.create_string_buffer(value)
        self.buffers.append(buffer)
        ctypes.cast(cast(ctypes.c_void_p, output), ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(buffer)
        return 0

    def sd_pidfd_get_owner_uid(self, _descriptor: int, output: object) -> int:
        ctypes.cast(cast(ctypes.c_void_p, output), ctypes.POINTER(ctypes.c_uint32))[0] = self.owner
        return 0

    def sd_pidfd_get_session(self, _descriptor: int, output: object) -> int:
        return self._text(self.session, output)

    def sd_pidfd_get_unit(self, _descriptor: int, output: object) -> int:
        return self._text(self.units["sd_pidfd_get_unit"], output)

    def sd_pidfd_get_user_unit(self, _descriptor: int, output: object) -> int:
        return self._text(self.units["sd_pidfd_get_user_unit"], output)

    def free(self, pointer: ctypes.c_void_p) -> None:
        assert pointer.value is not None
        self.freed.append(pointer.value)


def _record(session_id: str, *, uid: int = 1000, kind: str = "wayland", state: str = "active") -> SessionRecord:
    return SessionRecord(session_id, uid, 500_000, "user", kind, state, False, False)


class _Inventory:
    """A fake logind inventory reached through the system bus port the runtime uses."""

    def __init__(self, records: list[SessionRecord]) -> None:
        self.records = {record.session_id: record for record in records}
        self.root_owned = True
        self.listings = 0
        self.change_between_listings = False

    def __call__(self, _library: object) -> _Inventory:
        return self

    def __enter__(self) -> _Inventory:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def login_owner(self) -> bytes:
        return b":1.7"

    @contextmanager
    def call(self, *_: object) -> Generator[ctypes.c_void_p]:
        yield ctypes.c_void_p(1)

    def read_integer(self, _reply: object, kind: bytes) -> int:
        assert kind == b"u"
        return 0 if self.root_owned else 1000

    def require_end(self, _reply: object) -> None:
        pass

    def sessions(self, _owner: bytes) -> tuple[SessionReference, ...]:
        self.listings += 1
        rows = [
            SessionReference(
                record.session_id, record.uid, f"/org/freedesktop/login1/session/{record.session_id}".encode()
            )
            for record in self.records.values()
        ]
        if self.change_between_listings and self.listings > 1:
            rows = rows[:-1]
        return tuple(rows)

    def session_record(self, _owner: bytes, session_id: str, *, expected_path: bytes) -> SessionRecord:
        assert expected_path.endswith(session_id.encode())
        return self.records[session_id]

    def remaining_usec(self) -> int:
        return 1_000_000


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linux_logind_native, "boot_id", lambda: _BOOT)
    monkeypatch.setattr(linux_logind_native, "ensure_pidfd_alive", lambda _: None)
    monkeypatch.setattr(linux_logind_native, "posix_owner_uid", lambda: 1000)


def _native(library: _PidfdLibrary) -> linux_logind_native.NativeLogin:
    native = linux_logind_native.NativeLogin.__new__(linux_logind_native.NativeLogin)
    native.library = cast(ctypes.CDLL, library)
    native.libc = cast(ctypes.CDLL, library)
    return native


@pytest.mark.unit
@pytest.mark.usefixtures("held")
def test_a_user_manager_process_binds_to_the_single_active_graphical_login(monkeypatch: pytest.MonkeyPatch) -> None:
    inventory = _Inventory([_record("2"), _record("3", kind="tty"), _record("8", uid=1001)])
    monkeypatch.setattr(linux_logind_bus, "SessionBus", inventory)
    library = _PidfdLibrary()
    assert _native(library).peer_session(17) == ("2", 1000)
    # Every allocated text is released exactly once.
    assert sorted(library.freed) == sorted(ctypes.addressof(buffer) for buffer in library.buffers)


@pytest.mark.unit
@pytest.mark.usefixtures("held")
def test_a_session_scope_keeps_its_session_without_reading_the_inventory(monkeypatch: pytest.MonkeyPatch) -> None:
    inventory = _Inventory([_record("2"), _record("9")])
    monkeypatch.setattr(linux_logind_bus, "SessionBus", inventory)
    assert _native(_PidfdLibrary(session=b"c7")).peer_session(17) == ("c7", 1000)
    assert inventory.listings == 0


@pytest.mark.unit
@pytest.mark.usefixtures("held")
@pytest.mark.parametrize(
    ("records", "change", "reason"),
    [
        ([], None, BindingRefusal.NO_GRAPHICAL_SESSION),
        ([_record("3", kind="tty")], None, BindingRefusal.NO_GRAPHICAL_SESSION),
        ([_record("2"), _record("9", state="online")], None, BindingRefusal.SEVERAL_GRAPHICAL_SESSIONS),
        ([_record("2", state="online")], None, BindingRefusal.GRAPHICAL_SESSION_INACTIVE),
        ([_record("2")], "system_unit", BindingRefusal.OUTSIDE_USER_MANAGER),
        ([_record("2")], "user_unit", BindingRefusal.OUTSIDE_USER_MANAGER),
        ([_record("2")], "not_root", BindingRefusal.LOOKUP_FAILED),
        ([_record("2"), _record("9", kind="tty")], "listing_changed", BindingRefusal.LOOKUP_FAILED),
        ([_record("2")], "lookup_failed", BindingRefusal.LOOKUP_FAILED),
    ],
)
def test_an_ambiguous_or_foreign_binding_is_refused_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, records: list[SessionRecord], change: str | None, reason: BindingRefusal
) -> None:
    inventory = _Inventory(records)
    monkeypatch.setattr(linux_logind_bus, "SessionBus", inventory)
    library = _PidfdLibrary()
    if change == "system_unit":
        library.units["sd_pidfd_get_unit"] = b"cron.service"
    elif change == "user_unit":
        library.units["sd_pidfd_get_user_unit"] = -errno.ENODATA
    elif change == "not_root":
        inventory.root_owned = False
    elif change == "listing_changed":
        inventory.change_between_listings = True
    elif change == "lookup_failed":
        library.session = -errno.EIO
    with pytest.raises(RefusalError) as refused:
        _native(library).peer_session(17)
    assert refused.value.reason is RefusalCode.UNAVAILABLE
    assert refused.value.check == f"linux_session_{reason.value}"


@pytest.mark.unit
@pytest.mark.usefixtures("held")
def test_a_process_of_another_account_is_untrusted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linux_logind_bus, "SessionBus", _Inventory([_record("2", uid=1001)]))
    library = _PidfdLibrary(owner=1001)
    library.units["sd_pidfd_get_unit"] = b"user@1001.service"
    with pytest.raises(RefusalError) as refused:
        _native(library).peer_session(17)
    assert refused.value.reason is RefusalCode.PEER_UNTRUSTED
    assert refused.value.check == "linux_session_owner_mismatch"


@pytest.mark.unit
@pytest.mark.usefixtures("held")
def test_a_reboot_between_the_reads_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linux_logind_bus, "SessionBus", _Inventory([_record("2")]))
    boots = iter([_BOOT, UUID("22222222-2222-4222-8222-222222222222")])
    monkeypatch.setattr(linux_logind_native, "boot_id", lambda: next(boots))
    with pytest.raises(RefusalError) as refused:
        _native(_PidfdLibrary()).peer_session(17)
    assert refused.value.check == "linux_session_boot_changed"


@pytest.mark.unit
@pytest.mark.usefixtures("held")
def test_no_environment_value_takes_part_in_the_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linux_logind_bus, "SessionBus", _Inventory([_record("2"), _record("9")]))
    monkeypatch.setenv("XDG_SESSION_ID", "2")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    with pytest.raises(RefusalError) as refused:
        _native(_PidfdLibrary()).peer_session(17)
    assert refused.value.check == "linux_session_several_graphical_sessions"
