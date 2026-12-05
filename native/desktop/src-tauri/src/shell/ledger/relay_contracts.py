"""Produce the shipped contract facts for the desktop Ledger relay tests.

The projection contains the write, review and subject facts for every Ledger
definition in the desktop host's closed admission list. Both that list and
its frontend mirror must match the shipped Ledger family after accounting for
the three protected document routes whose desktop counterparts use native
file tokens. Run with the repository Python environment. No runtime, profile
or application build is required.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from cadrumo.application.operations.capabilities import OperationRequestStoragePolicy, OperationSensitiveInputPolicy
from cadrumo.application.operations.contract_manifest import (
    OperationContractManifestV1,
    load_operation_contract_manifest,
)

_HOST_ADMISSION = Path(__file__).with_name("admitted.rs")
_HOST_LIST = re.compile(r"(?m)^const ADMITTED: &\[\(&str, Kind\)\] = &\[([^\]]*)\];")
_HOST_ENTRY = re.compile(r'\("([^"]+)", (?:Read|Write|Review)\),')
_FRONTEND_MIRROR = Path(__file__).resolve().parents[4] / "frontend" / "src" / "shell" / "ledger.ts"
_MIRROR_LIST = re.compile(r"(?m)^export const LEDGER_DEFINITIONS = \[([^\]]*)\] as const;")
_MIRROR_ENTRY = re.compile(r'"([^"]+)",')

# 2026-10-23-desktop-ledger-editor-adr specifies native path-token custody.
# The counterparts below resolve picked file tokens through PATH_FIELDS in
# mod.rs. The stream routes instead require a protected document submission.
_STREAM_PATH_COUNTERPARTS = {
    "ledger.evidence.add-stream": "ledger.evidence.add",
    "ledger.import-stream": "ledger.import",
    "ledger.invoice.import-stream": "ledger.invoice.import",
}


def documents(manifest: OperationContractManifestV1) -> dict[str, dict[str, object]]:
    """Project the shipped contracts for the desktop path."""
    for stream_id, path_id in _STREAM_PATH_COUNTERPARTS.items():
        stream = manifest.entries.get(stream_id)
        if (
            stream is None
            or not stream.contract.ephemeral_secret_required
            or stream.contract.request_storage != OperationRequestStoragePolicy.SECURE_REFERENCE
            or stream.contract.sensitive_input != OperationSensitiveInputPolicy.SECURE_REFERENCE
        ):
            raise SystemExit(f"{stream_id} must require an ephemeral secret and secure-reference storage")
        path = manifest.entries.get(path_id)
        if path is None or path.contract.ephemeral_secret_required:
            raise SystemExit(f"{stream_id} requires a shipped desktop path counterpart ({path_id})")

    operations: dict[str, object] = {}
    for definition_id, entry in manifest.entries.items():
        if not definition_id.startswith("ledger.") or definition_id in _STREAM_PATH_COUNTERPARTS:
            continue
        contract = entry.contract
        subject = contract.subject_reference
        operations[definition_id] = {
            "may_write": contract.may_change_records(),
            "review": any(kind.value == "review" for kind in contract.interaction_kinds),
            "subject": {"kind": subject.kind.value, "path": list(subject.payload_path)},
        }
    return {"operations": operations}


def _check_ids(path: Path, list_pattern: re.Pattern[str], entry_pattern: re.Pattern[str], expected: list[str]) -> None:
    """Check a literal admission list, including its order and uniqueness."""
    found = list_pattern.search(path.read_text(encoding="utf-8"))
    if found is None:
        raise SystemExit(f"{path.name} declares no Ledger admission list")
    entries = found.group(1)
    if entry_pattern.sub("", entries).strip():
        raise SystemExit(f"{path.name} contains an unrecognized Ledger admission entry")
    listed = entry_pattern.findall(entries)
    if listed != expected:
        missing = sorted(set(expected) - set(listed))
        extra = sorted(set(listed) - set(expected))
        raise SystemExit(
            f"{path.name} must match the desktop Ledger projection in sorted order without duplicates "
            f"(missing: {missing}, extra: {extra})"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    target = Path(__file__).with_suffix(".json")
    produced = documents(load_operation_contract_manifest())
    expected = sorted(produced["operations"])
    _check_ids(_HOST_ADMISSION, _HOST_LIST, _HOST_ENTRY, expected)
    _check_ids(_FRONTEND_MIRROR, _MIRROR_LIST, _MIRROR_ENTRY, expected)
    rendered = json.dumps(produced, indent=2, sort_keys=True) + "\n"
    if args.check:
        if target.read_text(encoding="utf-8") != rendered:
            raise SystemExit("Ledger relay contracts are stale; regenerate before running the Rust ledger tests")
        sys.stdout.write("Ledger relay contracts match the desktop host and frontend admission lists\n")
    else:
        target.write_text(rendered, encoding="utf-8", newline="\n")
