"""Published authority lease shared by test-only calculation helpers."""

from __future__ import annotations

import atexit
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
    operation = _LEASE_CONTEXT.run(_enter_published_authority_operation)
    # The lease's governed-fact token belongs to the private context; left to the
    # collector at shutdown it would be reset from another context and refused.
    atexit.register(_release_published_authority_operation)
    return operation


def _release_published_authority_operation() -> None:
    pinned_operation_for_tests.cache_clear()
    _LEASE_CONTEXT.run(_LEASES.close)
