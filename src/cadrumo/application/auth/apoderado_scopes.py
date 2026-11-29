"""The representation scopes a person can grant, said in the operator's language.

The published apoderamientos catalogue owns which scopes exist; this module owns
the one rule that turns a scope code into the words every surface shows for it,
so a command line listing, the paged flow and a desktop status read say the
same thing for the same scope.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...domain.auth.apoderamientos.catalogue import ApoderamientosCatalogue


def apoderado_scope_label_key(code: str) -> str:
    """The catalogue key of a scope code's words."""
    return f"cli.config.auth.apoderado.scope.{code.lower()}"


class ApoderadoScopeLabelSnapshot(BaseModel):
    """One grantable scope: its catalogue code and its words."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    code: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=256)


class ApoderadoScopeCatalogueSnapshot(BaseModel):
    """Every scope of the pinned catalogue, in catalogue order, said in ``language``."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    catalogue_version: str = Field(min_length=1)
    language: OutputLanguage
    scopes: tuple[ApoderadoScopeLabelSnapshot, ...]


def apoderado_scope_catalogue(
    catalogue: ApoderamientosCatalogue, language: OutputLanguage
) -> ApoderadoScopeCatalogueSnapshot:
    """``catalogue``'s scopes with their words in ``language``."""
    return ApoderadoScopeCatalogueSnapshot(
        catalogue_version=catalogue.catalogue_version,
        language=language,
        scopes=tuple(
            ApoderadoScopeLabelSnapshot(
                code=scope.code, label=tr(apoderado_scope_label_key(scope.code), locale=language.value)
            )
            for scope in catalogue.scopes
        ),
    )


__all__ = [
    "ApoderadoScopeCatalogueSnapshot",
    "ApoderadoScopeLabelSnapshot",
    "apoderado_scope_catalogue",
    "apoderado_scope_label_key",
]
