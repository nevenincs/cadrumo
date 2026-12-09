"""The packaged command-line launcher hands an inherited secret descriptor to the CLI it starts.

The venv console script is proven by the acceptance tests; the staged package's
own launcher is a different program, so it is run here against the stage. A
``{}`` secret on the descriptor it is given must be read and refused for its
missing fields, and the same launch naming a descriptor the child never held
must be refused for that descriptor: what a launcher that drops it would leave
the CLI. Values are synthetic and no profile is created.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Final

from cadrumo.tests.subprocess_cli import subprocess_cli_env
from dev.acceptance.secret_descriptor import UNGIVEN_DESCRIPTOR_OFFSET, launcher_secret_refusal

#: A cold CLI start behind its launcher, on a busy host.
_LAUNCHER_TIMEOUT_SECONDS: Final = 180

#: The refusal of a well-formed secret without the passphrase fields.
_READ_REFUSAL: Final[dict[str, object]] = {"expected_fields": "passphrase, passphrase_confirmation"}


def main(argv: list[str] | None = None) -> int:
    """Run the staged launcher twice; exit 1 when either refusal is not the expected one."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True, help="the staged package's aeat launcher")
    parser.add_argument("--work", type=Path, required=True, help="a directory under the build tree for this run")
    parser.add_argument("--storage-variable", required=True, help="the variable naming the package's storage root")
    args = parser.parse_args(argv)
    launcher = args.launcher.resolve(strict=True)
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    environment = subprocess_cli_env(
        strip_prefixes=("AEAT_", "PYTEST_", "CADRUMO_"),
        extra={args.storage_variable: str(work / "storage"), "CADRUMO_OUTPUT_LANGUAGE": "en"},
    )

    def refusal(descriptor_offset: int) -> dict[str, object]:
        return launcher_secret_refusal(
            launcher,
            descriptor_offset=descriptor_offset,
            cwd=work,
            env=environment,
            timeout=_LAUNCHER_TIMEOUT_SECONDS,
        )

    read = refusal(0)
    if read != _READ_REFUSAL:
        print(f"{launcher} did not hand the descriptor to the CLI: {read}", file=sys.stderr)
        return 1
    ungiven = refusal(UNGIVEN_DESCRIPTOR_OFFSET)
    if set(ungiven) != {"descriptor"}:
        print(f"{launcher} did not refuse a descriptor it was never given: {ungiven}", file=sys.stderr)
        return 1
    print(f"The packaged launcher {launcher} hands its inherited secret descriptor to the CLI")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
