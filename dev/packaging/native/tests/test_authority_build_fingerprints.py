"""Native builds publish a missing or stale registry authority, then admit only a current one."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from cadrumo.domain.calculations.registry.authority_store import AuthorityDescriptor
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from dev.registry.pipeline import authority_publication

from .. import authority_build
from ..build_stamp import read_record, settle_record

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def _publication(
    root: Path, payload: bytes = b"published authority fixture", generation: str = "c" * 64
) -> tuple[Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(payload).hexdigest()
    database = root / f"authority-{digest}.sqlite3"
    database.write_bytes(payload)
    descriptor = root / "authority.current.json"
    descriptor.write_bytes(
        AuthorityDescriptor(
            database=database.name, database_size=len(payload), database_sha256=digest, logical_generation=generation
        ).to_bytes()
    )
    return descriptor, database


def _build(tmp_path: Path) -> Path:
    build = tmp_path / "build"
    (build / "generated").mkdir(parents=True)
    (build / "build-paths.json").write_text(json.dumps({"paths": {"generated": "generated"}}))
    (build / "generated/identity.json").write_text(json.dumps({"version": "0.6.0"}))
    (build / "generated/build-freeze.json").write_text(json.dumps({"number": "", "id": "", "date": ""}))
    return build


_CURRENT_GENERATION = "d" * 64


def _generation(descriptor: Path) -> str:
    return AuthorityDescriptor.read(descriptor).logical_generation


def _authored_files(root: Path) -> dict[Path, bytes]:
    return {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not path.is_relative_to(root / "build") and not path.is_relative_to(root / ".authority")
    }


@pytest.mark.parametrize("state", ["current", "stale", "missing"])
def test_a_missing_or_stale_authority_is_published_then_validated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    root = tmp_path / ".authority"
    if state != "missing":
        _publication(root, generation=_CURRENT_GENERATION if state == "current" else "c" * 64)
    build = _build(tmp_path)
    monkeypatch.setenv("CADRUMO_AUTHORITY_ROOT", str(root))
    monkeypatch.setattr(authority_build, "REPO_ROOT", tmp_path)
    admitted: list[str] = []
    published: list[Path] = []

    def currency(descriptor: Path, **kwargs: Path) -> SimpleNamespace:
        assert kwargs["registry_root"] == tmp_path / "src/cadrumo/_data/registry/aeat"
        admitted.append(_generation(descriptor))
        return SimpleNamespace(is_current=admitted[-1] == _CURRENT_GENERATION, detail="sources changed")

    def publisher(source: Path) -> None:
        # Stands in for the registry compiler; selection, currency ordering and recording are real.
        assert source == tmp_path / "src/cadrumo/_data"
        published.append(source)
        _publication(root, b"republished authority fixture", _CURRENT_GENERATION)

    monkeypatch.setattr(authority_publication, "authority_database_currency", currency)
    monkeypatch.setattr(authority_build, "publish_current_authority", publisher)
    before = _authored_files(tmp_path)
    authority_build.publish(build)
    assert len(published) == (0 if state == "current" else 1)
    expected = {"current": [_CURRENT_GENERATION], "stale": ["c" * 64, _CURRENT_GENERATION]}
    assert admitted == expected.get(state, [_CURRENT_GENERATION])
    # Publication writes only the authority directory, never authored sources.
    assert before == _authored_files(tmp_path)
    record = read_record(build, authority_build.COMPONENT)
    assert record is not None and record["state"] == "settled"
    # The published pair is now the recorded input, so the next build reuses the validation.
    authority_build.publish(build)
    assert len(published) == (0 if state == "current" else 1)
    assert len(admitted) == len(expected.get(state, [_CURRENT_GENERATION]))


def test_an_authority_still_stale_after_publication_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / ".authority"
    _publication(root)
    build = _build(tmp_path)
    monkeypatch.setenv("CADRUMO_AUTHORITY_ROOT", str(root))
    monkeypatch.setattr(authority_build, "REPO_ROOT", tmp_path)
    published: list[Path] = []

    def currency(descriptor: Path, **kwargs: Path) -> SimpleNamespace:
        del descriptor, kwargs
        return SimpleNamespace(is_current=False, detail="sources changed")

    monkeypatch.setattr(authority_publication, "authority_database_currency", currency)
    monkeypatch.setattr(authority_build, "publish_current_authority", published.append)
    with pytest.raises(SystemExit, match="still not current after publication: sources changed"):
        authority_build.publish(build)
    assert len(published) == 1
    # Only a passing check is recorded; a refused authority is checked again next time.
    assert read_record(build, authority_build.COMPONENT) is None


def test_a_failed_publication_surfaces_its_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    build = _build(tmp_path)
    monkeypatch.setenv("CADRUMO_AUTHORITY_ROOT", str(tmp_path / ".authority"))
    monkeypatch.setattr(authority_build, "REPO_ROOT", tmp_path)

    def publisher(source: Path) -> None:
        raise RegistryValidationError(f"candidate refused under {source.name}")

    monkeypatch.setattr(authority_build, "publish_current_authority", publisher)
    with pytest.raises(RegistryValidationError, match="candidate refused under _data"):
        authority_build.publish(build)
    assert read_record(build, authority_build.COMPONENT) is None


@pytest.mark.parametrize("change", ["none", "registry", "new-source", "database", "unsettled"])
def test_an_unchanged_authority_is_not_validated_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    root = tmp_path / ".authority"
    _publication(root)
    data = tmp_path / "src/cadrumo/_data"
    registry = data / "registry/aeat/modelos/303/revision.toml"
    registry.parent.mkdir(parents=True)
    registry.write_text("[revision]\nid = 1\n", encoding="utf-8")
    build = _build(tmp_path)
    monkeypatch.setenv("CADRUMO_AUTHORITY_ROOT", str(root))
    monkeypatch.setattr(authority_build, "REPO_ROOT", tmp_path)
    admitted: list[Path] = []

    def currency(descriptor: Path, **kwargs: Path) -> SimpleNamespace:
        # Stands in for the registry identity computation; the skip decision under test is real.
        admitted.append(descriptor)
        return SimpleNamespace(is_current=True, detail="")

    monkeypatch.setattr(authority_publication, "authority_database_currency", currency)
    authority_build.publish(build)
    assert len(admitted) == 1
    if change == "registry":
        registry.write_text("[revision]\nid = 2\n", encoding="utf-8")
    elif change == "new-source":
        (data / "corpus").mkdir()
        (data / "corpus/new.txt").write_text("evidence\n", encoding="utf-8")
    elif change == "database":
        _publication(root, b"republished authority fixture")
    elif change == "unsettled":
        settle_record(build, authority_build.COMPONENT, settled=False)
    authority_build.publish(build)
    assert len(admitted) == (1 if change == "none" else 2)
