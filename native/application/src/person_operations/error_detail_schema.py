"""Produce the schema identity the native relay reads a stopped operation's detail under.

The runtime releases a refused or failed operation's recorded detail only to a
read that names the exact schema the product registers for it, its fingerprint
included. An identity copied by hand goes stale the moment the detail model
changes, and every read is then refused as a schema mismatch: the window can
no longer say why an operation stopped. The relay therefore reads the identity
from this file, which is produced from the registered detail model. Run with
the repository Python environment; --check fails when the file no longer
matches the model.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import cast

from cadrumo.application.operations.error_detail import operation_error_detail_schema


def document() -> dict[str, object]:
    """The registered error-detail schema identity, as the runtime compares it."""
    return cast(dict[str, object], operation_error_detail_schema().model_dump(mode="json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    target = Path(__file__).with_suffix(".json")
    rendered = json.dumps(document(), indent=2, sort_keys=True) + "\n"
    if args.check:
        if not target.is_file() or target.read_text(encoding="utf-8") != rendered:
            raise SystemExit("The error-detail schema identity is stale; regenerate it before the Rust relay tests")
        sys.stdout.write("The error-detail schema identity matches the registered detail model\n")
    else:
        target.write_text(rendered, encoding="utf-8", newline="\n")
