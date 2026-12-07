"""Measure an encrypted summary index using synthetic records and a direct keyset seek.

Run with uv run --script dev/measure/encrypted_list_seek.py. The measurements
exclude the native UI, IPC, profile unlock and operating system cache eviction.
"""

# /// script
# requires-python = ">=3.13"
# dependencies = ["sqlcipher3==0.6.5"]
# ///

from contextlib import closing
from math import ceil
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from sqlcipher3 import dbapi2

QUERY = """
SELECT day, id, label FROM summary
WHERE kind = ? AND (day, id) > (?, ?)
ORDER BY day, id LIMIT 51
"""


def open_database(path: Path, key: str):
    """Open the disposable database with a random raw key."""
    connection = dbapi2.connect(str(path))
    connection.execute(f"""PRAGMA key = "x'{key}'" """)
    if not connection.execute("PRAGMA cipher_version").fetchone():
        raise RuntimeError("SQLCipher unavailable")
    connection.execute("PRAGMA temp_store=MEMORY")
    return connection


def measure(directory: Path, count: int) -> None:
    """Report separate fresh-connection and warm-query p95 values."""
    path = directory / f"{count}.db"
    key = token_hex(32)
    with closing(open_database(path, key)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute(
            "CREATE TABLE summary(kind INTEGER, day INTEGER, id INTEGER, label TEXT, "
            "PRIMARY KEY(kind, day, id)) WITHOUT ROWID"
        )
        writer.executemany(
            "INSERT INTO summary VALUES (?, ?, ?, ?)",
            ((i % 3, i // 100, i, f"synthetic {i}") for i in range(count)),
        )
        writer.commit()
    for label, args in (
        ("first", (0, -1, -1)),
        ("deep-known-cursor", (0, count * 9 // 1000, count * 9 // 10)),
        ("absent", (3, -1, -1)),
    ):
        fresh, warm = [], []
        for _ in range(40):
            start = perf_counter_ns()
            with closing(open_database(path, key)) as reader:
                page = reader.execute(QUERY, args).fetchall()
                fresh.append(perf_counter_ns() - start)
                start = perf_counter_ns()
                repeated = reader.execute(QUERY, args).fetchall()
                warm.append(perf_counter_ns() - start)
                if page != repeated or len(page) != (0 if label == "absent" else 51):
                    raise AssertionError("incorrect page")
                plan = reader.execute("EXPLAIN QUERY PLAN " + QUERY, args).fetchall()
                if len(plan) != 1 or "SEARCH summary USING PRIMARY KEY" not in plan[0][-1]:
                    raise AssertionError(plan)
        p95 = ceil(0.95 * len(fresh)) - 1
        print(count, label, f"fresh={sorted(fresh)[p95] / 1e6:.3f}ms", f"warm={sorted(warm)[p95] / 1e6:.3f}ms")


if __name__ == "__main__":
    scratch = Path(__file__).resolve().parents[2] / ".tmp"
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=scratch) as temporary:
        for size in (10_000, 100_000, 1_000_000):
            measure(Path(temporary), size)
