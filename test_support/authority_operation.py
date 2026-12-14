"""Published authority lease shared by test-only calculation helpers."""

from __future__ import annotations

import contextvars
from contextlib import ExitStack
from functools import cache

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority

_LEASES = ExitStack()
_LEASE_CONTEXT = contextvars.copy_context()


def _enter_published_authority_operation() -> PinnedAuthorityOperation:
    return _LEASES.enter_context(bundled_indexed_authority().operation())


@cache
def pinned_operation_for_tests() -> PinnedAuthorityOperation:
    """Return one published authority pin for tests that exercise formula APIs directly."""
    return _LEASE_CONTEXT.run(_enter_published_authority_operation)
