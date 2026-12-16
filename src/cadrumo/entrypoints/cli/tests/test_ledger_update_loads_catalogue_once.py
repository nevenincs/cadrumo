"""One ``aeat app ledger update`` never decrypts the whole transaction catalogue.

The verb resolves an id prefix through the id index and then replaces the one
opened row, so neither step reads the bucket's other rows. The count is taken
on the real encrypted repository behind the real CLI.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from traceback import extract_stack

import pytest
from click.testing import Result

from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....tests.cli_envelope import unwrap_cli_result
from .cli_fixture_worlds import invoke_joined_cli as invoke_cached_cli
from .profile_world_fixtures import recorded_fx_isolated_backend

__all__ = ["recorded_fx_isolated_backend"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


def _invoke(args: Sequence[str]) -> Result:
    return invoke_cached_cli(args)


def _add_row() -> str:
    result = _invoke(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "add",
            "--date",
            "2026-05-02",
            "--amount",
            "42.00",
            "--direction",
            "OUTGOING",
            "--description",
            "material oficina",
            "--counterparty",
            "Proveedor SL",
            "--idempotency-key",
            "update-loads-once",
        ],
    )
    assert result.exit_code == 0, result.output
    transaction_id = unwrap_cli_result(result)["transaction"]["transaction_id"]
    assert isinstance(transaction_id, str)
    return transaction_id


@pytest.fixture
def catalogue_loads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every whole-catalogue decrypt while still performing it."""
    loads: list[str] = []

    def counting_walk(name: str) -> Callable[..., object]:
        real_walk = getattr(TransactionCatalogueRepository, name)

        def counting_load(self: TransactionCatalogueRepository, *args: object, **kwargs: object) -> object:
            origin = " > ".join(frame.name for frame in extract_stack(limit=10)[:-1])
            loads.append(f"{self.bucket_id}: {origin}")
            return real_walk(self, *args, **kwargs)

        return counting_load

    for walked in ("iter_filed_pages", "_load_catalogue"):
        monkeypatch.setattr(TransactionCatalogueRepository, walked, counting_walk(walked))
    return loads


@pytest.mark.usefixtures("isolated_backend")
def test_a_ledger_update_invocation_never_loads_the_whole_catalogue(catalogue_loads: list[str]) -> None:
    transaction_id = _add_row()
    catalogue_loads.clear()

    result = _invoke(["app", "ledger", "update", transaction_id[:12], "--group", "Cierre 2025"])

    assert result.exit_code == 0, result.output
    assert catalogue_loads == [], catalogue_loads
