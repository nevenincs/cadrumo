"""A namespace's rows are served a page at a time, newest first, by one indexed query.

``page_records`` serves the rows stored before a row id, newest first, and
``namespace_row_count`` reads the count triggers keep for each namespace, on
real SQLite and real AEAD. A rewritten row keeps its id, so a caller paging by the
id of the last row it was served meets every row once while others write.
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, event, text

from ......core.classification.policies import SensitivityClass
from ......domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ...errors import StorageValidationError
from ...tests.engine_bootstrap import bootstrap_sqlite_engine
from ...tests.ephemeral_bucket_session import EphemeralBucketSession
from ..secure_objects import SecureObjectRepository
from ..tables import SECURE_OBJECTS_NAMESPACE_ROW_INDEX

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_NAMESPACE = "cadrumo.paging.rows"
_OTHER_NAMESPACE = "cadrumo.paging.other"


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _t0() -> datetime:
    return datetime(_anchor_year(), 10, 1, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path: Path) -> Generator[tuple[Engine, SecureObjectRepository]]:
    with EphemeralBucketSession():
        engine = bootstrap_sqlite_engine(tmp_path / "pages.db")
        try:
            yield engine, SecureObjectRepository(engine=engine)
        finally:
            engine.dispose()


def _save(repository: SecureObjectRepository, key: str, *, namespace: str = _NAMESPACE, body: str = "") -> None:
    repository.save(
        namespace=namespace,
        object_key=key,
        classification=SensitivityClass.FINANCIAL,
        schema_version=1,
        written_at=_t0() + timedelta(minutes=len(key)),
        payload=f"{key}|{body}".encode(),
    )


def _page(repository: SecureObjectRepository, before: int | None, limit: int) -> tuple[tuple[int, str], ...]:
    return tuple(
        (row_id, record.payload.decode().partition("|")[0])
        for row_id, record in repository.page_records(
            _NAMESPACE,
            before_row_id=before,
            limit=limit,
            expected_class=SensitivityClass.FINANCIAL,
            max_supported_version=1,
        )
    )


def test_pages_serve_every_row_once_newest_first_while_others_write(
    repo: tuple[Engine, SecureObjectRepository],
) -> None:
    _engine, repository = repo
    keys = tuple(f"row-{index:03d}" for index in range(23))
    for key in keys:
        _save(repository, key)
    _save(repository, "foreign-row", namespace=_OTHER_NAMESPACE)

    served: list[str] = []
    before: int | None = None
    pages = 0
    while True:
        page = _page(repository, before, 5)
        if not page:
            break
        pages += 1
        assert [row_id for row_id, _ in page] == sorted((row_id for row_id, _ in page), reverse=True)
        served.extend(key for _, key in page)
        before = page[-1][0]
        if pages == 2:
            # A rewrite of a row already served and of one not yet served, and a new row.
            _save(repository, served[0], body="rewritten")
            _save(repository, keys[3], body="rewritten")
            _save(repository, "row-new")

    assert pages == 5
    assert served == list(reversed(keys))


def test_a_rewritten_row_keeps_its_row_id(repo: tuple[Engine, SecureObjectRepository]) -> None:
    _engine, repository = repo
    for key in ("row-a", "row-b", "row-c"):
        _save(repository, key)
    before_rewrite = dict((key, row_id) for row_id, key in _page(repository, None, 10))

    _save(repository, "row-a", body="rewritten")

    assert dict((key, row_id) for row_id, key in _page(repository, None, 10)) == before_rewrite


def test_a_limit_below_one_is_refused(repo: tuple[Engine, SecureObjectRepository]) -> None:
    _engine, repository = repo
    with pytest.raises(StorageValidationError):
        _page(repository, None, 0)


def test_a_page_searches_the_row_index_without_sorting(
    repo: tuple[Engine, SecureObjectRepository],
) -> None:
    engine, repository = repo
    _save(repository, "row-a")
    statements: list[tuple[str, object]] = []

    def record(*args: object) -> None:
        statements.append((str(args[2]), args[3]))

    event.listen(engine, "before_cursor_execute", record)
    try:
        _page(repository, 10, 3)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    page_sql = next(statement for statement in statements if "ORDER BY id DESC" in statement[0])

    def plan(statement: tuple[str, object]) -> str:
        sql, parameters = statement
        assert isinstance(parameters, tuple)
        with engine.connect() as connection:
            rows = connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}", parameters)
            return " ".join(str(row[3]) for row in rows)

    page_plan = plan(page_sql)
    assert SECURE_OBJECTS_NAMESPACE_ROW_INDEX in page_plan
    assert "TEMP B-TREE" not in page_plan


def test_adoption_gives_a_database_without_the_row_index_that_index(
    repo: tuple[Engine, SecureObjectRepository],
) -> None:
    engine, repository = repo
    _save(repository, "row-a")
    with engine.begin() as connection:
        connection.execute(text(f"DROP INDEX {SECURE_OBJECTS_NAMESPACE_ROW_INDEX}"))

    def indexes() -> set[str]:
        with engine.connect() as connection:
            return {
                str(row[0])
                for row in connection.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'secure_objects'")
                )
            }

    assert SECURE_OBJECTS_NAMESPACE_ROW_INDEX not in indexes()
    assert _page(repository, None, 5) == _page(repository, None, 5)

    repository.adopt_row_layout()
    repository.adopt_row_layout()

    assert SECURE_OBJECTS_NAMESPACE_ROW_INDEX in indexes()
    assert [key for _, key in _page(repository, None, 5)] == ["row-a"]


def test_a_store_keeps_no_count_until_adopted_and_then_counts_every_change(
    repo: tuple[Engine, SecureObjectRepository],
) -> None:
    engine, repository = repo
    for index in range(4):
        _save(repository, f"row-{index}")
    _save(repository, "foreign-row", namespace=_OTHER_NAMESPACE)
    assert repository.namespace_row_count(_NAMESPACE) is None

    repository.adopt_row_layout()
    assert repository.namespace_row_count(_NAMESPACE) == 4
    assert repository.namespace_row_count(_OTHER_NAMESPACE) == 1
    assert repository.namespace_row_count("cadrumo.paging.empty") == 0

    _save(repository, "row-4")
    _save(repository, "row-0", body="rewritten")
    assert repository.delete(_NAMESPACE, "row-1") is True
    assert repository.delete(_NAMESPACE, "row-absent") is False
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE secure_objects SET namespace = :other WHERE id = (SELECT MAX(id) FROM secure_objects)"),
            {"other": _OTHER_NAMESPACE},
        )

    assert repository.namespace_row_count(_NAMESPACE) == 3
    assert repository.namespace_row_count(_OTHER_NAMESPACE) == 2
    with engine.connect() as connection:
        scanned = dict(
            (str(namespace), int(rows))
            for namespace, rows in connection.execute(
                text("SELECT namespace, COUNT(*) FROM secure_objects GROUP BY namespace")
            )
        )
    assert scanned == {_NAMESPACE: 3, _OTHER_NAMESPACE: 2}

    repository.adopt_row_layout()
    assert repository.namespace_row_count(_NAMESPACE) == 3
