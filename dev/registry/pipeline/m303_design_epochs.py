"""The mapped Modelo 303 record designs in epoch order, read from the source catalogue."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Final

from cadrumo.core.resources.bundled_data import bundled_path

from ..compiler.loader import load_catalogue_file

__all__ = ["m303_design_source_refs"]

_M303_DESIGN_PREFIX: Final = "aeat-dr-303-"
_M303_MAPPING_ROOT: Final = Path(__file__).resolve().parents[1] / "mappings" / "modelo_303"


@cache
def m303_design_source_refs() -> tuple[str, ...]:
    """Return every Modelo 303 design whose epoch has an authored map, oldest first.

    A table of facts read from one design can name it by its place here, so the
    year of the design stays in the catalogue that declares it.
    """
    sources = load_catalogue_file(bundled_path("registry", "aeat", "legal", "iva.toml")).sources
    epochs = {
        str(source_ref): source.record_design_epoch
        for source_ref, source in sources.items()
        if str(source_ref).startswith(_M303_DESIGN_PREFIX)
        and source.record_design_epoch is not None
        and (_M303_MAPPING_ROOT / source.record_design_epoch).is_dir()
    }
    return tuple(sorted(epochs, key=lambda source_ref: epochs[source_ref]))
