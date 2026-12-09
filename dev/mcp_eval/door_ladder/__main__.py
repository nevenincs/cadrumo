"""Probe the door ladder: ``python -m dev.mcp_eval.door_ladder [--package DIR] [--expect-green a,b]...``.

Writes one JSON report, prints it, and exits 1 when a rung failed or an
expected-green rung is not ``pass``. ``--expect-green`` may be repeated and
each value may name several rungs; every name given is gated.
``--k3-inverted`` declares that the stdio key door's launch must now be
refused; it is never inferred from the product.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .ladder import LadderRequest, default_run_directory, run_ladder
from .verdicts import UnknownRungError, gate_exit_code


def _names(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def main(arguments: list[str] | None = None) -> int:
    """Run the ladder once and return the gate's exit code."""
    parser = argparse.ArgumentParser(prog="python -m dev.mcp_eval.door_ladder", description=__doc__)
    parser.add_argument("--mode", choices=("harness", "attach"), default="harness")
    parser.add_argument("--run-dir", type=Path, help="the run's directory; a fresh one under .tmp/ by default")
    parser.add_argument("--json-out", type=Path, help="the report file; ladder.json in the run directory by default")
    parser.add_argument("--package", type=Path, help="a verified native package, for the keep-green rungs")
    parser.add_argument(
        "--expect-green",
        type=_names,
        action="extend",
        default=[],
        help="rungs that must pass, comma-separated; repeat to add more",
    )
    parser.add_argument(
        "--k3-inverted",
        action="store_true",
        help="the stdio key launch must be refused (declared from its inversion on)",
    )
    options = parser.parse_args(arguments)
    run_directory = default_run_directory() if options.run_dir is None else options.run_dir.resolve()
    run_directory.mkdir(parents=True, exist_ok=True)
    report = run_ladder(LadderRequest(options.mode, run_directory, options.package, options.k3_inverted))
    rendered = report.model_dump_json(indent=2)
    output = run_directory / "ladder.json" if options.json_out is None else options.json_out
    output.write_text(rendered + "\n", encoding="utf-8")
    sys.stdout.write(rendered + "\n")
    try:
        return gate_exit_code(report, options.expect_green)
    except UnknownRungError as error:
        sys.stderr.write(f"--expect-green names no rung of the catalogue: {error}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
