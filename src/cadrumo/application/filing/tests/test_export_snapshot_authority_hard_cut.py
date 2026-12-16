"""Hard-cut proof that declaration rendering is snapshot-owned."""

from __future__ import annotations

import inspect

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.prior_domiciliation_election import PriorDomiciliationElection
from ....domain.filing.software_identity import development_mock_software_identity
from ..export import export_draft
from .export_support import (
    approved_modelo_131_historical_registry_draft,
    export_schema_provider,
    typed_modelo_131_producer_snapshot,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


def test_snapshot_free_renderer_and_external_projection_arguments_are_unreachable() -> None:
    """The removed injection seam must stay absent from the exporter."""
    parameters = inspect.signature(export_draft).parameters
    assert "layout" not in parameters
    assert "projection_values" not in parameters
    assert "projection_mapping" not in parameters
    assert "projection_refs" not in parameters


def test_export_uses_the_selected_snapshot_owned_layout(tmp_path) -> None:
    """The public positive path selects its layout from the exact provider snapshot."""
    output_path = tmp_path / "modelo-131.txt"
    with bundled_indexed_authority().operation() as operation:
        result = export_draft(
            approved_modelo_131_historical_registry_draft(),
            output_path=output_path,
            producer_snapshot=typed_modelo_131_producer_snapshot(),
            product_software_identity=development_mock_software_identity(authority=operation),
            prior_domiciliation_election=PriorDomiciliationElection.KEEP,
            schema_provider=export_schema_provider(filing_year=2023, period="4T", modelos=("131",)),
            operation=operation,
        )

    assert result.output_path == output_path
    assert result.byte_size == len(output_path.read_bytes())
    assert result.byte_size > 0
