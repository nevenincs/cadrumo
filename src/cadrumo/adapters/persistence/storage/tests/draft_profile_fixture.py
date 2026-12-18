"""Canonical runtime-profile fixture for extraction-draft store test flows."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from .secure_sql import TestRuntimeProfile, isolated_runtime_profile

_BUCKET_ID = "22222222-2222-4222-8222-222222222222"


@pytest.fixture(name="profile")
def draft_profile(tmp_path: Path) -> Iterator[TestRuntimeProfile]:
    """Provide the real bucket-backed profile the extraction-draft store tests use."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as resolved:
        yield resolved


__all__ = ["draft_profile"]
