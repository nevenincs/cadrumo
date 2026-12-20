"""The rows one keyed lookup finds are served a page at a time, newest route first, from the route index.

``page_routed_records`` reads the lookup's routes from their own index and only
the rows it returns, so rows the lookup does not find cost nothing however many
there are; ``routed_row_count`` reads the count route triggers keep. An object
written again with a route it already has keeps that route and its id, and a
route it drops goes in the same transaction. Real SQLite and real AEAD.
"""

from __future__ import annotations

import time
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, event, text

from ......core.classification.policies import SensitivityClass
from ......core.secure_object_write import SecureObjectRoute, SecureObjectWrite
from ......domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ...errors import StorageValidationError
from ...tests.engine_bootstrap import bootstrap_sqlite_engine
from ...tests.ephemeral_bucket_session import EphemeralBucketSession
from ..secure_objects import SecureObjectRepository
from ..tables import SECURE_OBJECT_ROUTE_LOOKUP_INDEX

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_NAMESPACE = "cadrumo.paging.routed"
_ACTIVE = "lifecycle:active"
_OTHER = "lifecycle:other"


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _t0() -> datetime:
    return datetime(_anchor_year(), 10, 1, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path: Path) -> Generator[tuple[Engine, SecureObjectRepository]]:
    with EphemeralBucketSession():
        engine = bootstrap_sqlite_engine(tmp_path / "routes.db")
        try:
            yield engine, SecureObjectRepository(engine=engine)
        finally:
            engine.dispose()


def _write(key: str, *lookups: str, body: str = "") -> SecureObjectWrite:
    return SecureObjectWrite(
        namespace=_NAMESPACE,
        object_key=key,
        classification=SensitivityClass.FINANCIAL,
        schema_version=1,
        written_at=_t0() + timedelta(minutes=len(key)),
        payload=f"{key}|{body}".encode(),
        routes=tuple(SecureObjectRoute(lookup_key=lookup, value=key) for lookup in lookups),
    )


def _save(repository: SecureObjectRepository, key: str, *lookups: str, body: str = "") -> None:
    repository.save_many((_write(key, *lookups, body=body),))


def _page(
    repository: SecureObjectRepository, before: int | None, limit: int, lookup: str = _ACTIVE
) -> tuple[tuple[int, str], ...]:
    return tuple(
        (route_id, record.payload.decode().partition("|")[0])
        for route_id, record in repository.page_routed_records(
            _NAMESPACE,
            lookup,
            before_route_id=before,
            limit=limit,
            expected_class=SensitivityClass.FINANCIAL,
            max_supported_version=1,
        )
    )


def _all(repository: SecureObjectRepository, lookup: str = _ACTIVE) -> list[str]:
    return [key for _route_id, key in _page(repository, None, 500, lookup)]


def test_pages_serve_every_found_row_once_newest_first_while_others_write(
    repo: tuple[Engine, SecureObjectRepository],
) -> None:
    _engine, repository = repo
    keys = tuple(f"row-{index:03d}" for index in range(17))
    for index, key in enumerate(keys):
        _save(repository, key, _ACTIVE)
        _save(repository, f"gone-{index:03d}", _OTHER)

    served: list[str] = []
    before: int | None = None
    pages = 0
    while page := _page(repository, before, 4):
        pages += 1
        assert [route_id for route_id, _ in page] == sorted((route_id for route_id, _ in page), reverse=True)
        served.extend(key for _, key in page)
        before = page[-1][0]
        if pages == 2:
            # A rewrite keeping its route, of a row served and of one not yet served, and a new row.
            _save(repository, served[0], _ACTIVE, body="rewritten")
            _save(repository, keys[2], _ACTIVE, body="rewritten")
            _save(repository, "row-new", _ACTIVE)

    assert pages == 5
    assert served == list(reversed(keys))
    assert _all(repository) == ["row-new", *reversed(keys)]


def test_a_kept_route_keeps_its_id_and_a_dropped_route_goes_with_the_write(
    repo: tuple[Engine, SecureObjectRepository],
) -> None:
    engine, repository = repo
    for key in ("row-a", "row-b", "row-c"):
        _save(repository, key, _ACTIVE, f"search:{key}")
    ids = dict((key, route_id) for route_id, key in _page(repository, None, 10))

    _save(repository, "row-a", _ACTIVE, "search:row-a", body="rewritten")
    assert dict((key, route_id) for route_id, key in _page(repository, None, 10)) == ids

    _save(repository, "row-b", "search:row-b", body="demoted")
    assert _all(repository) == ["row-c", "row-a"]
    assert repository.routed_values(_NAMESPACE, "search:row-b") == ("row-b",)

    _save(repository, "row-c")
    assert _all(repository) == ["row-a"]
    assert repository.routed_values(_NAMESPACE, "search:row-c") == ()

    assert repository.delete(_NAMESPACE, "row-a") is True
    assert _all(repository) == []
    with engine.connect() as connection:
        routes = connection.execute(text("SELECT COUNT(*) FROM secure_object_route")).scalar_one()
    assert routes == 1


def test_a_limit_below_one_is_refused(repo: tuple[Engine, SecureObjectRepository]) -> None:
    _engine, repository = repo
    with pytest.raises(StorageValidationError):
        _page(repository, None, 0)


def test_a_page_reads_the_route_index_without_sorting_and_costs_the_same_beside_many_unfound_rows(
    repo: tuple[Engine, SecureObjectRepository],
) -> None:
    engine, repository = repo
    repository.adopt_row_layout()
    for index in range(60):
        _save(repository, f"row-{index:03d}", _ACTIVE)
    statements: list[tuple[str, object]] = []

    def record(*args: object) -> None:
        statements.append((str(args[2]), args[3]))

    event.listen(engine, "before_cursor_execute", record)
    try:
        _page(repository, None, 51)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    sql, parameters = next(statement for statement in statements if "ORDER BY r.id DESC" in statement[0])
    assert isinstance(parameters, tuple)
    with engine.connect() as connection:
        plan = " ".join(str(row[3]) for row in connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}", parameters))
    assert SECURE_OBJECT_ROUTE_LOOKUP_INDEX in plan
    assert "TEMP B-TREE" not in plan

    def timed() -> float:
        best = float("inf")
        for _ in range(5):
            started = time.perf_counter()
            assert len(_page(repository, None, 51)) == 51
            best = min(best, time.perf_counter() - started)
        return best

    beside_none = timed()
    repository.save_many(tuple(_write(f"gone-{index:05d}", _OTHER) for index in range(5_000)))
    beside_many = timed()
    # The unfound rows are never read: the page costs what it cost before them, within noise.
    assert beside_many < beside_none * 3 + 0.005


def test_a_store_keeps_no_route_count_until_adopted_and_then_counts_every_change(
    repo: tuple[Engine, SecureObjectRepository],
) -> None:
    engine, repository = repo
    for index in range(4):
        _save(repository, f"row-{index}", _ACTIVE)
    _save(repository, "row-other", _OTHER)
    assert repository.routed_row_count(_NAMESPACE, _ACTIVE) is None

    repository.adopt_row_layout()
    assert repository.routed_row_count(_NAMESPACE, _ACTIVE) == 4
    assert repository.routed_row_count(_NAMESPACE, _OTHER) == 1
    assert repository.routed_row_count(_NAMESPACE, "lookup:none") == 0

    _save(repository, "row-4", _ACTIVE)
    _save(repository, "row-0", _ACTIVE, body="rewritten")
    _save(repository, "row-1", _OTHER, body="demoted")
    assert repository.delete(_NAMESPACE, "row-2") is True

    assert repository.routed_row_count(_NAMESPACE, _ACTIVE) == 3
    assert repository.routed_row_count(_NAMESPACE, _OTHER) == 2
    assert repository.routed_row_count(_NAMESPACE, _ACTIVE) == len(_all(repository))
    with engine.connect() as connection:
        routes = connection.execute(text("SELECT COUNT(*) FROM secure_object_route")).scalar_one()
    assert routes == 5

    repository.adopt_row_layout()
    assert repository.routed_row_count(_NAMESPACE, _ACTIVE) == 3


def test_a_batch_with_more_routes_than_one_statement_holds_keeps_their_order_and_counts(
    repo: tuple[Engine, SecureObjectRepository],
) -> None:
    engine, repository = repo
    repository.adopt_row_layout()
    keys = tuple(f"row-{index:02d}" for index in range(9))
    own = {key: tuple(f"own:{key}:{index}" for index in range(1000)) for key in keys}

    repository.save_many(tuple(_write(key, _ACTIVE, *own[key]) for key in keys))

    assert _all(repository) == list(reversed(keys))
    assert repository.routed_row_count(_NAMESPACE, _ACTIVE) == len(keys)
    assert repository.routed_row_count(_NAMESPACE, own[keys[4]][999]) == 1
    with engine.connect() as connection:
        stored = connection.execute(text("SELECT value FROM secure_object_route ORDER BY id")).scalars().all()
        counted = connection.execute(text("SELECT SUM(row_count) FROM secure_route_row_count")).scalar_one()
    assert stored == [key for key in keys for _ in range(1001)]
    assert counted == len(stored)
