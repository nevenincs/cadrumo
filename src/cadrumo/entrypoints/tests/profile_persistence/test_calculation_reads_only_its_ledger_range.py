"""A Modelo 303 calculation reads the ledger of the year it aggregates, never the rows of other years.

It also checks its period's ledger readiness once: the refusal check made before anything is
written and the calculation's own check share one report while the store has not moved.

Real encrypted store, real registry authority, real calculation. Every secure-object read the
calculation makes is recorded by the natural keys it names, so a row of another year being read,
probed or digested by key, or the transaction namespace being scanned whole, is seen.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.calculation_observations import IvaWalletDecisionRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.ready_profile_support import seed_ready_profile
from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.calculations.tests.filing_evidence import general_m303_filing_evidence
from ....application.ledger import preflight
from ....application.modelo.calculation_actions import TrustedMeshEvaluation
from ....application.modelo.calculation_bucket_actions import (
    BucketAggregationCalculationResult,
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
    evaluate_modelo_revision_from_bucket_aggregation,
    refuse_blocked_ledger_preflight,
)
from ....application.modelo.work_addressing import law_selected_revision_for_work_target
from ....application.modelo.work_lifecycle import create_work_unit
from ....application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from ....core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from ....domain.iva_compensation.reconciliation import (
    IvaCompensationAuthoritySource,
    IvaCompensationReconciliationDecision,
)
from ....domain.modelos.calculation_revision_m303_handoff import FilingInstanceEvidence
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ....domain.transactions.repository import transaction_object_key
from ...adapter_composition_work_ports import build_calculation_action_ports
from .ready_profile_taxpayer import ready_profile_tax_id

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET_ID = "27272727-2727-4272-8272-272727272727"
_YEAR = filing_year_envelope().horizon
_T0 = datetime(_YEAR, 1, 10, 10, 0, tzinfo=UTC)
_T1 = datetime(_YEAR, 1, 10, 11, 0, tzinfo=UTC)
_NAMESPACE = TRANSACTION_CATALOGUE_NAMESPACE.namespace
_PERIOD = Period.from_year_and_code(_YEAR, "1T")


def _transaction(provider_id: str, *, direction: TransactionDirection, booked: date, base: Decimal) -> Transaction:
    iva = (base * Decimal("0.21")).quantize(Decimal("0.01"))
    outgoing = direction is TransactionDirection.OUTGOING
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=provider_id,
                booked_date=booked,
                value_date=booked,
                amount=base + iva,
                currency="EUR",
                counterparty="Cliente o proveedor",
                description=f"ledger row {provider_id}",
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="d" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=datetime(_YEAR, 2, 11, 12, 0, tzinfo=UTC),
                    provider_name="manual-ledger",
                ),
                raw_fields={"source_kind": "ledger_transaction"},
            ),
            "direction": direction,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": "material_oficina",
            "taxable_base": base,
            "iva_rate": Decimal("0.21"),
            "iva_amount": iva,
            "deduction_fact_kind": IvaDeductionFactKind.from_registry("domestic_current") if outgoing else None,
            "deduction_provenance": (
                IvaDeductionClassificationProvenance(
                    authority=IvaDeductionEvidenceAuthority.from_registry("invoice_evidence"),
                    source_locator=f"test-invoice:{provider_id}",
                    evidence_digest="a" * 64,
                )
                if outgoing
                else None
            ),
            "classified_at": datetime(_YEAR, 2, 11, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )


_IN_YEAR = (
    _transaction("sale-q1", direction=TransactionDirection.INCOMING, booked=date(_YEAR, 2, 10), base=Decimal("100")),
    _transaction("buy-q1", direction=TransactionDirection.OUTGOING, booked=date(_YEAR, 3, 3), base=Decimal("40")),
)
_OTHER_YEARS = tuple(
    _transaction(f"{kind}-{year}", direction=direction, booked=date(year, 5, 20), base=Decimal("250"))
    for year in (_YEAR - 3, _YEAR - 2)
    for kind, direction in (("sale", TransactionDirection.INCOMING), ("buy", TransactionDirection.OUTGOING))
)


def _wallet_decision() -> IvaCompensationReconciliationDecision:
    return IvaCompensationReconciliationDecision(
        taxpayer_nif=ready_profile_tax_id(),
        target_year=_YEAR,
        target_period=_PERIOD,
        target_registry_snapshot_ref=published_authority_operation()
        .snapshot("303", filing_year=_YEAR, period="1T")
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
        reason_identity="aeat_wallet_validated",
        wallet_captured_at=_T1,
        authority_sources=(
            IvaCompensationAuthoritySource(
                source_kind="aeat_wallet",
                amount=Decimal("0.00"),
                source_locator="aeat-wallet:synthetic-fixture",
                captured_at=_T1,
                registry_snapshot_refs=(),
            ),
        ),
        decided_at=_T1,
    )


_BINDING_VALUES = {
    "modelo-303-compensacion-pendiente-anteriores": Decimal("0.00"),
    "modelo-303-autoconsumo-promotor-base": Decimal("0.00"),
}


def _seed_first_quarter(objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation) -> str:
    """Store the profile, the 1T work unit, the ledger of three years and the wallet decision; return the unit id."""
    seed_ready_profile(bucket_id=_BUCKET_ID, at=_T0)
    work_units = WorkUnitCatalogueRepository(objects=objects)
    events = BucketEventHistoryRepository(objects=objects)
    work_unit = create_work_unit(
        bucket_id=_BUCKET_ID,
        modelo="303",
        filing_year=_YEAR,
        period=_PERIOD,
        revision_id=law_selected_revision_for_work_target(
            modelo="303", filing_year=_YEAR, period=_PERIOD, requested_revision_id=None, operation=operation
        ),
        ports=WorkLifecyclePorts(work_unit_repository=work_units, bucket_event_repository=events),
        clock=_T0,
        operation=operation,
    )
    TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects).save(
        TransactionCatalogue.from_transactions((*_IN_YEAR, *_OTHER_YEARS), authority=operation), operation=operation
    )
    IvaWalletDecisionRepository(objects=objects, operation=operation).save_decision(_wallet_decision())
    return work_unit.work_unit_id


def _filing_evidence(operation: PinnedAuthorityOperation) -> FilingInstanceEvidence:
    return general_m303_filing_evidence(_PERIOD, reference="test:bounded-reads:exonerado-390", operation=operation)


def _evaluate(work_unit_id: str, *, operation: PinnedAuthorityOperation) -> TrustedMeshEvaluation:
    return evaluate_modelo_revision_from_bucket_aggregation(
        work_unit_id,
        ports=build_calculation_action_ports(bucket_id=_BUCKET_ID, operation=operation),
        filing_instance_evidence=_filing_evidence(operation),
        binding_values=_BINDING_VALUES,
        clock=_T1,
    )


def _recording_transaction_reads(monkeypatch: pytest.MonkeyPatch) -> tuple[set[str], list[str]]:
    """Record every transaction-namespace key a read names, and every whole-namespace scan of it."""
    named: set[str] = set()
    scans: list[str] = []

    def keyed_one(name: str) -> None:
        original: Callable[..., Any] = getattr(SecureObjectRepository, name)

        def recording(self: SecureObjectRepository, namespace: str, key: str, *args: Any, **kwargs: Any) -> Any:
            if namespace == _NAMESPACE:
                named.add(key)
            return original(self, namespace, key, *args, **kwargs)

        monkeypatch.setattr(SecureObjectRepository, name, recording)

    def keyed_many(name: str) -> None:
        original: Callable[..., Any] = getattr(SecureObjectRepository, name)

        def recording(
            self: SecureObjectRepository, namespace: str, keys: Iterable[str], *args: Any, **kwargs: Any
        ) -> Any:
            requested = tuple(keys)
            if namespace == _NAMESPACE:
                named.update(requested)
            return original(self, namespace, requested, *args, **kwargs)

        monkeypatch.setattr(SecureObjectRepository, name, recording)

    def scanning(name: str) -> None:
        original: Callable[..., Any] = getattr(SecureObjectRepository, name)

        def recording(self: SecureObjectRepository, namespace: str, *args: Any, **kwargs: Any) -> Any:
            if namespace == _NAMESPACE:
                scans.append(name)
            return original(self, namespace, *args, **kwargs)

        monkeypatch.setattr(SecureObjectRepository, name, recording)

    for name in ("load", "exists", "peek_metadata"):
        keyed_one(name)
    for name in (
        "exists_many",
        "load_many_current",
        "peek_many_schema_versions",
        "peek_many_revision_ids",
        "_load_many_for_migration",
    ):
        keyed_many(name)
    for name in ("list_keys", "list_records", "iter_records_with_failures", "page_records"):
        scanning(name)
    return named, scans


def _keys(transactions: Iterable[Transaction]) -> set[str]:
    return {transaction_object_key(_BUCKET_ID, transaction.transaction_id) for transaction in transactions}


def test_a_first_quarter_calculation_reads_no_row_of_another_year(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        work_unit_id = _seed_first_quarter(profile.repository, operation=operation)
        named, scans = _recording_transaction_reads(monkeypatch)
        result = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit_id,
            ports=build_calculation_action_ports(bucket_id=_BUCKET_ID, operation=operation),
            actor="operator-A",
            filing_instance_evidence=_filing_evidence(operation),
            binding_values=_BINDING_VALUES,
            iva_compensation_decision=_wallet_decision(),
            clock=_T1,
        )

    assert set(result.revision.source_transaction_ids) == {transaction.transaction_id for transaction in _IN_YEAR}
    assert _keys(_IN_YEAR) <= named
    assert named.isdisjoint(_keys(_OTHER_YEARS))
    assert scans == []


def test_the_bounded_evaluation_equals_the_one_that_ran_the_whole_ledger_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    """The same stored inputs give the same engine run as the path that read every row to migrate it."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        work_unit_id = _seed_first_quarter(profile.repository, operation=operation)
        with monkeypatch.context() as forced:
            # A version probe that reports a stale row runs the unbounded migration read in full.
            forced.setattr(SecureObjectRepository, "holds_rows_below_schema_version", lambda *_args: True)
            migrate = SecureObjectRepository.migrate_targets_atomically
            migrated: list[int] = []

            def counting(self: SecureObjectRepository, targets: Any, **kwargs: Any) -> Any:
                migrated.append(len(targets))
                return migrate(self, targets, **kwargs)

            forced.setattr(SecureObjectRepository, "migrate_targets_atomically", counting)
            named_by_whole, _scans = _recording_transaction_reads(forced)
            whole = _evaluate(work_unit_id, operation=operation)
        # Every stored row and the capital-goods register were migration targets, read by their keys.
        assert migrated == [len(_IN_YEAR) + len(_OTHER_YEARS) + 1]
        assert _keys(_OTHER_YEARS) <= named_by_whole
        bounded = _evaluate(work_unit_id, operation=operation)

    assert bounded.casilla_values == whole.casilla_values
    assert bounded.typed_observations == whole.typed_observations
    assert bounded.engine_result == whole.engine_result
    assert bounded.replay_payloads == whole.replay_payloads
    assert bounded.filing_instance_evidence == whole.filing_instance_evidence
    assert bounded.resolved_text_inputs == whole.resolved_text_inputs
    assert bounded.unresolved_binding_ids == whole.unresolved_binding_ids
    assert bounded.unresolved_relation_ids == whole.unresolved_relation_ids


def _counting_preflights(monkeypatch: pytest.MonkeyPatch) -> list[Period]:
    computed: list[Period] = []
    compute: Callable[..., Any] = preflight._preflight_ledger_tax_readiness

    def counting(**kwargs: Any) -> Any:
        computed.append(kwargs["period"])
        return compute(**kwargs)

    monkeypatch.setattr(preflight, "_preflight_ledger_tax_readiness", counting)
    return computed


def _refuse_then_calculate(
    work_unit_id: str, *, operation: PinnedAuthorityOperation, between: Callable[[], None]
) -> BucketAggregationCalculationResult:
    ports = build_calculation_action_ports(bucket_id=_BUCKET_ID, operation=operation)
    refuse_blocked_ledger_preflight(work_unit_id, ports=ports)
    between()
    return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
        work_unit_id,
        ports=ports,
        actor="operator-A",
        filing_instance_evidence=_filing_evidence(operation),
        binding_values=_BINDING_VALUES,
        iva_compensation_decision=_wallet_decision(),
        clock=_T1,
    )


def test_the_refusal_check_and_the_calculation_share_one_ledger_readiness_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        work_unit_id = _seed_first_quarter(profile.repository, operation=operation)
        computed = _counting_preflights(monkeypatch)
        result = _refuse_then_calculate(work_unit_id, operation=operation, between=lambda: None)

    assert computed == [_PERIOD]
    assert set(result.revision.source_transaction_ids) == {transaction.transaction_id for transaction in _IN_YEAR}


def test_a_ledger_write_between_the_checks_has_the_calculation_check_the_ledger_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    late = _transaction(
        "buy-q1-late", direction=TransactionDirection.OUTGOING, booked=date(_YEAR, 3, 20), base=Decimal("10")
    )
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        work_unit_id = _seed_first_quarter(profile.repository, operation=operation)
        computed = _counting_preflights(monkeypatch)
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)

        def add_late_purchase() -> None:
            repository.save(
                TransactionCatalogue.from_transactions((*_IN_YEAR, *_OTHER_YEARS, late), authority=operation),
                operation=operation,
            )

        result = _refuse_then_calculate(work_unit_id, operation=operation, between=add_late_purchase)

    assert computed == [_PERIOD, _PERIOD]
    assert late.transaction_id in result.revision.source_transaction_ids


def test_the_calculation_invoice_reads_serve_the_rows_its_ledger_reads_decoded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    """The invoice fingerprint reads movements through the calculation's own ledger repository, so none decodes twice."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed_first_quarter(profile.repository, operation=operation)
        ports = build_calculation_action_ports(bucket_id=_BUCKET_ID, operation=operation)
        ids = tuple(sorted(transaction.transaction_id for transaction in _IN_YEAR))
        by_ledger = ports.transaction_repository.load_by_ids(ids, operation=operation)
        decode: Callable[..., Any] = TransactionCatalogueRepository._decode_targeted_row
        decoded: list[bytes] = []

        def counting(self: TransactionCatalogueRepository, payload: bytes, **kwargs: Any) -> Any:
            decoded.append(payload)
            return decode(self, payload, **kwargs)

        monkeypatch.setattr(TransactionCatalogueRepository, "_decode_targeted_row", counting)
        by_invoice_reads = ports.invoice_catalogue_read_ports.transaction_reader.load_by_ids(ids, operation=operation)

    assert decoded == []
    assert by_invoice_reads == by_ledger
    assert tuple(by_invoice_reads.transactions) == ids
