"""Where a business expense's IVA derived from its category, with no invoice behind it, goes in the Modelo 303.

The operator classifies a bank charge as a business expense and asks Cadrumo to
work out its IVA from a category. The derivation writes the base, the tipo and
the cuota; it records no deduction kind, no deduction provenance, no purchase
invoice evidence and no linked invoice. LIVA art. 97.Uno lists the only
documents that justify the right to deduct, and the factura is the ordinary one,
so the cuota stays out of the deducible total. The ledger names the missing
invoice on the row, so it is not done, and the check warns rather than refuses:
the declaration is complete without the cuota, which is simply not deducted.

The row is driven through the real ledger write and the real calculation from
the bucket aggregation, never a hand-built observation.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.calculation_observations import IvaWalletDecisionRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.ready_profile_support import seed_persona_profile
from ....adapters.persistence.profile.tests.secure_objects_fixture import secure_objects
from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....application.calculations.tests.filing_evidence import general_m303_filing_evidence
from ....application.ledger.llm_classification import derive_operator_iva_substrate
from ....application.ledger.preflight import LedgerPreflightIssueReason, preflight_ledger_tax_readiness
from ....application.ledger.whole_ledger_readiness import ledger_movements_to_fix
from ....application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from ....application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from ....application.modelo.work_lifecycle import create_work_unit
from ....application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from ....application.tests.operator_scope_fakes import build_inward_operator_scope_ports_for_active_route
from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import IvaCategory
from ....domain.iva_compensation.reconciliation import IvaCompensationReconciliationDecision
from ....domain.modelos.verification_report import ModeloVerificationFindingSeverity, VerificationCompletenessStatus
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.ledger_walk import every_transaction
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....tests.env_scope import ready_clave_settings
from ...adapter_composition_work_ports import build_calculation_action_ports, build_verification_repository_bundle
from .ledger_drift_support import raw_transaction
from .ready_profile_taxpayer import persona_tax_id
from .verification_repository_support import build_test_certificate_secret_backend_factory
from .verification_substance_support import workflow_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET_ID = "30300000-0000-4000-8000-000000000095"
_TAX_ID = persona_tax_id("alta.titular")
_YEAR = filing_year_envelope().horizon
_PERIOD = "1T"
_T0 = datetime(_YEAR, 1, 10, 10, tzinfo=UTC)
_CALCULATED_AT = datetime(_YEAR, 4, 5, 10, tzinfo=UTC)
_VERIFIED_AT = datetime(_YEAR, 4, 6, 10, tzinfo=UTC)
#: 50,00 of base at the general tipo, as the bank charges it.
_GROSS = Decimal("60.50")
_DEDUCIBLE_TOTAL: CasillaId = validated_casilla_id("iva.cuota-deducible-total")

__all__ = ["secure_objects"]


@pytest.fixture
def bucket_id() -> str:
    return _BUCKET_ID


def _wallet_decision() -> IvaCompensationReconciliationDecision:
    return IvaCompensationReconciliationDecision(
        taxpayer_nif=_TAX_ID,
        target_year=_YEAR,
        target_period=Period.from_year_and_code(_YEAR, _PERIOD),
        target_registry_snapshot_ref=published_authority_operation()
        .snapshot("303", filing_year=_YEAR, period=_PERIOD)
        .snapshot_ref,
        source_registry_snapshot_refs=(),
        selected_authority="aeat_wallet",
        selected_amount=Decimal("0.00"),
        wallet_amount=Decimal("0.00"),
        local_recurrence_amount=None,
        override_amount=None,
        divergence="match",
        blocked=False,
        stale_wallet=False,
        reason_identity="first_period_zero_aeat_wallet",
        wallet_captured_at=_CALCULATED_AT,
        decided_at=_CALCULATED_AT,
    )


def _business_charge() -> Transaction:
    """A bank charge the operator classified as a business expense, before any IVA is stated."""
    return Transaction.model_validate(
        {
            "raw": raw_transaction("fs095-bank-charge", booked_date=date(_YEAR, 2, 15), amount=_GROSS),
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": "material_oficina",
            "classified_at": _T0,
            "classified_by": "manual",
        },
    )


def test_an_invoice_less_cuota_derived_from_its_category_is_named_on_the_row_and_warned_of_not_deducted(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    seed_persona_profile("autonomo-alta-reciente", bucket_id=_BUCKET_ID, at=_T0)
    tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)
    event_repo = BucketEventHistoryRepository(objects=secure_objects)
    wu_repo = WorkUnitCatalogueRepository(objects=secure_objects)
    charge = _business_charge()
    tx_repo.save(TransactionCatalogue.from_transactions((charge,), authority=operation), operation=operation)

    with ledger_ports_for_test(
        bucket_id=_BUCKET_ID, objects=secure_objects, transaction_repository=tx_repo, bucket_event_repository=event_repo
    ) as ports:
        derived = derive_operator_iva_substrate(
            bucket_id=_BUCKET_ID,
            transaction_id=charge.transaction_id,
            iva_category=IvaCategory("domestic_general"),
            source_command="test.fs095.iva_derive",
            ports=ports,
        )
        assert derived.derivable
        # The ledger's readiness, shared by the list, the staged check and the
        # calculation's preflight, names the missing invoice on the row and counts
        # it to fix, so the row does not read as done.
        readiness = preflight_ledger_tax_readiness(
            bucket_id=_BUCKET_ID,
            period=Period.from_year_and_code(_YEAR, _PERIOD),
            usage_ratio_profile_loader=ports.usage_ratio_profile_loader,
            invoice_reader=ports.invoice_repository,
            operation=ports.operation,
            transaction_repository=tx_repo,
        )
        assert [(issue.transaction_id, issue.reason) for issue in readiness.issues] == [
            (charge.transaction_id, LedgerPreflightIssueReason.MISSING_DEDUCTION_INVOICE)
        ]
        assert (
            ledger_movements_to_fix(
                bucket_id=_BUCKET_ID,
                ports=ports,
                catalogue=every_transaction(tx_repo, operation=operation),
                invoices=ports.invoice_repository.load(),
            )
            == 1
        )

    stored = every_transaction(tx_repo, operation=operation).get(charge.transaction_id)
    assert stored is not None
    # The derivation states the figures the window shows: base 50,00, tipo 21 %, cuota 10,50.
    assert (stored.taxable_base, stored.iva_amount) == (Decimal("50.00"), Decimal("10.50"))
    # It states nothing that justifies a deduction.
    assert stored.deduction_fact_kind is None
    assert stored.deduction_provenance is None
    assert stored.purchase_invoice_evidence_id is None
    assert stored.invoice_id is None

    work_unit = create_work_unit(
        bucket_id=_BUCKET_ID,
        modelo="303",
        filing_year=_YEAR,
        period=Period.from_year_and_code(_YEAR, _PERIOD),
        revision_id=published_authority_operation().snapshot("303", filing_year=_YEAR, period=_PERIOD).revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=event_repo),
        clock=_T0,
        operation=operation,
    )
    decision = _wallet_decision()
    IvaWalletDecisionRepository(objects=secure_objects, operation=operation).save_decision(decision)
    with bundled_indexed_authority().operation() as pinned:
        result = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            ports=build_calculation_action_ports(bucket_id=_BUCKET_ID, operation=pinned),
            actor="operator",
            binding_values={
                "modelo-303-compensacion-pendiente-anteriores": Decimal("0.00"),
                "modelo-303-autoconsumo-promotor-base": Decimal("0.00"),
            },
            iva_compensation_decision=decision,
            clock=_CALCULATED_AT,
            filing_instance_evidence=general_m303_filing_evidence(
                work_unit.period, reference="test:fs095", operation=pinned
            ),
        )

    revision = result.revision
    source_ref = f"transaction:{charge.transaction_id}"
    # The cuota does not enter the deducible total. With no other purchase in the
    # quarter the total is the nothing the aggregation admitted.
    assert revision.casilla_values.get(_DEDUCIBLE_TOTAL) == Decimal("0.00")
    assert charge.transaction_id not in revision.source_transaction_ids
    # The aggregation withheld the cuota for its missing invoice, the only thing the
    # ledger mints a deduction provenance from, and said so beside the revision.
    withheld = [diagnostic for diagnostic in result.source_diagnostics if diagnostic.source_ref == source_ref]
    assert [diagnostic.reason for diagnostic in withheld] == ["iva_deduction_withheld_without_invoice"]
    assert [(issue.reason, issue.source_ref) for issue in revision.source_issues] == [
        ("iva_deduction_withheld_without_invoice", source_ref)
    ]

    with bundled_indexed_authority().operation() as pinned:
        verification = verify_modelo_revision_with_preconditions(
            revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            actor="operator",
            workflow_profile=workflow_profile(tax_id=_TAX_ID, activity_start_date=date(_YEAR, 1, 1)),
            settings=ready_clave_settings(_TAX_ID),
            verification_repositories=replace(
                build_verification_repository_bundle(_BUCKET_ID, operation=pinned),
                work_unit=wu_repo,
                transaction=tx_repo,
                bucket_event=event_repo,
            ),
            clock=_VERIFIED_AT,
            operator_scope_ports=build_inward_operator_scope_ports_for_active_route(),
            operation=pinned,
        )
    report = verification.report

    # The check warns that the cuota goes undeducted and names the movement; it
    # refuses nothing on that account.
    naming = [
        finding
        for finding in report.findings
        if finding.message_locale_key == "application.modelo.findings.iva_deduction_withheld_without_invoice"
    ]
    assert [finding.severity for finding in naming] == [ModeloVerificationFindingSeverity.WARNING]
    assert naming[0].message_facts["source_ref_ids"] == source_ref
    assert not [
        finding
        for finding in report.findings
        if finding.message_locale_key == "application.modelo.findings.iva_selected_scope_evidence_failure"
    ]
    # Nothing else stands in the way, so the declaration verifies complete.
    assert report.completeness_status is VerificationCompletenessStatus.COMPLETE
    assert report.granted_verificado_completo is True
    assert not [
        finding for finding in report.findings if finding.severity is ModeloVerificationFindingSeverity.BLOCKING
    ]
