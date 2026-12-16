from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from click.testing import Result

from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ...tests.ledger_corpus_support import (
    LEDGER_CORPUS_FILES,
    LEDGER_CORPUS_ROOT,
    import_ledger_corpus,
    invoke_corpus_cli,
)
from .ledger_cli import list_ledger_rows_via_cli
from .profile_world_fixtures import recorded_fx_isolated_backend

__all__ = ["recorded_fx_isolated_backend"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


def test_import_full_corpus_persists_operating_scale(invoke_cli: Callable[..., Result]) -> None:
    import_ledger_corpus(invoke_cli=invoke_cli)
    rows = list_ledger_rows_via_cli()
    assert len(rows) >= 500, f"expected operating-scale corpus, got {len(rows)}"


def test_reimport_is_idempotent_dedups(invoke_cli: Callable[..., Result]) -> None:
    import_ledger_corpus(invoke_cli=invoke_cli)
    first = len(list_ledger_rows_via_cli())
    result = invoke_corpus_cli(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "import",
            "--file",
            str(LEDGER_CORPUS_ROOT / LEDGER_CORPUS_FILES[0]),
            "--provider",
            "csv",
        ],
        invoke_cli=invoke_cli,
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["result"]
    assert payload["imported"] == 0, payload
    assert payload["skipped"] >= 1, payload
    assert len(list_ledger_rows_via_cli()) == first


def test_import_dry_run_does_not_persist(invoke_cli: Callable[..., Result]) -> None:
    result = invoke_corpus_cli(
        [
            "app",
            "ledger",
            "import",
            "--file",
            str(LEDGER_CORPUS_ROOT / LEDGER_CORPUS_FILES[0]),
            "--provider",
            "csv",
            "--dry-run",
        ],
        invoke_cli=invoke_cli,
    )
    assert result.exit_code == 0, result.output
    assert list_ledger_rows_via_cli() == []


def test_import_preserves_foreign_currencies(invoke_cli: Callable[..., Result]) -> None:
    import_ledger_corpus(invoke_cli=invoke_cli)
    currencies = {row.get("currency") for row in list_ledger_rows_via_cli()}
    assert {"EUR", "GBP", "USD"} <= currencies, currencies


def test_an_imported_file_never_reads_the_whole_ledger(
    monkeypatch: pytest.MonkeyPatch, invoke_cli: Callable[..., Result]
) -> None:
    """A source is checked against the stored keys of its own rows and adds only its own rows.

    Import used to read the stored ledger once or twice per file, decrypting and
    validating every stored row, and then rewrote the whole catalogue.
    """
    import_ledger_corpus(invoke_cli=invoke_cli)
    loads: list[str] = []

    def counting_walk(name: str) -> Callable[..., object]:
        walk = getattr(TransactionCatalogueRepository, name)

        def counting(self: TransactionCatalogueRepository, *args: object, **kwargs: object) -> object:
            loads.append(self.bucket_id)
            return walk(self, *args, **kwargs)

        return counting

    for walked in ("iter_filed_pages", "_load_catalogue"):
        monkeypatch.setattr(TransactionCatalogueRepository, walked, counting_walk(walked))
    result = invoke_corpus_cli(
        ["app", "ledger", "import", "--file", str(LEDGER_CORPUS_ROOT / LEDGER_CORPUS_FILES[0]), "--provider", "csv"],
        invoke_cli=invoke_cli,
    )

    assert result.exit_code == 0, result.output
    assert loads == []
