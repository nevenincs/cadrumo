"""Finite fixture authoring over real typed and atomic storage kernels."""

from __future__ import annotations

from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.foreign_assets.register import (
    ForeignAssetDeclarationEntry,
    ForeignAssetRegister,
    ForeignAssetRegisterEntry,
)
from .....domain.foreign_assets.tests.register_authoring import with_asset, with_declaration
from ..foreign_assets import ForeignAssetRegisterRepository


def register_asset(
    self: ForeignAssetRegisterRepository,
    entry: ForeignAssetRegisterEntry,
    *,
    authority: GovernedFactSource | None = None,
) -> ForeignAssetRegister:
    """Atomically add one asset; the document refuses a repeated ref or official identifier."""
    return self.mutate(lambda current: with_asset(current, entry), authority=authority)


def declare_foreign_asset(
    self: ForeignAssetRegisterRepository,
    entry: ForeignAssetDeclarationEntry,
    *,
    authority: GovernedFactSource | None = None,
) -> ForeignAssetRegister:
    """Atomically add one declaration; an unknown asset or a repeated key is refused."""
    return self.mutate(lambda current: with_declaration(current, entry), authority=authority)
