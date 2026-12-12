"""The refusal of a profile store whose stored records still await their indexes."""

from __future__ import annotations

from ....core.errors.hierarchy import CadrumoError


class ProfileStoreNeedsUpgradeError(CadrumoError):
    """A read found stored records that no index names yet.

    Bringing such a store to the current layout rewrites it, and a read never
    writes: the upgrade runs once when the profile is opened, and until it
    has succeeded the affected records are refused instead of presented in
    part.
    """

    def __init__(self, *, store: str) -> None:
        """Name the affected store; no stored value is carried."""
        super().__init__("the profile store needs its upgrade before it can be read", context={"store": store})


__all__ = ["ProfileStoreNeedsUpgradeError"]
