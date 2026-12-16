"""Only the two whole-ledger operations walk the ledger.

Every other read names its rows by period, page, id or index. The walk stays
reachable only from the ledger reset and the portable profile export, whose
subject is the whole ledger by the operator's request, and from its own module.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_PACKAGE_ROOT = Path(__file__).resolve().parents[3]
_WALK_NAMES = frozenset({"every_transaction", "walk_transactions"})
#: The production modules allowed to name the walk.
_ALLOWED = frozenset(
    {
        Path("application/ledger/actions_lifecycle.py"),
        Path("application/user_profile/bundle.py"),
        Path("domain/transactions/ledger_walk.py"),
    }
)


def _references(source: str) -> Iterator[int]:
    """The lines of ``source`` that name the walk: a name, an attribute, an import or a string spelling it."""
    for node in ast.walk(ast.parse(source)):
        if (
            (isinstance(node, ast.Name) and node.id in _WALK_NAMES)
            or (isinstance(node, ast.Attribute) and node.attr in _WALK_NAMES)
            or (isinstance(node, ast.Constant) and node.value in _WALK_NAMES)
            or (isinstance(node, ast.ImportFrom) and any(alias.name in _WALK_NAMES for alias in node.names))
        ):
            yield node.lineno


def _production_modules() -> Iterator[Path]:
    for path in sorted(_PACKAGE_ROOT.rglob("*.py")):
        relative = path.relative_to(_PACKAGE_ROOT)
        if "tests" not in relative.parts and "__pycache__" not in relative.parts:
            yield relative


def _walking_modules() -> dict[Path, list[int]]:
    walking: dict[Path, list[int]] = {}
    for relative in _production_modules():
        source = (_PACKAGE_ROOT / relative).read_text(encoding="utf-8")
        if not any(name in source for name in _WALK_NAMES):
            continue
        if lines := list(_references(source)):
            walking[relative] = lines
    return walking


def test_only_the_reset_and_the_profile_export_walk_the_ledger() -> None:
    """TEETH: naming the walk from any other production module fails here, with its lines."""
    walking = _walking_modules()

    assert {path.as_posix(): lines for path, lines in walking.items() if path not in _ALLOWED} == {}
    assert set(walking) == _ALLOWED


@pytest.mark.parametrize(
    "source",
    [
        "from ...domain.transactions.ledger_walk import every_transaction\n",
        "from ...domain.transactions import ledger_walk\nrows = ledger_walk.walk_transactions(reader, operation=op)\n",
        "reader = getattr(module, 'every_transaction')\n",
    ],
)
def test_the_scan_sees_every_spelling_of_the_walk(source: str) -> None:
    assert list(_references(source)) != []


def test_the_scan_ignores_a_bounded_read() -> None:
    assert list(_references("rows = repository.load_by_ids(ids, operation=op)\n")) == []
