"""Calls of one key take turns on its one runtime connection; none waits for another call's wait.

A real runtime serves a marked development root and the stand-in starts the
real door as the desktop does. While an ``execute`` waits for a slow write to
settle, a status read and a ledger page of the same key are answered. Writes
that exclude each other on their subject keep the order they were made in, so
each settles with its own result instead of being refused as busy, and two
calls under one idempotency key name one operation. Two reviewed edits of the
same movements made at once write once: the other is told its movements
changed. A secret that does not match, presented beside a waiting call, is
refused without costing that call its answer or its running operation its
authority. A removed key is refused on every later request, and switching the
door off under a waiting call releases the key's session for the next door.
"""

from __future__ import annotations

import asyncio
import base64
import secrets
from collections.abc import Generator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from cadrumo.core.time.clock import now
from dev.mcp_eval.door_ladder.door_client import (
    LEGACY_ERA,
    DoorSession,
    PlainAnswer,
    bearer,
    door_session,
    plain_post,
)
from dev.mcp_eval.door_ladder.harness import DesktopStandIn, development_runtime

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_STATE_SECONDS: Final = 30.0
_REFUSED: Final = PlainAnswer(401, b"")
_WAIT: Final = 5
# Enough rows that the import is still running when the calls beside it have been answered.
_SLOW_ROWS: Final = 3000
# A settlement slower than one wait is asked for again this many times before a test gives up on it.
_COMPLETION_CALLS: Final = 24


@dataclass(frozen=True, slots=True)
class _Door:
    stand_in: DesktopStandIn
    url: str
    profile: str

    def key(self, label: str) -> str:
        return self.stand_in.add_key(self.profile, label=label).decode("ascii")


@pytest.fixture(scope="module")
def door(tmp_path_factory: pytest.TempPathFactory) -> Generator[_Door]:
    with development_runtime(tmp_path_factory.mktemp("door")) as runtime:
        stand_in = DesktopStandIn(runtime)
        try:
            started = stand_in.spawn_door()
            stand_in.register_door(started)
            stand_in.set_switch(on=True)
            stand_in.door.await_state("state", "listening", seconds=_STATE_SECONDS)
            yield _Door(stand_in, started.url, runtime.profiles[0].name)
        finally:
            stand_in.close()


def _statement(path: Path, tag: str, rows: int, *, days_ago: int = 1) -> Path:
    newest = now().date()
    lines = ["Date,Description,Amount"]
    for row in range(rows):
        booked = newest - timedelta(days=days_ago + row % 300)
        lines.append(f"{booked.isoformat()},SINTETICO {tag} {row},-{10 + row % 400}.{row % 100:02d}")
    with open(path, "w", encoding="utf-8", newline="") as out:
        out.write("\n".join(lines) + "\n")
    return path


def _import(path: Path, **members: object) -> dict[str, object]:
    return {
        "definition_id": "ledger.import",
        "payload": {"files": [str(path)], "provider": "csv"},
        "wait_seconds": _WAIT,
        **members,
    }


_PAGE: Final[dict[str, object]] = {"definition_id": "ledger.list", "payload": {"limit": 5}, "wait_seconds": _WAIT}


def _settled(answer: dict[str, Any]) -> dict[str, Any]:
    """The result document's projection of an ``execute`` whose operation settled within its wait."""
    completion = answer.get("completion")
    assert isinstance(completion, dict) and completion.get("outcome") == "reply", answer
    document = completion["document"]
    assert isinstance(document, dict) and document.get("outcome") == "success", answer
    projection = document["projection"]
    assert isinstance(projection, dict), answer
    return projection


def _wrong_secret(key: str) -> str:
    prefix, key_id, _ = key.split(".")
    return f"{prefix}.{key_id}.{base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b'=').decode('ascii')}"


async def _lifecycle(session: DoorSession, operation_id: str) -> str | None:
    """Where the operation stands as one observation shows it, or ``None`` where it is not shown."""
    seen = await session.call(
        "observe", {"observation": {"operation_id": operation_id, "after_cursor": 0, "page_limit": 1}}
    )
    reply = seen.content.get("reply")
    if not isinstance(reply, dict) or "observation" not in reply:
        return None
    return str(reply["observation"]["projection"]["lifecycle"])


async def _waited_write(session: DoorSession, call: dict[str, object]) -> tuple[str, asyncio.Task[dict[str, Any]]]:
    """Return a write's operation and the ``execute`` that started it and is waiting for it to settle.

    The operation is created without being started, so only the waiting call
    starts it: once an observation shows it has left ``created``, that call has
    been served its first turn and is in its wait.
    """
    created = (await session.call("execute", call | {"start": False})).content
    assert created["outcome"] == "submitted", created
    operation_id = str(created["receipt"]["operation_id"])

    async def run() -> dict[str, Any]:
        return (await session.call("execute", call)).content

    waiting = asyncio.create_task(run())
    while await _lifecycle(session, operation_id) in {None, "created"}:
        assert not waiting.done(), waiting.result()
    return operation_id, waiting


async def _completed(session: DoorSession, call: dict[str, object], answer: dict[str, Any]) -> dict[str, Any]:
    """The result of the operation ``answer`` names, asked for again under its key until it has settled."""
    for _ in range(_COMPLETION_CALLS):
        if answer.get("completion", {}).get("outcome") == "reply":
            break
        answer = (await session.call("execute", call)).content
    return _settled(answer)


def test_reads_of_a_key_are_answered_while_its_write_is_waited_for(door: _Door, tmp_path: Path) -> None:
    key = door.key("turns-read")
    slow = _statement(tmp_path / "slow.csv", "lento", _SLOW_ROWS)
    call = _import(slow, idempotency_key="turns-read-0001")

    async def scenario() -> None:
        async with door_session(door.url, key, LEGACY_ERA) as writer, door_session(door.url, key, LEGACY_ERA) as reader:
            operation_id, writing = await _waited_write(writer, call)
            status = await reader.call("status", {})
            standing = await _lifecycle(reader, operation_id)
            # Both were answered inside the write's wait, not after it: its call is still waited for.
            assert not writing.done()
            assert status.content["authenticated"] is True, status.content
            assert standing not in {None, "created", "terminal"}
            # Whether the ledger's page is read beside the write or after it is the profile worker's to decide.
            page = await reader.call("execute", _PAGE)
            assert "items" in _settled(page.content)
            written = await writing
            assert written["outcome"] == "submitted", written
            assert written["receipt"]["operation_id"] == operation_id != page.content["receipt"]["operation_id"]
            assert (await _completed(writer, call, written))["rows"] == _SLOW_ROWS

    asyncio.run(scenario())


def test_writes_for_one_subject_keep_their_order_and_their_own_results(door: _Door, tmp_path: Path) -> None:
    key = door.key("turns-order")
    sizes = (7, 11, 13)
    files = [_statement(tmp_path / f"orden-{rows}.csv", f"orden{rows}", rows) for rows in sizes]

    calls = [_import(path, idempotency_key=f"turns-order-{rows:04d}") for path, rows in zip(files, sizes, strict=True)]

    async def scenario() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        async with (
            door_session(door.url, key, LEGACY_ERA) as first,
            door_session(door.url, key, LEGACY_ERA) as second,
            door_session(door.url, key, LEGACY_ERA) as third,
        ):
            sessions = (first, second, third)
            made = await asyncio.gather(
                *(session.call("execute", call) for session, call in zip(sessions, calls, strict=True))
            )
            answers = [answer.content for answer in made]
            results = [
                await _completed(session, call, answer)
                for session, call, answer in zip(sessions, calls, answers, strict=True)
            ]
            return answers, results

    answers, results = asyncio.run(scenario())
    # None was refused as busy, and each answer is its own file's result under its own operation.
    assert [answer["outcome"] for answer in answers] == ["submitted"] * len(sizes), answers
    assert [result["rows"] for result in results] == list(sizes)
    assert len({answer["receipt"]["operation_id"] for answer in answers}) == len(sizes)


def test_calls_under_one_idempotency_key_name_one_operation(door: _Door, tmp_path: Path) -> None:
    key = door.key("turns-replay")
    once = _statement(tmp_path / "una-vez.csv", "unavez", 9)

    async def scenario() -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        async with door_session(door.url, key, LEGACY_ERA) as first, door_session(door.url, key, LEGACY_ERA) as second:
            call = _import(once, idempotency_key="turns-replay-0001")
            made = await asyncio.gather(first.call("execute", call), second.call("execute", call))
            answers = [answer.content for answer in made]
            results = [await _completed(first, call, answer) for answer in answers]
            return answers, results, await _imported(first, _import(once, idempotency_key="turns-replay-0002"))

    answers, results, again = asyncio.run(scenario())
    assert len({answer["receipt"]["operation_id"] for answer in answers}) == 1
    assert sorted("replayed" in answer for answer in answers) == [False, True]
    assert [result["imported"] for result in results] == [9, 9]
    # The file went in once: a later import of it finds every row already there.
    assert again["imported"] == 0


async def _imported(session: DoorSession, call: dict[str, object]) -> dict[str, Any]:
    """Import under the call's key and return the import's result once it has settled."""
    return await _completed(session, call, (await session.call("execute", call)).content)


async def _waiting_call(
    door: _Door, key: str, call: dict[str, object], waited: asyncio.Event
) -> dict[str, Any] | BaseException:
    """Make a write on a session of its own, set ``waited`` once its call waits, and return how the call ended."""
    try:
        async with door_session(door.url, key, LEGACY_ERA) as writer:
            _, writing = await _waited_write(writer, call)
            waited.set()
            return await writing
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
        return error
    finally:
        waited.set()


async def _movements(session: DoorSession, tag: str, count: int) -> list[dict[str, Any]]:
    """The ``count`` oldest movements of the ledger, which are the ones imported under ``tag``."""
    page = await session.call(
        "execute",
        {
            "definition_id": "ledger.list",
            "payload": {"limit": count, "sort_by": "date", "sort_order": "asc"},
            "wait_seconds": _WAIT,
        },
    )
    movements = [item["transaction"] for item in _settled(page.content)["items"]]
    assert all(f" {tag} " in movement["description"] for movement in movements), movements
    return sorted(movements, key=lambda movement: movement["description"])


async def _reviewed_notes(session: DoorSession, movements: list[dict[str, Any]], notes: str) -> dict[str, object]:
    """Preview writing ``notes`` on ``movements`` and return the edit that applies the plan reviewed."""
    rows = [
        {
            "transaction_id": movement["transaction_id"],
            "expected_modified_at": movement["modified_at"],
            "properties": {"fields": ["notes"], "notes": notes},
        }
        for movement in movements
    ]
    preview = await session.call(
        "execute", {"definition_id": "ledger.update.batch.preview", "payload": {"rows": rows}, "wait_seconds": _WAIT}
    )
    return {
        "definition_id": "ledger.update.batch",
        "payload": {"rows": rows, "reviewed_plan_digest": _settled(preview.content)["plan_digest"]},
        "wait_seconds": _WAIT,
    }


def test_one_reviewed_edit_called_twice_under_one_idempotency_key_writes_once(door: _Door, tmp_path: Path) -> None:
    key = door.key("turns-edit-replay")
    # Older than every other movement of the module's ledger, so the oldest page is this file.
    seeded = _statement(tmp_path / "edicion.csv", "edicion", 3, days_ago=400)

    async def scenario() -> tuple[list[dict[str, Any]], ...]:
        async with door_session(door.url, key, LEGACY_ERA) as first, door_session(door.url, key, LEGACY_ERA) as second:
            assert (await _imported(first, _import(seeded, idempotency_key="turns-edit-0000")))["imported"] == 3
            before = await _movements(first, "edicion", 3)
            edit = await _reviewed_notes(first, before, "nota sintetica") | {"idempotency_key": "turns-edit-0001"}
            made = await asyncio.gather(first.call("execute", edit), second.call("execute", edit))
            answers = [answer.content for answer in made]
            written = [await _completed(first, edit, answer) for answer in answers]
            return before, answers, written, await _movements(second, "edicion", 3)

    before, answers, written, after = asyncio.run(scenario())
    assert len({answer["receipt"]["operation_id"] for answer in answers}) == 1
    assert sorted("replayed" in answer for answer in answers) == [False, True]
    # Both callers read the one write's result: a second write would have found the movements changed.
    assert [result["outcome"] for result in written] == ["applied", "applied"]
    assert written[0] == written[1]
    assert written[0]["counts"] == {"applied": 3, "unchanged": 0, "refused": 0, "conflict": 0}
    stamps = {row["transaction_id"]: row["modified_at"] for row in written[0]["rows"]}
    assert stamps == {movement["transaction_id"]: movement["modified_at"] for movement in after}
    assert all(stamps[movement["transaction_id"]] != movement["modified_at"] for movement in before)


def test_of_two_reviewed_edits_that_share_a_movement_one_writes_and_the_other_is_told(
    door: _Door, tmp_path: Path
) -> None:
    key = door.key("turns-edit-overlap")
    seeded = _statement(tmp_path / "solape.csv", "solape", 3, days_ago=800)

    async def scenario() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, object]], list[Any]]:
        async with door_session(door.url, key, LEGACY_ERA) as first, door_session(door.url, key, LEGACY_ERA) as second:
            assert (await _imported(first, _import(seeded, idempotency_key="turns-overlap-0000")))["imported"] == 3
            before = await _movements(first, "solape", 3)
            edits = [
                await _reviewed_notes(first, before[:2], "nota primera") | {"idempotency_key": "turns-overlap-0001"},
                await _reviewed_notes(second, before[1:], "nota segunda") | {"idempotency_key": "turns-overlap-0002"},
            ]
            made = await asyncio.gather(first.call("execute", edits[0]), second.call("execute", edits[1]))
            answers = [answer.content for answer in made]
            results = [await _completed(first, edit, answer) for edit, answer in zip(edits, answers, strict=True)]
            return answers, results, edits, await _movements(first, "solape", 3)

    answers, results, edits, after = asyncio.run(scenario())
    assert len({answer["receipt"]["operation_id"] for answer in answers}) == 2
    assert sorted(result["outcome"] for result in results) == ["applied", "plan_changed"]
    notes = {movement["transaction_id"]: movement["notes"] for movement in after}
    shared = after[1]["transaction_id"]
    for result, edit in zip(results, edits, strict=True):
        payload = edit["payload"]
        assert isinstance(payload, dict)
        asked = [row["transaction_id"] for row in payload["rows"]]
        # Each caller's answer speaks of the movements it sent, in its order.
        assert [row["transaction_id"] for row in result["rows"]] == asked
        wanted = payload["rows"][0]["properties"]["notes"]
        if result["outcome"] == "applied":
            assert result["counts"] == {"applied": 2, "unchanged": 0, "refused": 0, "conflict": 0}
            assert [notes[movement] for movement in asked] == [wanted, wanted]
        else:
            # The movement the other edit wrote is named as changed since seen; nothing of this edit is written.
            outcomes = {row["transaction_id"]: (row["outcome"], row["cause"]) for row in result["rows"]}
            assert outcomes[shared] == ("conflict", "changed_since_seen")
            assert result["counts"]["conflict"] == 1 and result["bucket_event_ids"] == []
            assert wanted not in notes.values()


def test_wrong_secrets_beside_a_running_operation_never_cost_it_its_authority(door: _Door, tmp_path: Path) -> None:
    key = door.key("turns-hammer")
    slow = _statement(tmp_path / "martillo.csv", "martillo", _SLOW_ROWS)
    call = _import(slow, idempotency_key="turns-hammer-0001")

    async def scenario() -> dict[str, Any]:
        async with door_session(door.url, key, LEGACY_ERA) as writer:
            _, writing = await _waited_write(writer, call)
            for _ in range(6):
                refused = await asyncio.gather(
                    *(plain_post(door.url, headers=bearer(_wrong_secret(key))) for _ in range(4))
                )
                assert refused == [_REFUSED] * 4
                # Each was presented while the call that started the operation was still being served.
                assert not writing.done()
            return await _completed(writer, call, await writing)

    # The runtime rechecks a running operation's authority: one refused as key_inactive would not end in success.
    assert asyncio.run(scenario())["rows"] == _SLOW_ROWS


def test_a_wrong_secret_beside_a_waiting_call_costs_that_call_nothing(door: _Door, tmp_path: Path) -> None:
    key = door.key("turns-secret")
    slow = _statement(tmp_path / "secreto.csv", "secreto", _SLOW_ROWS)
    call = _import(slow, idempotency_key="turns-secret-0001")

    async def scenario() -> None:
        async with door_session(door.url, key, LEGACY_ERA) as writer, door_session(door.url, key, LEGACY_ERA) as reader:
            _, writing = await _waited_write(writer, call)
            refused = await asyncio.gather(
                *(plain_post(door.url, headers=bearer(_wrong_secret(key))) for _ in range(3))
            )
            assert refused == [_REFUSED] * 3
            # A credential act is the person's own: beside the waiting call too, nothing is submitted for it.
            denied = await reader.call("execute", {"definition_id": "auth.credential.save", "payload": {}})
            assert denied.content["outcome"] == "refused" and "receipt" not in denied.content, denied.content
            assert not writing.done()
            assert "items" in _settled((await reader.call("execute", _PAGE)).content)
            written = await writing
            assert written["outcome"] == "submitted", written
            # What the call read of its operation was not refused, and the operation ends as it would have alone.
            assert written.get("completion", {}).get("outcome", "reply") == "reply", written
            assert (await _completed(writer, call, written))["rows"] == _SLOW_ROWS

    asyncio.run(scenario())


def test_a_removed_key_is_refused_on_every_later_request(door: _Door, tmp_path: Path) -> None:
    key = door.key("turns-removed")
    slow = _statement(tmp_path / "retirada.csv", "retirada", _SLOW_ROWS)

    async def scenario() -> None:
        async with door_session(door.url, key, LEGACY_ERA) as reader:
            assert "items" in _settled((await reader.call("execute", _PAGE)).content)
        waited = asyncio.Event()
        writing = asyncio.create_task(
            _waiting_call(door, key, _import(slow, idempotency_key="turns-removed-0001"), waited)
        )
        await waited.wait()
        await asyncio.to_thread(door.stand_in.remove_key, door.profile, label="turns-removed")
        # The removal can take as long as the import does: a call answered before it read its result under a live key.
        answered_first = writing.done()
        refused = await asyncio.gather(*(plain_post(door.url, headers=bearer(key)) for _ in range(4)))
        assert refused == [_REFUSED] * 4
        answered = await writing
        # The call that was waiting ends with its stream, or keeps its receipt without a result read under the key.
        if isinstance(answered, dict) and not answered_first:
            assert answered.get("completion", {}).get("outcome") != "reply", answered
        assert await plain_post(door.url, headers=bearer(key)) == _REFUSED

    asyncio.run(scenario())


def test_switching_the_door_off_under_a_waiting_call_releases_the_keys_session(door: _Door, tmp_path: Path) -> None:
    key = door.key("turns-shutdown")
    slow = _statement(tmp_path / "apagado.csv", "apagado", _SLOW_ROWS)

    async def scenario() -> None:
        waited = asyncio.Event()
        writing = asyncio.create_task(_waiting_call(door, key, _import(slow, idempotency_key="turns-off-0001"), waited))
        await waited.wait()
        await asyncio.to_thread(door.stand_in.set_switch, on=False)
        await asyncio.to_thread(door.stand_in.door.await_state, "state", "closed", seconds=_STATE_SECONDS)
        await writing
        await asyncio.to_thread(door.stand_in.set_switch, on=True)
        await asyncio.to_thread(door.stand_in.door.await_state, "state", "listening", seconds=_STATE_SECONDS)
        # The runtime holds one session per key: a session left behind would refuse this key's next one.
        async with door_session(door.url, key, LEGACY_ERA) as reader:
            status = await reader.call("status", {})
            assert status.content["authenticated"] is True, status.content
            assert "items" in _settled((await reader.call("execute", _PAGE)).content)

    asyncio.run(scenario())
