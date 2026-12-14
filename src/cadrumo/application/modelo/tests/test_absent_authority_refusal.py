"""Modelo registry guards when no published authority resolves at all."""

from __future__ import annotations

from pathlib import Path

import pytest

from ....domain.calculations.registry import authority as authority_module
from ..registry_helpers import absent_authority_file

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture
def unpublished_authority_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point resolution at an authority directory nobody has published into.

    This is the state a fresh clone is in before the authority is generated,
    so the guards below answer the question an operator actually arrives with.
    The process-shared authority owner is reset for the test because a cached
    one would answer from the generation this checkout already holds.
    """
    monkeypatch.setattr(authority_module, "bundled_indexed_authority_owner", None)
    return tmp_path


def test_absent_authority_file_names_the_file_the_read_could_not_open() -> None:
    missing = Path("authority-0000.sqlite3")
    assert absent_authority_file(FileNotFoundError(2, "No such file", str(missing))) == str(missing)


def test_absent_authority_file_falls_back_to_the_error_text_without_a_filename() -> None:
    assert absent_authority_file(FileNotFoundError("the generation is gone")) == "the generation is gone"
