"""Bring the published registry authority up to date for a build, then validate it.

A checkout whose registry sources moved since its last publication, or that never
published, is published through the canonical ``publish-authority --if-stale`` path
before validation, so the build never stops on an authority it can produce itself.
Publication writes only the gitignored authority directory; it never changes the
authored sources. The build refuses only when publication fails or its result is
still not current.

A validation is not repeated while nothing it read has changed. The ``app-authority``
build record names the fingerprint of every file the check reads: the bundled data tree
(registry sources, source evidence and the profile schema), the selected descriptor and
database, and the interpreter and module files that ran it. The record settles only when
the data held still across the check.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from dev.paths import REPO_ROOT

from ..authority_staging import authoring_authority_root, selected_published_authority
from .build_directory import require_enrolled_build
from .build_fingerprint import inventory_fingerprint
from .build_log import BuildLog, display_path
from .build_paths import build_paths
from .build_stamp import ACTION_COMPONENTS, action_identity, begin_record, read_inputs, settle_record
from .hashing import digest, digest_cache
from .stage_reuse import record_reuse, walk_files

if TYPE_CHECKING:
    from dev.registry.pipeline.authority_publication import AuthorityDatabaseCurrency

COMPONENT = ACTION_COMPONENTS["authority"]
"""The build record of the last passing validation."""


def data_inputs(descriptor: Path, database: Path, data: Path) -> dict[str, str]:
    """Hash the selected authority pair and every file of the bundled data tree the check reads from."""
    # Resolve the root once: members walked below a resolved root are named by resolved paths.
    entries = {path.as_posix(): digest(path) for path in walk_files(data.resolve())}
    for path in (descriptor, database):
        entries[path.resolve().as_posix()] = digest(path)
    return entries


def loaded_code() -> list[Path]:
    """Return the files of every module this process has loaded, which is the code the check ran."""
    files: set[Path] = set()
    for module in list(sys.modules.values()):
        name = getattr(module, "__file__", None)
        if isinstance(name, str) and Path(name).is_file():
            files.add(Path(name).resolve())
    return sorted(files)


def check_inventory(data: Mapping[str, str], code: Iterable[Path]) -> dict[str, str]:
    """Return the check's whole input inventory: its data, its code and the interpreter."""
    entries = dict(data)
    for path in code:
        entries[path.as_posix()] = digest(path) if path.is_file() else "missing"
    entries["@python"] = hashlib.sha256(f"{sys.version}\n{digest(Path(sys.executable))}".encode()).hexdigest()
    return entries


def currency_of(descriptor: Path, source: Path) -> AuthorityDatabaseCurrency:
    """Ask the canonical currency reader whether ``descriptor`` records the live sources."""
    # Loaded only when the check runs: importing the registry pipeline costs more than a skip.
    from dev.registry.pipeline.authority_publication import authority_database_currency

    return authority_database_currency(
        descriptor,
        registry_root=source / "registry/aeat",
        source_root=source,
        profile_schema_path=source / "registry/cadrumo/user_profile/schema.toml",
    )


def publish_current_authority(source: Path) -> None:
    """Publish through the same entry point as ``just registry-publish-authority-if-authority-stale``."""
    from dev.registry.pipeline.authority_cli import publish_authority

    # The destination is explicit because CMake does not export the justfile's authority root.
    publish_authority(
        registry_root=source / "registry/aeat",
        source_root=source,
        destination=authoring_authority_root(REPO_ROOT),
        profile_schema=source / "registry/cadrumo/user_profile/schema.toml",
        if_stale=True,
    )


def record_validation(build: Path, before: Mapping[str, str], descriptor: Path, database: Path, source: Path) -> None:
    """Record a passing validation; it settles only when the data held still across the check."""
    entries = check_inventory(before, loaded_code())
    begin_record(build, action_identity(build, "authority", inventory_fingerprint(entries)), entries)
    settle_record(build, COMPONENT, settled=data_inputs(descriptor, database, source) == before)


def publish(build: Path) -> None:
    """Admit a current authority as a build input, publishing it first when it is missing or stale."""
    build_paths(build)
    log = BuildLog("registry_authority")
    source = REPO_ROOT / "src/cadrumo/_data"
    with digest_cache(build):
        try:
            descriptor, database = selected_published_authority(REPO_ROOT)
        except FileNotFoundError as error:
            log.status(f"publishing the registry authority: {error}")
        else:
            before = data_inputs(descriptor, database, source)
            recorded = read_inputs(build, COMPONENT)
            if recorded is not None:
                # The recorded code files are re-hashed; a module the check never loaded cannot change it.
                code = [Path(key) for key in recorded if not key.startswith("@") and key not in before]
                if record_reuse(build, COMPONENT, inventory_fingerprint(check_inventory(before, code))) is None:
                    log.status(f"up to date, {display_path(descriptor)} was validated against these sources")
                    return
            currency = currency_of(descriptor, source)
            if currency.is_current:
                record_validation(build, before, descriptor, database, source)
                log.status(f"validated {display_path(descriptor)}")
                return
            log.status(f"publishing the registry authority: {display_path(descriptor)} is stale, {currency.detail}")
        publish_current_authority(source)
        try:
            descriptor, database = selected_published_authority(REPO_ROOT)
        except FileNotFoundError as error:
            raise SystemExit(f"Registry authority publication left no selectable authority: {error}") from error
        before = data_inputs(descriptor, database, source)
        currency = currency_of(descriptor, source)
        if not currency.is_current:
            raise SystemExit(f"Registry authority is still not current after publication: {currency.detail}.")
        record_validation(build, before, descriptor, database, source)
    log.status(f"published and validated {display_path(descriptor)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=require_enrolled_build, required=True)
    args = parser.parse_args()
    publish(args.build)
