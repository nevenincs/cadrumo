"""Encrypted roundtrip coverage for ledger filing evidence."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from .....application.calculations.tests.filing_evidence import general_m303_filing_evidence
from .....core.casilla_id import CasillaId, validated_casilla_id
from .....core.period import Period
from .....domain.calculations.registry.bindings import CasillaObservation
from .....domain.calculations.registry.schema_references import RegistrySnapshotRef
from .....domain.modelos.calculation_repository import CalculationRevisionPersistenceError
from .....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from .....domain.modelos.codes import ModeloCode
from .....domain.modelos.ledger_filing_snapshot import LedgerEvidenceRow, LedgerFilingEvidence, ManualFactBasisEntry
from .....domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, derive_work_unit_id
from ...storage.sql.secure_objects import SecureObjectRepository
from ..modelos_calculation import CalculationRevisionCatalogueRepository
from ..modelos_work_units import WorkUnitCatalogueRepository
from .calculation_catalogue_tamper_support import rewrite_stored_revision_catalogue
from .ledger_action_persistence_support import (
    BUCKET_ID as SECURE_OBJECTS_BUCKET_ID,
)
from .secure_objects_fixture import secure_objects

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_NOW = datetime(2026, 6, 3, 14, 0, tzinfo=UTC)
#: The ``secure_objects`` fixture is scoped to this bucket; parents must live in it.
_BUCKET_ID = SECURE_OBJECTS_BUCKET_ID
_TX_ID = "c" * 64


_EVIDENCE_CASILLA: CasillaId = validated_casilla_id("00501")
_LEGAL_REFS = ("ley-37-1992:art-99",)
_SOURCE_REFS = ("boe-modelo-303-2025-form",)
_REGISTRY_SNAPSHOT_REF = RegistrySnapshotRef(
    modelo="303",
    revision_id="2022",
    modelo_year=2026,
    period="1T",
)

__all__ = ["secure_objects"]


@pytest.fixture
def bucket_id() -> str:
    return _BUCKET_ID


def _evidence() -> LedgerFilingEvidence:
    return LedgerFilingEvidence(
        snapshot_fingerprint="b" * 64,
        rows=(
            LedgerEvidenceRow(
                transaction_id=_TX_ID,
                fingerprint="a" * 64,
                booked_date="2026-01-31",
                value_date="2026-02-01",
                amount=Decimal("121.00"),
                currency="EUR",
                direction="outgoing",
                business_classification="mixed",
                business_pct=Decimal("0.75"),
                taxable_base=Decimal("100.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("21.00"),
                iva_category="domestic_general",
                category_id="office-supplies",
                irpf_category="professional-services",
                counterparty_country="DE",
                fx_rate=Decimal("1.08"),
                value_in_eur=Decimal("112.04"),
                lifecycle_state="active",
                counterparty="Proveedor SL",
                description="Compra material oficina",
                purchase_invoice_evidence_id="purchase-evidence-1",
                invoice_id="invoice-1",
                attachment_ids=("attachment-1",),
                document_link_ids=("drive-doc-1",),
                legal_refs=_LEGAL_REFS,
                source_refs=_SOURCE_REFS,
            ),
        ),
        manual_entries=(
            ManualFactBasisEntry(
                casilla_id=_EVIDENCE_CASILLA,
                value="140000.00",
                kind="casilla_input",
                note="resultado contable",
                legal_refs=_LEGAL_REFS,
                source_refs=_SOURCE_REFS,
            ),
        ),
        captured_at=_NOW,
    )


def _seed_parent_work_unit(secure_objects: SecureObjectRepository) -> None:
    """Persist the WorkUnit every saved revision must belong to."""
    period = Period.from_year_and_code(2026, "1T")
    work_unit = WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET_ID,
            modelo="303",
            filing_year=2026,
            period=period,
            revision_id="2022",
        ),
        bucket_id=_BUCKET_ID,
        modelo=ModeloCode("303"),
        filing_year=2026,
        period=period,
        revision_id="2022",
        name="303-2026-1T",
        created_at=_NOW,
        updated_at=_NOW,
    )
    WorkUnitCatalogueRepository(objects=secure_objects).save(
        WorkUnitCatalogue(work_units={work_unit.work_unit_id: work_unit}),
    )


def _revision(evidence: LedgerFilingEvidence | None, *, operation: PinnedAuthorityOperation) -> CalculationRevision:
    work_unit_id = derive_work_unit_id(
        bucket_id=_BUCKET_ID,
        modelo="303",
        filing_year=2026,
        period=Period.from_year_and_code(2026, "1T"),
        revision_id="2022",
    )
    filing_instance_evidence = general_m303_filing_evidence(
        Period.from_year_and_code(2026, "1T"), reference="test:ledger-filing-evidence-roundtrip", operation=operation
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={_EVIDENCE_CASILLA: "140000.00"},
        binding_overrides={},
        casilla_values={_EVIDENCE_CASILLA: Decimal("140000.00")},
        source_transaction_ids=(_TX_ID,),
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
    )
    return CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit_id,
        registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        input_values_by_casilla_id={_EVIDENCE_CASILLA: "140000.00"},
        source_transaction_ids=(_TX_ID,),
        casilla_values={_EVIDENCE_CASILLA: Decimal("140000.00")},
        observations=(
            CasillaObservation(
                casilla_id=_EVIDENCE_CASILLA,
                value=Decimal("140000.00"),
                legal_refs=_LEGAL_REFS,
                source_refs=_SOURCE_REFS,
            ),
        ),
        ledger_filing_evidence=evidence,
        created_at=_NOW,
        updated_at=_NOW,
        verified_at=_NOW,
        verified_by="operator",
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
    )


def test_ledger_filing_evidence_roundtrips_through_encrypted_revision(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    evidence = _evidence()
    original = _revision(evidence, operation=operation)
    _seed_parent_work_unit(secure_objects)
    repository = CalculationRevisionCatalogueRepository(objects=secure_objects)

    repository.save(
        CalculationRevisionCatalogue(revisions={original.calculation_revision_id: original}), operation=operation
    )
    loaded = (
        CalculationRevisionCatalogueRepository(objects=secure_objects)
        .load(operation=operation)
        .get(original.calculation_revision_id)
    )

    assert loaded is not None
    assert loaded == original
    assert loaded.ledger_filing_evidence == evidence
    # Narrow ledger_filing_evidence to non-None for safe attribute access.
    assert loaded.ledger_filing_evidence is not None
    assert loaded.ledger_filing_evidence.rows[0].document_link_ids == ("drive-doc-1",)
    assert loaded.ledger_filing_evidence.manual_entries[0].note == "resultado contable"

    stripped = original.model_copy(update={"ledger_filing_evidence": None})
    assert stripped != original


def test_ledger_evidence_negative_amount_payload_rejected_at_load(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """Anti-tautology proof: a persisted evidence row with a negative amount is refused.

    Persist a valid non-negative-magnitude evidence row, then surgically rewrite
    the on-disk ``amount`` to a negative value and re-save the encrypted record.
    The load path MUST reject the mutated payload because
    :class:`LedgerEvidenceRow` enforces the non-negative gate on rehydration. If
    the load silently admitted the negative amount, the magnitude gate would be
    tautological and every evidence roundtrip in the suite would be suspect.
    """

    original = _revision(_evidence(), operation=operation)
    _seed_parent_work_unit(secure_objects)
    repository = CalculationRevisionCatalogueRepository(objects=secure_objects)
    repository.save(
        CalculationRevisionCatalogue(revisions={original.calculation_revision_id: original}), operation=operation
    )

    def tamper(envelope: dict[str, Any]) -> None:
        revision_dict = envelope["payload"]["revisions"][original.calculation_revision_id]
        row = revision_dict["ledger_filing_evidence"]["rows"][0]
        assert row["amount"] == "121.00", "fixture must serialise the magnitude for this proof to be meaningful"
        row["amount"] = "-121.00"

    rewrite_stored_revision_catalogue(secure_objects, tamper)

    with pytest.raises(CalculationRevisionPersistenceError) as exc_info:
        CalculationRevisionCatalogueRepository(objects=secure_objects).load(operation=operation).get(
            original.calculation_revision_id
        )
    assert exc_info.value.context == {
        "reason": "invalid_payload",
        "work_unit_id": original.work_unit_id,
        "calculation_revision_id": original.calculation_revision_id,
    }


def test_ledger_evidence_malformed_identity_payload_rejected_at_load(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """Persisted evidence cannot rehydrate a non-canonical contributor identity."""

    original = _revision(_evidence(), operation=operation)
    _seed_parent_work_unit(secure_objects)
    repository = CalculationRevisionCatalogueRepository(objects=secure_objects)
    repository.save(
        CalculationRevisionCatalogue(revisions={original.calculation_revision_id: original}), operation=operation
    )

    def tamper(envelope: dict[str, Any]) -> None:
        row = envelope["payload"]["revisions"][original.calculation_revision_id]["ledger_filing_evidence"]["rows"][0]
        row["transaction_id"] = "not-a-content-address"

    rewrite_stored_revision_catalogue(secure_objects, tamper)

    with pytest.raises(CalculationRevisionPersistenceError) as exc_info:
        CalculationRevisionCatalogueRepository(objects=secure_objects).load(operation=operation).get(
            original.calculation_revision_id
        )
    assert exc_info.value.context == {
        "reason": "invalid_payload",
        "work_unit_id": original.work_unit_id,
        "calculation_revision_id": original.calculation_revision_id,
    }
