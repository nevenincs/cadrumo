"""Real-byte proofs for the declaration export post-write tripwire."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.modelo import Modelo
from ....core.prior_domiciliation_election import PriorDomiciliationElection
from ....domain.calculations.export_field_kind import CasillaFieldKind
from ....domain.calculations.registry.export_parse import parse_export_payload
from ....domain.calculations.registry.schema_exports import ExportRecordDefinition
from ....domain.filing.errors import FilingExportError
from ....domain.filing.software_identity import development_mock_software_identity
from ..export import export_draft
from ..export_verification import (
    DeclaracionExportResult,
    DeclaracionVerifyVerdict,
    verify_export,
    verify_written_export,
)
from ..producer_snapshot import FilingProducerSnapshot, GeneralFilingProfileFacts, build_filing_producer_snapshot
from ..runtime import RegistrySchemaAccessor
from .export_support import (
    approved_modelo_131_historical_registry_draft,
    export_schema_provider,
    typed_producer_snapshot,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


def _modelo_131_snapshot() -> FilingProducerSnapshot:
    base = typed_producer_snapshot()
    return build_filing_producer_snapshot(
        modelo=Modelo("131"),
        taxpayer_tax_id=base.taxpayer_tax_id,
        taxpayer_identity=base.taxpayer_identity,
        presenter=base.presenter,
        model_profile=GeneralFilingProfileFacts(),
        elections=base.elections,
        amendment_evidence=base.amendment_evidence,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=pinned_operation_for_tests(),
    )


def _export_modelo_131(output_path: Path) -> tuple[DeclaracionExportResult, RegistrySchemaAccessor]:
    provider = export_schema_provider(filing_year=2023, period="4T", modelos=("131",))
    with bundled_indexed_authority().operation() as operation:
        receipt = export_draft(
            approved_modelo_131_historical_registry_draft(),
            output_path=output_path,
            producer_snapshot=_modelo_131_snapshot(),
            product_software_identity=development_mock_software_identity(authority=operation),
            prior_domiciliation_election=PriorDomiciliationElection.KEEP,
            schema_provider=provider,
            operation=operation,
        )
    return receipt, provider


def test_export_draft_returns_only_after_the_written_bytes_match_the_draft(tmp_path: Path) -> None:
    output_path = tmp_path / "modelo-131.txt"
    receipt, provider = _export_modelo_131(output_path)

    with bundled_indexed_authority().operation() as operation:
        verification = verify_export(
            approved_modelo_131_historical_registry_draft(),
            file_path=output_path,
            schema_provider=provider,
            operation=operation,
        )

    assert verification.verdict is DeclaracionVerifyVerdict.MATCH
    assert verification.file_sha256 == receipt.file_sha256
    assert receipt.byte_size == output_path.stat().st_size


def test_post_write_tripwire_refuses_real_casilla_drift_and_preserves_the_artifact(tmp_path: Path) -> None:
    output_path = tmp_path / "modelo-131.txt"
    _, provider = _export_modelo_131(output_path)
    draft = approved_modelo_131_historical_registry_draft()
    layout = provider.get_subview("131").export_layouts[0]
    payload = output_path.read_bytes()
    parsed = parse_export_payload(
        layout,
        payload,
        sources=provider.sources,
    )
    casilla = next(value for value in parsed.casillas if value.casilla_id == "03")
    record = next(record for record in layout.records if record.id == casilla.record_id)
    field = next(field for field in record.fields if field.id == casilla.field_id)
    assert field.offset is not None
    assert field.length is not None
    # Assert the PROPERTY, not the position. The record is already resolved by
    # id from the parsed casilla above, so pinning it to records[0] added
    # nothing about correctness and broke the moment an envelope_header record
    # was prepended to this layout: index 0 became the envelope while casilla 03
    # still lives on the data page, which is what this tripwire is about.
    assert record.record_type == "page_1"

    # A field offset is RECORD-relative, so it must be rebased onto the record's
    # own start in the payload. Slicing the file at field.offset - 1 silently
    # assumed this record opens the file, which stopped being true the moment an
    # envelope_header record was prepended: the slice then read the envelope's
    # blanks instead of the casilla. Mirror the parser's own walk -- records in
    # `order`, each consuming the extent its fields declare.
    def _record_extent(candidate: ExportRecordDefinition) -> int:
        # offset and length are both optional on the model: a field that declares
        # neither occupies no span and cannot extend the record.
        extents = [
            item.offset - 1 + item.length
            for item in candidate.fields
            if item.offset is not None and item.length is not None
        ]
        if not extents:
            message = "export record declares no positioned field, so its extent is unmeasurable"
            raise AssertionError(message)
        return max(extents)

    assert layout.filing_envelope is not None
    record_start = layout.filing_envelope.prefix_extent + sum(
        _record_extent(earlier) for earlier in layout.records if earlier.order < record.order
    )
    start = record_start + field.offset - 1
    end = start + field.length
    original = payload[start:end]
    assert original == casilla.raw.encode(record.encoding)
    replacement = original[:-1] + (b"1" if original[-1:] != b"1" else b"2")
    output_path.write_bytes(payload[:start] + replacement + payload[end:])

    with bundled_indexed_authority().operation() as operation:
        verification = verify_export(draft, file_path=output_path, schema_provider=provider, operation=operation)
    assert verification.verdict is DeclaracionVerifyVerdict.DRIFT
    assert verification.mismatched_casilla_ids == ("03",)

    # Assert the refusal's STRUCTURED context, not its rendered prose. The
    # message became a translation key when the export refusals were localised,
    # so a regex over English text pinned a presentation detail while the
    # contract -- that the refusal names the drifted casilla -- lives in the
    # context and survives translation.
    with (
        pytest.raises(FilingExportError) as refusal,
        bundled_indexed_authority().operation() as operation,
    ):
        verify_written_export(draft, file_path=output_path, schema_provider=provider, operation=operation)
    assert refusal.value.translated_message == ("application.filing.export.errors.post_write_verification_refused")
    context = refusal.value.context
    assert context is not None, "the refusal must carry the context that names the drifted casilla"
    assert context["mismatched_casilla_ids"] == ("03",)

    assert output_path.read_bytes() != payload


def test_export_draft_itself_refuses_a_real_renderer_parser_disagreement(tmp_path: Path) -> None:
    """The call from ``export_draft`` is load-bearing, not merely structural.

    The production renderer writes every ordinary record once. The production
    parser skips an optional record unless a literal or discriminator identifies
    it. A valid registry object containing only an optional casilla record is
    therefore an honest incompatible artefact path: render succeeds, parse
    refuses the trailing bytes, and the post-write tripwire must prevent a
    receipt from escaping.
    """
    base = export_schema_provider(filing_year=2023, period="4T", modelos=("131",))
    subview = base.get_subview("131")
    original_layout = subview.export_layouts[0]
    casilla_field = next(
        field
        for record in original_layout.records
        for field in record.fields
        if field.kind is CasillaFieldKind.CASILLA and field.casilla_id == "03"
    )
    incompatible_record = original_layout.records[0].model_copy(
        update={
            "id": "post-write-incompatible-record",
            "required": False,
            "repeat": None,
            "binding_record": None,
            "discriminator": None,
            "fields": (casilla_field.model_copy(update={"offset": 1}),),
        },
    )
    incompatible_layout = original_layout.model_copy(
        update={"id": "post-write-incompatible-layout", "records": (incompatible_record,), "filing_envelope": None},
    )
    # export_draft selects its layout from the SNAPSHOT and render_filing_layout
    # asserts snapshot ownership by identity, so the doctored layout has to be
    # the very object the snapshot's revision carries -- doctoring the subview
    # alone would no longer reach the renderer at all.
    base_snapshot = base.get_snapshot("131")
    incompatible_snapshot = base_snapshot.model_copy(
        update={
            "revision": base_snapshot.revision.model_copy(
                update={"export_layouts": (incompatible_layout,)},
            ),
        },
    )
    provider = RegistrySchemaAccessor(
        collections=base.collections,
        subviews={
            **base.subviews,
            "131": replace(
                subview,
                export_layout_ids=(incompatible_layout.id,),
                export_layouts=(incompatible_layout,),
                completeness_manifest=None,
            ),
        },
        snapshots={**base.snapshots, "131": incompatible_snapshot},
    )
    output_path = tmp_path / "incompatible-modelo-131.txt"

    with (
        pytest.raises(
            FilingExportError, match=re.escape("application.filing.export.errors.post_write_verification_refused")
        ),
        bundled_indexed_authority().operation() as operation,
    ):
        export_draft(
            approved_modelo_131_historical_registry_draft(),
            output_path=output_path,
            producer_snapshot=_modelo_131_snapshot(),
            schema_provider=provider,
            operation=operation,
        )

    assert output_path.is_file()
    assert output_path.stat().st_size > 0


def test_post_write_tripwire_types_an_unreadable_existing_path_as_missing(tmp_path: Path) -> None:
    provider = export_schema_provider(filing_year=2023, period="4T", modelos=("131",))
    draft = approved_modelo_131_historical_registry_draft()
    incompatible_path = tmp_path / "directory-not-a-declaration"
    incompatible_path.mkdir()

    with bundled_indexed_authority().operation() as operation:
        verification = verify_export(draft, file_path=incompatible_path, schema_provider=provider, operation=operation)
    assert verification.verdict is DeclaracionVerifyVerdict.MISSING

    with (
        pytest.raises(
            FilingExportError, match=re.escape("application.filing.export.errors.post_write_verification_refused")
        ),
        bundled_indexed_authority().operation() as operation,
    ):
        verify_written_export(draft, file_path=incompatible_path, schema_provider=provider, operation=operation)

    assert incompatible_path.is_dir()
