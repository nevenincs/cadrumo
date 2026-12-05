"""The native relay includes the generated identity registered for error details."""

from __future__ import annotations

import json
import re

import pytest

from cadrumo.application.operations.error_detail import operation_error_detail_schema
from dev.paths import REPO_ROOT

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_PROTOCOL = REPO_ROOT / "native" / "application" / "src" / "person_operations" / "protocol.rs"
_SCHEMA = _PROTOCOL.with_name("error_detail_schema.json")
_INCLUDE = re.compile(r'const ERROR_DETAIL_SCHEMA: &str =\s*include_str!\("([^"\n]+)"\);')


def _included_schema(source: str, generated: str) -> object:
    matches = _INCLUDE.findall(source)
    assert len(matches) == 1, f"the relay includes the error-detail schema {len(matches)} times"
    assert matches[0] == _SCHEMA.name, "the relay includes the wrong error-detail schema"
    return json.loads(generated)


def test_the_relay_includes_the_published_error_detail_schema() -> None:
    assert _included_schema(_PROTOCOL.read_text(encoding="utf-8"), _SCHEMA.read_text(encoding="utf-8")) == (
        operation_error_detail_schema().model_dump(mode="json")
    )


def test_schema_drift_and_invalid_includes_are_detected() -> None:
    source = _PROTOCOL.read_text(encoding="utf-8")
    published = operation_error_detail_schema().model_dump(mode="json")
    drifted = {**published, "schema_fingerprint": "0" * 64}
    assert _included_schema(source, json.dumps(drifted)) != published
    with pytest.raises(AssertionError, match="schema 0 times"):
        _included_schema(source.replace("ERROR_DETAIL_SCHEMA:", "ERROR_DETAIL_ID:"), "{}")
    with pytest.raises(AssertionError, match="wrong error-detail schema"):
        _included_schema(source.replace(_SCHEMA.name, "other.json"), "{}")
    with pytest.raises(AssertionError, match="schema 2 times"):
        _included_schema(source + '\nconst ERROR_DETAIL_SCHEMA: &str = include_str!("error_detail_schema.json");', "{}")
