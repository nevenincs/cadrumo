"""A justificante brought as a local PDF is kept in encrypted custody, bytes and metadata, once."""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.justificante import JustificanteRepository
from cadrumo.adapters.persistence.profile.justificante_capture_snapshots import justificante_capture_snapshot_repository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.calculations.observations_repository import ObservationSourceKind
from cadrumo.application.live.justificante import derive_justificante_capture_snapshot_id
from cadrumo.application.modelo.filing_record_import_justificante import HeldJustificante
from cadrumo.application.modelo.reconciliation_parsing import reconciliation_evidence_parser
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.entrypoints.justificante_composition import build_held_justificante_custody
from cadrumo.tests.inventory import FIXTURES_DIR

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("operation")]


def test_a_held_receipt_is_kept_once_with_its_exact_bytes(operation: PinnedAuthorityOperation, tmp_path: Path) -> None:
    pdf_bytes = sorted((FIXTURES_DIR / "justificantes" / "130").glob("*-*.pdf"))[-1].read_bytes()
    justificante = reconciliation_evidence_parser().parse_justificante_bytes(pdf_bytes, operation=operation)
    receipt = HeldJustificante(justificante=justificante, pdf_bytes=pdf_bytes)

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        custody = build_held_justificante_custody(profile.bucket_id, operation)

        assert custody.keep(receipt) is True
        assert custody.keep(receipt) is False

        stored = JustificanteRepository(bucket_id=profile.bucket_id, objects=profile.repository).load(justificante.csv)
        assert stored is not None
        assert stored.source_pdf_sha256 == justificante.source_pdf_sha256
        snapshot = justificante_capture_snapshot_repository(profile.bucket_id, objects=profile.repository).load(
            derive_justificante_capture_snapshot_id(
                modelo=justificante.modelo,
                filing_year=justificante.period.filing_year,
                period=justificante.period,
                pdf_sha256=justificante.source_pdf_sha256,
                source_kind=ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE,
            )
        )
        assert snapshot.csv == justificante.csv
        assert snapshot.pdf_sha256 == justificante.source_pdf_sha256
        assert snapshot.source_kind is ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE
