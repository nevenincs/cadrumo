"""Repository-backed Renta IVA-regime and prorrata-register contracts."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.user_profile.tests.profile_creation_authority import (
    profile_creation_context_for_test,
)

from .....application.aggregation.renta_gasto_ledger import aggregate_renta_gasto_ledger_from_repositories
from .....application.aggregation.renta_ledger import aggregate_renta_ledger_expenses_from_repositories
from .....application.aggregation.renta_ledger_models import (
    RentaLedgerAggregationIssueReason,
    RentaLedgerExpenseAggregation,
)
from .....application.invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from .....core.casilla_id import validated_casilla_id
from .....core.period import Period
from .....core.prorrata_register import ProrrataProvisionalProvenance, ProrrataRegisterRegime
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.categories.spending_category import SpendingCategory
from .....domain.prorrata_register.register import ProrrataRegisterEntry
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.models import Transaction, TransactionCatalogue
from .....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from .....domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import isolated_runtime_profile, isolated_two_bucket_runtime
from ..catalogue_reads import (
    InvoiceCatalogueReadAdapter,
    TransactionCatalogueReadAdapter,
)
from ..invoices import InvoiceCatalogueRepository
from ..prorrata_register import ProrrataRegisterRepository
from ..transactions import TransactionCatalogueRepository
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "78804f92-b6f7-4daf-9ddf-a8ce3829dbb1"
_ANNUAL_2025 = Period.from_year_and_code(2025, "0A")
_M100_ASESORIA_CASILLA = "0199"


def _renta_ports(
    *,
    transaction_repository: TransactionCatalogueRepository,
    invoice_repository: InvoiceCatalogueRepository,
) -> InvoiceCatalogueReadPorts:
    """Compose canonical catalogue-read ports around test repositories."""
    return InvoiceCatalogueReadPorts(
        transaction_reader=TransactionCatalogueReadAdapter(repository=transaction_repository),
        invoice_reader=InvoiceCatalogueReadAdapter(repository=invoice_repository),
    )


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    """Own this suite's real encrypted profile store at its persistence boundary."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        yield profile.repository


def _prior_m303_snapshot_ref():
    return published_authority_operation().snapshot("303", filing_year=2024, period="4T").snapshot_ref


def _raw_transaction(
    provider_id: str,
    *,
    amount: Decimal,
) -> RawTransaction:
    return RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=date(2025, 4, 5),
        value_date=date(2025, 4, 5),
        amount=amount,
        currency="EUR",
        counterparty="Proveedor SL",
        description=f"ledger row {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="a" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(2025, 4, 6, 12, 0, tzinfo=UTC),
            provider_name="CSV provider",
        ),
        raw_fields={"Concepto": provider_id},
    )


def _transaction(
    provider_id: str,
    *,
    amount: Decimal,
    category: SpendingCategory,
    taxable_base: Decimal | None = None,
    iva_amount: Decimal | None = None,
) -> Transaction:
    return Transaction.model_validate(
        {
            "raw": _raw_transaction(provider_id, amount=amount),
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": category.value,
            "taxable_base": taxable_base,
            "iva_amount": iva_amount,
            "classified_at": datetime(2025, 4, 6, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )


def _profile_with_iva_regime(*iva_facts: UserProfileFact) -> UserProfileRecord:
    """Build a user-profile record from explicitly supplied IVA facts."""
    return create_user_profile_record(
        setup_state=ProfileSetupState.COMPLETE,
        profile_id="33333333-3333-4333-8333-333333333333",
        facts=(UserProfileFact(path="identity.tax_id", value="X0001500M"), *iva_facts),
        context=profile_creation_context_for_test(),
    )


def test_repository_wrapper_exento_iva_regime_joins_the_full_iva_to_deductible_cost(
    secure_objects: SecureObjectRepository,
) -> None:
    """A wholly ``EXENTO`` taxpayer's non-deductible input IVA joins the IRPF cost, end to end.

    Same medico radiologo figures the domain-level unit test
    (``domain.renta.tests.test_ledger_expenses.test_wholly_exempt_activity_joins_the_full_iva_amount_to_the_deductible_cost``)
    grounds against the AEAT Manual practico de Renta 2024, Parte 1, Capitulo 7:
    base 8.000,00 EUR, IVA soportado 1.600,00 EUR, gross 9.600,00 EUR. LIVA
    art. 20.Uno.3.º gives the activity NO right to deduct any of its input IVA
    (art. 94.Uno a contrario), so the whole cuota becomes IRPF-deductible cost.
    Drives the real repository path -- a transaction carrying its own
    taxable_base/iva_amount and a profile declaring ``iva.regime = EXENTO`` --
    never a hand-built :class:`RentaDeductibilityContext`.
    """
    row = _transaction(
        "row-exento",
        amount=Decimal("9600.00"),
        category=SpendingCategory.from_registry("material_oficina"),
        taxable_base=Decimal("8000.00"),
        iva_amount=Decimal("1600.00"),
    )
    TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects).save(
        TransactionCatalogue.from_transactions((row,), authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )

    def _run(profile_record: UserProfileRecord | None) -> RentaLedgerExpenseAggregation:
        with bundled_indexed_authority().operation() as operation:
            return aggregate_renta_ledger_expenses_from_repositories(
                bucket_id=_BUCKET_ID,
                period=_ANNUAL_2025,
                ports=_renta_ports(
                    transaction_repository=TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects),
                    invoice_repository=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects),
                ),
                profile_year=2025,
                profile_record=profile_record,
                prorrata_register_repository=ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=secure_objects),
                operation=operation,
            )

    exento = _run(
        _profile_with_iva_regime(
            UserProfileFact(path="iva.regime", value="EXENTO"),
            UserProfileFact(path="tax_residence.jurisdiction_scope", value="common_regime"),
            UserProfileFact(path="iva.m303_regime_composition", value="general"),
            UserProfileFact(path="iva.redeme_enrolled", value=False),
            UserProfileFact(path="iva.cash_accounting_regime_enrolled", value=False),
            UserProfileFact(path="iva.voluntary_sii_enrolled", value=False),
            UserProfileFact(path="iva.hydrocarbon_deposit_advance_payment_deduction_entitled", value=False),
        ),
    )
    assert exento.issues == ()
    assert exento.observations[0].deductible_amount == Decimal("9600.00")
    assert exento.observations[0].non_deductible_amount == Decimal("0.00")
    assert exento.casilla_values[_M100_ASESORIA_CASILLA] == Decimal("9600.00")

    general = _run(_profile_with_iva_regime())
    assert general.issues == ()
    assert general.observations[0].deductible_amount == Decimal("8000.00")


def _aggregate_2025_expenses(secure_objects: SecureObjectRepository):
    with bundled_indexed_authority().operation() as operation:
        return aggregate_renta_ledger_expenses_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=_renta_ports(
                transaction_repository=TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects),
                invoice_repository=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects),
            ),
            profile_year=2025,
            prorrata_register_repository=ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=secure_objects),
            operation=operation,
        )


def test_repository_wrapper_general_prorrata_register_joins_the_non_deductible_share(
    secure_objects: SecureObjectRepository,
) -> None:
    """A GENERAL-prorrata register entry joins the non-recoverable IVA share, end to end."""
    row = _transaction(
        "row-prorrata",
        amount=Decimal("1210.00"),
        category=SpendingCategory.from_registry("material_oficina"),
        taxable_base=Decimal("1000.00"),
        iva_amount=Decimal("210.00"),
    )
    TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects).save(
        TransactionCatalogue.from_transactions((row,), authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=secure_objects).upsert_entry(
        ProrrataRegisterEntry(
            ejercicio=2025,
            regime=ProrrataRegisterRegime.from_registry("general"),
            especial_transition=None,
            provisional_percentage=Decimal("90"),
            provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
            definitive_percentage=Decimal("70"),
            definitive_volume_con_derecho=Decimal("7000"),
            definitive_volume_sin_derecho=Decimal("3000"),
            source_registry_snapshot_refs=(_prior_m303_snapshot_ref(),),
        ),
        operation=published_authority_operation(),
    )

    result = _aggregate_2025_expenses(secure_objects)

    assert result.issues == ()
    assert result.observations[0].deductible_amount == Decimal("1063.00")
    assert result.observations[0].non_deductible_amount == Decimal("147.00")


def _save_priced_row_with_prorrata(
    secure_objects: SecureObjectRepository,
    *,
    provisional: str,
    definitive: str | None,
    operation: PinnedAuthorityOperation,
) -> None:
    """Save one row of base 1000 and IVA 210 and the year's general prorrata."""
    row = _transaction(
        "row-prorrata",
        amount=Decimal("1210.00"),
        category=SpendingCategory.from_registry("material_oficina"),
        taxable_base=Decimal("1000.00"),
        iva_amount=Decimal("210.00"),
    )
    TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects).save(
        TransactionCatalogue.from_transactions((row,), authority=operation), operation=operation
    )
    settled = None if definitive is None else Decimal(definitive)
    ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=secure_objects).upsert_entry(
        ProrrataRegisterEntry(
            ejercicio=2025,
            regime=ProrrataRegisterRegime.from_registry("general"),
            especial_transition=None,
            provisional_percentage=Decimal(provisional),
            provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
            source_registry_snapshot_refs=(_prior_m303_snapshot_ref(),),
            definitive_percentage=settled,
            definitive_volume_con_derecho=settled,
            definitive_volume_sin_derecho=None if settled is None else Decimal("100") - settled,
        ),
        operation=published_authority_operation(),
    )


def test_the_annual_return_takes_the_definitive_prorrata_not_the_provisional(
    secure_objects: SecureObjectRepository,
) -> None:
    """LIVA art. 105.Cuatro and Seis: 1000 + 210 x (1 - 0,60) = 1084, not 1000 + 210 x (1 - 0,80) = 1042."""
    _save_priced_row_with_prorrata(
        secure_objects, provisional="80", definitive="60", operation=pinned_operation_for_tests()
    )

    result = _aggregate_2025_expenses(secure_objects)

    assert result.issues == (), [(issue.reason, issue.detail) for issue in result.issues]
    assert result.observations[0].deductible_amount == Decimal("1084.00")
    assert result.observations[0].non_deductible_amount == Decimal("126.00")


def test_an_unsettled_year_leaves_the_iva_bearing_row_unresolved(
    secure_objects: SecureObjectRepository,
) -> None:
    """No definitive percentage: the row reports why it is missing, and 1042 is not offered in its place."""
    _save_priced_row_with_prorrata(
        secure_objects, provisional="80", definitive=None, operation=pinned_operation_for_tests()
    )

    result = _aggregate_2025_expenses(secure_objects)

    assert result.observations == ()
    assert [issue.reason for issue in result.issues] == [RentaLedgerAggregationIssueReason.DEFINITIVE_PRORRATA_PENDING]
    assert _M100_ASESORIA_CASILLA not in result.casilla_values


def test_an_unsettled_year_still_counts_a_row_with_no_iva(
    secure_objects: SecureObjectRepository,
) -> None:
    """Only the IVA share is unknown, so a row bearing none keeps its known figure."""
    _save_priced_row_with_prorrata(
        secure_objects, provisional="80", definitive=None, operation=pinned_operation_for_tests()
    )
    untaxed = _transaction(
        "row-untaxed",
        amount=Decimal("500.00"),
        category=SpendingCategory.from_registry("material_oficina"),
        taxable_base=Decimal("500.00"),
        iva_amount=Decimal("0.00"),
    )
    TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects).save(
        TransactionCatalogue.from_transactions((untaxed,), authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )

    result = _aggregate_2025_expenses(secure_objects)

    assert result.issues == ()
    assert result.observations[0].deductible_amount == Decimal("500.00")


def test_a_quarter_keeps_the_provisional_prorrata_it_is_liquidated_at(
    secure_objects: SecureObjectRepository,
) -> None:
    """Modelo 130 runs on the provisional percentage, 1000 + 210 x 0,20 = 1042, settled or not."""
    _save_priced_row_with_prorrata(
        secure_objects, provisional="80", definitive="60", operation=pinned_operation_for_tests()
    )

    with bundled_indexed_authority().operation() as operation:
        result = aggregate_renta_gasto_ledger_from_repositories(
            bucket_id=_BUCKET_ID,
            period=Period.from_year_and_code(2025, "2T"),
            modelo="130",
            target_casilla_id=validated_casilla_id("02"),
            accept_activity_marker=True,
            transaction_repository=TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects),
            prorrata_register_repository=ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=secure_objects),
            operation=operation,
        )

    assert result.issues == (), [(issue.reason, issue.detail) for issue in result.issues]
    assert result.observations[0].deductible_amount == Decimal("1042.00")


def test_repository_wrapper_ninguna_prorrata_regime_is_byte_identical_to_absent_entry(
    secure_objects: SecureObjectRepository,
) -> None:
    """A ``NINGUNA`` regime entry (full deduction rights) changes nothing."""
    row = _transaction(
        "row-ninguna",
        amount=Decimal("1210.00"),
        category=SpendingCategory.from_registry("material_oficina"),
        taxable_base=Decimal("1000.00"),
        iva_amount=Decimal("210.00"),
    )
    TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects).save(
        TransactionCatalogue.from_transactions((row,), authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=secure_objects).upsert_entry(
        ProrrataRegisterEntry(
            ejercicio=2025,
            regime=ProrrataRegisterRegime.from_registry("ninguna"),
            especial_transition=None,
            source_registry_snapshot_refs=(),
        ),
        operation=published_authority_operation(),
    )

    result = _aggregate_2025_expenses(secure_objects)

    assert result.issues == ()
    assert result.observations[0].deductible_amount == Decimal("1000.00")
    assert result.observations[0].non_deductible_amount == Decimal("210.00")


def test_repository_wrapper_uses_the_explicit_secondary_prorrata_store_while_primary_is_active(
    tmp_path: Path,
) -> None:
    """The M100 IVA ratio follows the injected secondary register, never the active primary bucket."""
    with isolated_two_bucket_runtime(tmp_path=tmp_path) as runtime:
        row = _transaction(
            "secondary-prorrata",
            amount=Decimal("1210.00"),
            category=SpendingCategory.from_registry("material_oficina"),
            taxable_base=Decimal("1000.00"),
            iva_amount=Decimal("210.00"),
        )
        primary_prorrata_repository = ProrrataRegisterRepository(
            bucket_id=runtime.primary.bucket_id,
            objects=runtime.primary.repository,
        )
        with runtime.switch_to_secondary():
            transaction_repository = TransactionCatalogueRepository(
                bucket_id=runtime.secondary.bucket_id,
                objects=runtime.secondary.repository,
            )
            invoice_repository = InvoiceCatalogueRepository(
                bucket_id=runtime.secondary.bucket_id,
                objects=runtime.secondary.repository,
            )
            secondary_prorrata_repository = ProrrataRegisterRepository(
                bucket_id=runtime.secondary.bucket_id,
                objects=runtime.secondary.repository,
            )
            transaction_repository.save(
                TransactionCatalogue.from_transactions((row,), authority=pinned_operation_for_tests()),
                operation=pinned_operation_for_tests(),
            )
            secondary_prorrata_repository.upsert_entry(
                ProrrataRegisterEntry(
                    ejercicio=2025,
                    regime=ProrrataRegisterRegime.from_registry("general"),
                    especial_transition=None,
                    provisional_percentage=Decimal("90"),
                    provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
                    definitive_percentage=Decimal("80"),
                    definitive_volume_con_derecho=Decimal("8000"),
                    definitive_volume_sin_derecho=Decimal("2000"),
                    source_registry_snapshot_refs=(_prior_m303_snapshot_ref(),),
                ),
                operation=published_authority_operation(),
            )

            with bundled_indexed_authority().operation() as operation:
                result = aggregate_renta_ledger_expenses_from_repositories(
                    bucket_id=runtime.secondary.bucket_id,
                    period=_ANNUAL_2025,
                    ports=_renta_ports(
                        transaction_repository=transaction_repository,
                        invoice_repository=invoice_repository,
                    ),
                    profile_year=2025,
                    profile_record=_profile_with_iva_regime(),
                    prorrata_register_repository=secondary_prorrata_repository,
                    operation=operation,
                )

        assert primary_prorrata_repository.load(operation=operation).entries == ()

    assert result.issues == ()
    assert result.observations[0].deductible_amount == Decimal("1042.00")
    assert result.observations[0].non_deductible_amount == Decimal("168.00")


def test_repository_wrapper_refuses_an_implicit_prorrata_repository() -> None:
    """No public Renta repository path can silently recreate a register store."""
    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(TypeError, match="prorrata_register_repository"),
    ):
        cast(Any, aggregate_renta_ledger_expenses_from_repositories)(
            bucket_id=_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=cast(Any, None),
            operation=operation,
        )
