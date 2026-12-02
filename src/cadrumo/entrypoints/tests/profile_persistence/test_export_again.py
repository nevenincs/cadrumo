"""Exporting an unchanged verified declaration again writes the file again.

The desktop's save dialog asks before it names a file that already exists, so
the window sends the replace choice with every export. An export after the
export archive, and an export again onto the file an earlier export wrote,
must both publish the filing file; without the replace choice the existing
file is refused, and the refusal's served words name the file and the cause.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from cadrumo.adapters.persistence.profile.tests.modelo_export_support import (
    export_taxpayer_profile,
    isolated_backend,
    seed_profile,
    seed_revision,
)
from cadrumo.application.filing.export_verification import FilingExportValidatedPayload
from cadrumo.application.modelo.export import export_modelo_revision
from cadrumo.application.modelo.export_contracts import ModeloExportCommand, ModeloExportResult
from cadrumo.application.modelo.export_sink import ModeloExportOutputPathError
from cadrumo.application.operations.error_detail import build_operation_error_detail
from cadrumo.core.casilla_id import validated_casilla_id
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.ids import BindingId
from cadrumo.domain.modelos.calculation_revision import CalculationRevisionState

__all__ = ["isolated_backend"]

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_SURFACE = "export again test"
_FILING_YEAR = 2026
# A synthetic third quarter: 1000.00 of income, no expenses and no earlier
# payments give a 200.00 pago fraccionado to pay.
_INPUTS = {
    validated_casilla_id("01", surface=_SURFACE): "1000.00",
    validated_casilla_id("gastos-deducibles-previos", surface=_SURFACE): "0.00",
}
_BINDINGS: dict[BindingId, str] = {
    "modelo-130-estimacion-directa-modalidad": "directa_normal",
    "modelo-130-pagos-fraccionados-anteriores": "0",
    "modelo-130-resultados-negativos-anteriores": "0",
    "irpf.previous_year_economic_activity_net_income": "0",
}
_RESULT = {validated_casilla_id("19", surface=_SURFACE): Decimal("200.00")}
_CLOCK = datetime(_FILING_YEAR, 10, 10, 12, tzinfo=UTC)


class _ArchivedPayload:
    """The in-memory destination the export archive hands the filing bytes to."""

    def __init__(self) -> None:
        self.payload: FilingExportValidatedPayload | None = None

    def consume_validated_payload(self, payload: FilingExportValidatedPayload) -> None:
        self.payload = payload


def _export(
    operation: PinnedAuthorityOperation,
    *,
    bucket_id: str,
    revision_id: str,
    output_path: Path,
    replace_existing: bool = False,
    archived: _ArchivedPayload | None = None,
) -> ModeloExportResult:
    return export_modelo_revision(
        ModeloExportCommand(
            calculation_revision_id=revision_id,
            output_path=output_path,
            actor="operator",
            replace_existing=replace_existing,
        ),
        workflow_profile=export_taxpayer_profile(),
        export_ports=modelo_export_ports_for_test(bucket_id=bucket_id),
        clock=_CLOCK,
        operation=operation,
        payload_consumer=archived,
    )


def _exported_events(bucket_id: str) -> int:
    history = modelo_export_ports_for_test(bucket_id=bucket_id).bucket_event.load()
    return len(history.for_bucket(bucket_id, event_types=(BucketEventType.MODELO_EXPORTED,)))


def test_an_unchanged_declaration_exports_again_after_its_archive_and_over_its_earlier_file(
    isolated_backend: None,
    tmp_path: Path,
) -> None:
    with bundled_indexed_authority().operation() as operation:
        bucket_id = seed_profile(profile_overrides={"irpf.estimation_regime": "directa_normal"})
        _, revision_id = seed_revision(
            bucket_id=bucket_id,
            state=CalculationRevisionState.VERIFICADO_COMPLETO,
            modelo="130",
            filing_year=_FILING_YEAR,
            period="3T",
            input_values_by_casilla_id=dict(_INPUTS),
            binding_overrides=dict(_BINDINGS),
            casilla_values=dict(_RESULT),
        )
        archived = _ArchivedPayload()
        _export(
            operation,
            bucket_id=bucket_id,
            revision_id=revision_id,
            output_path=tmp_path / "modelo-130.zip",
            archived=archived,
        )
        assert archived.payload is not None

        filing_file = tmp_path / "modelo-130.boe"
        first = _export(operation, bucket_id=bucket_id, revision_id=revision_id, output_path=filing_file)
        written = filing_file.read_bytes()
        assert first.byte_size == len(written)

        # The same file again, as the save dialog confirmed replacing it.
        filing_file.write_bytes(b"an earlier copy")
        again = _export(
            operation,
            bucket_id=bucket_id,
            revision_id=revision_id,
            output_path=filing_file,
            replace_existing=True,
        )
        assert filing_file.read_bytes() == written
        assert again.file_sha256 == first.file_sha256
        recorded = _exported_events(bucket_id)

        # Without the replace choice the existing file is kept and refused,
        # in words that name the file and why.
        with pytest.raises(ModeloExportOutputPathError) as refused:
            _export(operation, bucket_id=bucket_id, revision_id=revision_id, output_path=filing_file)
        assert filing_file.read_bytes() == written
        assert _exported_events(bucket_id) == recorded

    detail = build_operation_error_detail(refused.value)
    assert detail is not None
    assert detail.error_code == "REFUSED_MODELO_EXPORT_OUTPUT_PATH"
    assert detail.refusal_words is not None
    assert str(filing_file) in detail.refusal_words
    assert "existing file" in detail.refusal_words
