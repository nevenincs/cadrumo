"""Helpers for exercising provider detection with an operation in tests."""

from __future__ import annotations

from pathlib import Path

from ......domain.calculations.registry.authority import bundled_indexed_authority
from ..base import FinancialProvider
from ..detection import detect_provider


def detect_provider_with_test_operation(path: Path) -> FinancialProvider | None:
    """Detect one source inside a short-lived pinned operation."""
    with bundled_indexed_authority().operation() as operation:
        return detect_provider(path, operation=operation)
