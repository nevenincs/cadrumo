"""Session-local cache for expensive committed justificante fixture parses."""

from __future__ import annotations

from pathlib import Path

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.authority_artifact import AuthorityGenerationPin
from .....domain.justificante.schema import Justificante
from ..parser import parse_justificante

_PARSED: dict[tuple[Path, AuthorityGenerationPin], Justificante] = {}


def parse_committed_justificante_fixture(pdf_path: Path, *, authority: PinnedAuthorityOperation) -> Justificante:
    """Parse an immutable committed fixture once per pytest process and authority generation."""
    key = (pdf_path, authority.pin())
    parsed = _PARSED.get(key)
    if parsed is None:
        parsed = _PARSED[key] = parse_justificante(pdf_path, authority=authority)
    return parsed
