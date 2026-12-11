"""Exercise native interpreter admission before any bundled Python code loads."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from pathlib import Path

from ..command_execution import CommandResult, run_command
from .build_directory import require_enrolled_build
from .build_paths import build_paths


def _installation_refusal(result: CommandResult) -> str | None:
    """Return the installation refusal code a host's last standard-error line names, if it is one."""
    lines = [line for line in result.stderr.splitlines() if line.strip()]
    try:
        document = json.loads(lines[-1]) if lines else None
    except json.JSONDecodeError:
        return None
    if not isinstance(document, dict) or set(document) != {"native_refusal", "subject"}:
        return None
    code = document["native_refusal"]
    return code if isinstance(code, str) else None


def check(executable: Path, contract_path: Path, *, scratch_root: Path) -> None:
    """A structural installation must never fall through to portable launch.

    A package the host cannot run is refused with the declared installation status and a
    machine-readable last line, never with a status CPython itself can exit with.
    """
    scratch_root = scratch_root.resolve(strict=True)
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    layout = contract["layout"]
    unavailable = contract["native_host"]["installation_unavailable"]
    with tempfile.TemporaryDirectory(prefix="cadrumo-launch-admission-", dir=scratch_root) as temporary:
        prefix = Path(temporary).resolve()
        storage = prefix / "storage"
        temporary_root = storage / "tmp"
        cache_root = storage / "cache"
        temporary_root.mkdir(parents=True)
        cache_root.mkdir(parents=True)
        package = prefix / layout["installation"]["versions"] / "1.0.0"
        package.mkdir(parents=True)
        manifest = package / layout["files"]["package_manifest"]
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text("{}", encoding="utf-8")
        target = package / executable.name
        shutil.copy2(executable, target)
        marker_path = prefix / layout["installation"]["marker"]
        marker_path.parent.mkdir(parents=True, exist_ok=True)
        marker = {
            "schema": layout["installation"]["schema"],
            **contract["installation_identity"],
            "platform": layout["platform"],
            "abi": layout["abi"],
            "launch_policy": "native",
            "publication": layout["installation"]["publication"],
        }

        def invoke(*arguments: str) -> CommandResult:
            # SDK loader settings belong to build tools; the application refuses
            # them before package admission, which is the subject of this check.
            environment = {key: value for key, value in os.environ.items() if not key.startswith(("LD_", "DYLD_"))}
            for key in tuple(environment):
                if key.upper() in {
                    "CADRUMO_STORAGE_ROOT",
                    "CADRUMO_TOOL_CACHE_DIR",
                    "XDG_CACHE_HOME",
                    "TEMP",
                    "TMP",
                    "TMPDIR",
                }:
                    environment.pop(key)
            environment.update(
                {
                    "CADRUMO_STORAGE_ROOT": str(storage),
                    "CADRUMO_TOOL_CACHE_DIR": str(cache_root),
                    "XDG_CACHE_HOME": str(cache_root),
                    "TEMP": str(temporary_root),
                    "TMP": str(temporary_root),
                    "TMPDIR": str(temporary_root),
                }
            )
            return run_command([str(target), *arguments], cwd=package, environment=environment)

        for present in (True, False):
            if present:
                marker_path.write_text(json.dumps(marker), encoding="utf-8")
            else:
                marker_path.unlink()
            for arguments in (("-c", "raise AssertionError"), ("--version",), ("-V",)):
                result = invoke(*arguments)
                if result.returncode != unavailable or _installation_refusal(result) != "package_unavailable":
                    raise RuntimeError(f"Native interpreter admission did not refuse {arguments!r}: {result!r}")

        marker.pop("publication")
        marker["launch_policy"] = "portable"
        marker_path.write_text(json.dumps(marker), encoding="utf-8")
        result = invoke("--version")
        if result.returncode != 0 or not result.stdout.startswith("CADRUMO "):
            raise RuntimeError(f"Explicit portable metadata admission failed: {result!r}")

        # Without its package manifest the program is not part of an installed package.
        manifest.unlink()
        for arguments in (("--version",), ("-c", "raise SystemExit(0)")):
            result = invoke(*arguments)
            if result.returncode != unavailable or _installation_refusal(result) != "installation_damaged":
                raise RuntimeError(f"A package without its manifest was not refused as damaged: {result!r}")


def main() -> None:
    """Check the exact CMake-built host selected by the test graph."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument(
        "--build", required=True, type=require_enrolled_build, help="The owning CMake binary directory."
    )
    arguments = parser.parse_args()
    paths = build_paths(arguments.build)
    paths["testing"].mkdir(parents=True, exist_ok=True)
    check(
        arguments.executable.resolve(strict=True),
        arguments.contract.resolve(strict=True),
        scratch_root=paths["testing"],
    )


if __name__ == "__main__":
    main()
