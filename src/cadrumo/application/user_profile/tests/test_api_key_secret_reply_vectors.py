"""The key acts' secret reply vectors the native readers test against are what the runtime writes today."""

from __future__ import annotations

import json

import pytest

from .api_key_secret_reply_vector_source import VECTORS_PATH, main, render

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_the_vectors_file_is_fresh_output_of_the_runtime_models() -> None:
    assert VECTORS_PATH.read_text(encoding="utf-8") == render()
    assert main(["--check"]) == 0


def test_each_reply_announces_exactly_the_secret_frame_that_follows_it() -> None:
    vectors = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
    for act in ("add", "display"):
        vector = vectors[act]
        assert vector["projected"]["secret_byte_count"] == len(vector["secret"].encode("utf-8"))
        secret = json.loads(vector["secret"])
        assert secret["kind"] == "api_key"
        assert secret["key_id"] == vector["key_id"]
        assert sorted(secret["configurations"]) == ["claude_code", "codex", "cursor"]
