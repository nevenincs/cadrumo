"""Generate the operation contract manifest from the eager production registry.

Every registered operation's public contract is a pure function of its
definition. This generator composes every operation through the eager
production registry, the validation authority, and writes the result to
``src/cadrumo/_data/operations/contract_manifest.json``: each operation's
contract, ephemeral-secret lifetime, composition group and handler module,
plus the digest of the whole contract set.

Beside it, it writes
``src/cadrumo/application/operations/operation_family_modules.py``: every
operation's composition group and defining module in manifest order, and the
tax entrypoints' composition modules, as literal tuples a profile worker imports
while it waits for its first operation.

``--check`` exits 1 when either committed file differs from fresh output, so
a contract change cannot ship without regenerating them. A stale manifest is
also refused at runtime when its group is composed; this gate names the drift
first.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cadrumo.application.operations.contract_manifest import OperationContractManifestV1
from cadrumo.core.atomic_write import atomic_write_text
from cadrumo.entrypoints.operation_composition import build_production_operation_contract_manifest
from dev.paths import REPO_ROOT, UTF_8


def target_path(repo_root: Path | None = None) -> Path:
    """Return the generated manifest's path."""
    return (repo_root or REPO_ROOT) / "src" / "cadrumo" / "_data" / "operations" / "contract_manifest.json"


def family_modules_path(repo_root: Path | None = None) -> Path:
    """Return the generated family-module list's path."""
    return (repo_root or REPO_ROOT) / "src" / "cadrumo" / "application" / "operations" / "operation_family_modules.py"


def render_manifest() -> str:
    """Compose every production operation and render the canonical manifest."""
    return build_production_operation_contract_manifest().render()


_FAMILY_MODULES_HEADER = '''"""The modules a profile worker imports while it waits for its first operation.

Generated with the operation contract manifest. Do not edit it by hand; write
it again with::

    python -m dev.operation_contract_manifest.generate

:data:`OPERATION_FAMILY_MODULES` names each registered operation's composition
group and defining module once, in manifest order. An operation imports
:data:`ENTRYPOINT_COMPOSITION_MODULES` from inside its functions.
"""

from __future__ import annotations

from typing import Final
'''


def _literal_tuple(name: str, values: tuple[str, ...]) -> str:
    rows = "".join(f'    "{value}",\n' for value in values)
    return f"{name}: Final[tuple[str, ...]] = (\n{rows})\n"


def entrypoint_composition_modules(repo_root: Path | None = None) -> tuple[str, ...]:
    """Name each composition module directly under the tax entrypoints package, sorted."""
    package = (repo_root or REPO_ROOT) / "src" / "cadrumo" / "entrypoints"
    names = {
        child.stem if child.is_file() else child.name
        for child in package.iterdir()
        if "composition" in child.name
        and ((child.is_file() and child.suffix == ".py") or (child.is_dir() and (child / "__init__.py").is_file()))
    }
    return tuple(f"cadrumo.entrypoints.{name}" for name in sorted(names))


def render_family_modules(manifest: OperationContractManifestV1, compositions: tuple[str, ...]) -> str:
    """Render the literal family-module list for ``manifest`` and ``compositions``."""
    families = tuple(
        dict.fromkeys(name for entry in manifest.entries.values() for name in (f"cadrumo.{entry.group}", entry.module))
    )
    return (
        _FAMILY_MODULES_HEADER
        + "\n"
        + _literal_tuple("OPERATION_FAMILY_MODULES", families)
        + "\n"
        + _literal_tuple("ENTRYPOINT_COMPOSITION_MODULES", compositions)
        + '\n__all__ = ["ENTRYPOINT_COMPOSITION_MODULES", "OPERATION_FAMILY_MODULES"]\n'
    )


def manifest_drifts(path: Path, fresh: str) -> bool:
    """Whether the generated file at ``path`` is absent or differs from ``fresh``."""
    on_disk = path.read_bytes().replace(b"\r\n", b"\n") if path.is_file() else b""
    return on_disk != fresh.encode(UTF_8)


def main(argv: list[str] | None = None) -> int:
    """Write the manifest, or verify it with ``--check``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Exit 1 when the committed manifest drifts.")
    parser.add_argument("--target", type=Path, default=None, help="Manifest path (default: the shipped manifest).")
    parser.add_argument(
        "--modules-target",
        type=Path,
        default=None,
        help="Family-module list path (default: the shipped module).",
    )
    args = parser.parse_args(argv)
    manifest = build_production_operation_contract_manifest()
    outputs = (
        (args.target or target_path(), manifest.render()),
        (
            args.modules_target or family_modules_path(),
            render_family_modules(manifest, entrypoint_composition_modules()),
        ),
    )
    if args.check:
        drifted = [path for path, fresh in outputs if manifest_drifts(path, fresh)]
        for path in drifted:
            print(
                f"DRIFT: {path} differs from the registered operations; run just generate-operation-contract-manifest",
                file=sys.stderr,
            )
        if drifted:
            return 1
        for path, _ in outputs:
            print(f"OK: {path} matches the registered operations.")
        return 0
    for path, fresh in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, fresh, encoding=UTF_8)
        print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
