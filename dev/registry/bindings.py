"""Measure authored and executable binding-route signal without running tests."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from cadrumo.core.storage_environment import resolve_storage_path
from dev.paths import TEMP_ROOT
from dev.registry.binding_signal.common import required_mapping, stable_dump
from dev.registry.binding_signal.consumer_audit import audit_consumers
from dev.registry.binding_signal.report import blocking_findings, build_report, summary
from dev.registry.binding_signal.revision_audit import audit_revisions
from dev.registry.binding_signal.sources import collect_inputs
from dev.temporary_output import resolve_temporary_output

SIGNAL_FILE_NAME = "binding-signal.json"


def audit(root: Path) -> dict[str, object]:
    """Return the complete advisory binding inventory and reverse-route signal."""
    from dev.registry.identifier_edition import edition_token_in_identifier

    inputs = collect_inputs(root)
    revisions = audit_revisions(inputs, edition_token_in_identifier)
    consumers = audit_consumers(inputs, revisions)
    return build_report(inputs, revisions, consumers)


def default_signal_output(*, now: datetime | None = None) -> Path:
    """Return where the detailed artifact goes when no ``--output`` is given.

    A test run names its artifact directory through ``CADRUMO_DEV_ARTIFACTS_DIR``; a direct
    invocation writes a collision-resistant child of the owning checkout's ``.tmp/``, never
    the application storage root.
    """
    artifacts = os.environ.get("CADRUMO_DEV_ARTIFACTS_DIR", "").strip()
    if artifacts:
        return resolve_storage_path(artifacts) / SIGNAL_FILE_NAME
    started = now or datetime.now().astimezone()
    run = f"{started:%H%M%S}-{os.getpid()}-{uuid4().hex[:8]}"
    directory = TEMP_ROOT / f"{started:%Y-%m-%d}-registry-bindings" / run
    return resolve_temporary_output(override=directory) / SIGNAL_FILE_NAME


def main() -> int:
    """Measure bindings, persist the detailed artifact, and print one summary envelope."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help=(
            "Detailed JSON destination; defaults to the run's artifact directory under the just command, "
            "otherwise to a new folder under the checkout's .tmp/."
        ),
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 when actionable error findings exist; default findings are advisory.",
    )
    args = parser.parse_args()
    root = args.root.resolve()
    if args.output is None:
        output = default_signal_output()
    else:
        output = args.output if args.output.is_absolute() else root / args.output
    try:
        payload = audit(root)
        stable_dump(output, payload)
        report_summary = summary(payload, output)
        print(json.dumps(report_summary, ensure_ascii=False, sort_keys=True))
        summary_data = required_mapping(payload["summary"], context="audit summary")
        processing_error = summary_data["classification"] == "processing_error"
        actionable_errors = bool(blocking_findings(payload))
        if processing_error:
            return 2
        if args.strict and actionable_errors:
            return 1
        return 0
    except Exception as exc:
        failure = {
            "schema_version": "binding-signal-summary.v3",
            "output": output.resolve().as_posix(),
            "summary": {
                "classification": "processing_error",
                "exception_type": type(exc).__name__,
                "message": str(exc),
            },
        }
        print(json.dumps(failure, ensure_ascii=False, sort_keys=True))
        return 2


if __name__ == "__main__":
    sys.exit(main())
