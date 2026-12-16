"""Own finite fixture projections over real domain and storage kernels."""

from __future__ import annotations

from ..authority import ValidatedRegistryAuthority
from ..errors import RegistrySnapshotError


def project_filing_year(self: ValidatedRegistryAuthority, filing_year: int) -> int:
    """Project a filing year onto the authority's authored span."""
    support = self.catalogues.supported_filing_years
    if support is None:
        raise RegistrySnapshotError("the calculation registry declares no supported filing years")
    return support.projection_coordinate(filing_year)
