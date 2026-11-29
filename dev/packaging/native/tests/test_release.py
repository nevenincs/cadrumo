"""Release claims must agree with expectations supplied outside the package."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from ..hashing import digest
from ..package_inventory import (
    DELEGATED_INVENTORIES,
    STAGE_REFRESH,
    USER_DOCS,
    package_inventory,
    stage_refresh_statement,
    user_docs_bundled,
    user_docs_statement,
)
from ..release import verify_release

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def _inputs() -> tuple[dict[str, Any], dict[str, Any]]:
    expected = {
        "target": "linux-aarch64",
        "platform": "linux-aarch64",
        "abi": 1,
        "python": "3.13.11",
        "version": "1.2.3",
        "channel": "preview",
        "cohort": ["app", "data"],
    }
    manifest = {
        "build": {key: expected[key] for key in ("target", "python", "version", "channel")},
        "layout": {"platform": "linux-aarch64", "abi": 1},
        "python": "3.13.11",
        "distributions": {"app": "1.2.3", "data": "1.2.3"},
    }
    return manifest, expected


def test_valid_release_matches_external_expectations() -> None:
    manifest, expected = _inputs()
    verify_release(manifest, expected)


@pytest.mark.parametrize("field", ["target", "python", "version", "channel"])
def test_self_consistent_package_cannot_replace_expected_release(field: str) -> None:
    manifest, expected = _inputs()
    original = deepcopy(expected)
    manifest["build"][field] = "other"
    with pytest.raises(ValueError, match=f"release {field}"):
        verify_release(manifest, expected)
    assert expected == original


@pytest.mark.parametrize("defect", ["missing", "mixed", "abi", "platform", "python"])
def test_companions_and_layout_are_bound_to_the_release(defect: str) -> None:
    manifest, expected = _inputs()
    if defect == "missing":
        del manifest["distributions"]["data"]
    elif defect == "mixed":
        manifest["distributions"]["data"] = "1.2.2"
    elif defect == "python":
        manifest["python"] = "3.13.15"
    else:
        manifest["layout"][defect] = 2 if defect == "abi" else "linux-x86-64"
    with pytest.raises(ValueError):
        verify_release(manifest, expected)


def test_a_package_a_stage_refresh_assembled_is_refused_whatever_else_it_matches() -> None:
    manifest, expected = _inputs()
    manifest[STAGE_REFRESH] = stage_refresh_statement()
    with pytest.raises(ValueError, match="development stage refresh"):
        verify_release(manifest, expected)


def _documented(root: Path, statement: dict[str, object]) -> dict[str, Any]:
    docs = root / "docs"
    docs.mkdir()
    (docs / "index.html").write_text("index", encoding="utf-8")
    (docs / "manifest.json").write_text(json.dumps({"files": {"index.html": digest(docs / "index.html")}}), "utf-8")
    return {
        "files": {"docs/manifest.json": digest(docs / "manifest.json")},
        DELEGATED_INVENTORIES: {"docs": "docs/manifest.json"},
        USER_DOCS: statement,
    }


@pytest.mark.parametrize("reused", [False, True])
def test_the_documentation_statement_round_trips_reused_documentation_through_the_inventory(
    tmp_path: Path, reused: bool
) -> None:
    statement = user_docs_statement("docs", bundled=True, reused=reused)
    assert ("reused" in statement) is reused
    manifest = _documented(tmp_path, statement)
    assert user_docs_bundled(manifest)
    assert set(package_inventory(tmp_path, manifest)) == {"docs/manifest.json", "docs/index.html"}


def test_documentation_that_is_not_bundled_cannot_be_stated_reused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Only bundled"):
        user_docs_statement("docs", bundled=False, reused=True)
    manifest = {"files": {}, USER_DOCS: {"directory": "docs", "bundled": False, "reused": True}}
    with pytest.raises(ValueError, match="reused documentation"):
        user_docs_bundled(manifest)
    manifest = _documented(tmp_path, {"directory": "docs", "bundled": True, "reused": "yes"})
    with pytest.raises(ValueError, match="reused documentation"):
        package_inventory(tmp_path, manifest)
