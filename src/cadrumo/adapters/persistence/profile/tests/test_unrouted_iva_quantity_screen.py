"""Profile-persistence integration coverage for the IVA quantity screen."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import override

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from .....application.aggregation.modelo_bindings_iva import (
    LedgerIvaAggregationSourceResolver,
    recorded_prorrata_apportionment,
    recorded_prorrata_only_exempt_output,
)
from .....application.aggregation.source_mesh import CalculationSourceContext, CalculationSourceResolution
from .....application.invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from .....core.authority_grade import RegistryAuthorityGrade
from .....core.casilla_id import validated_casilla_id
from .....core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from .....core.period import Period
from .....core.prorrata_register import ProrrataProvisionalProvenance, ProrrataRegisterRegime
from .....domain.bienes_inversion.register import BienesInversionIvaRegister
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.binding_targets import casillas_by_binding
from .....domain.calculations.registry.schema import ModeloRevision
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.invoices.enums import InvoiceClass, IvaRate
from .....domain.invoices.models import Invoice
from .....domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from .....domain.iva.schema import InvoiceKind, IvaCategory
from .....domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from .....domain.prorrata_register.register import ProrrataRegister, ProrrataRegisterEntry
from .....domain.transactions.date_partition import LedgerDatePartition
from .....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from .....domain.transactions.models import Transaction, TransactionCatalogue
from .....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from .....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..prorrata_register import ProrrataRegisterRepository
from ..transactions import TransactionCatalogueRepository
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_NOW = datetime(2025, 2, 10, 12, 0, tzinfo=UTC)
_Q1_2025 = Period.from_year_and_code(2025, "1T")
_BUCKET_ID = "28282828-2828-4828-8828-282828282828"
_M303_IMPORT_BASE_BINDING = "modelo-303-iva-soportado-importaciones-base"
_M303_IMPORT_CUOTA_BINDING = "modelo-303-iva-soportado-importaciones-cuota"


class _EmptyInvoiceCatalogueReader:
    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return InvoiceCatalogue()


class _EmptyTransactionCatalogueReader(InMemoryLedgerReads):
    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return TransactionCatalogue()

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        named = set(transaction_ids)
        return TransactionCatalogue.from_transactions(
            (
                transaction
                for transaction in self.load(operation=operation).values()
                if transaction.transaction_id in named
            ),
            authority=operation,
        )

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        return LedgerDatePartition(in_window=TransactionCatalogue(), index_complete=True)


def _resolver(repository: TransactionCatalogueRepository) -> LedgerIvaAggregationSourceResolver:
    return LedgerIvaAggregationSourceResolver(
        transaction_repository=repository,
        invoice_catalogue_read_ports=InvoiceCatalogueReadPorts(
            invoice_reader=_EmptyInvoiceCatalogueReader(),
            transaction_reader=_EmptyTransactionCatalogueReader(),
        ),
        prorrata_register_repository=ProrrataRegisterRepository(bucket_id=repository.bucket_id),
        investment_asset_register=BienesInversionIvaRegister(),
        investment_asset_profile_id=repository.bucket_id,
    )


@cache
def _revision(modelo_id: str) -> ModeloRevision:
    """The committed revision governing each modelo's IVA ledger bindings."""
    period = "1T" if modelo_id == "303" else "0A"
    return published_authority_operation().snapshot(modelo_id, filing_year=_Q1_2025.filing_year, period=period).revision


def _revision_without_fact(revision: ModeloRevision, fact: str) -> ModeloRevision:
    """Return ``revision`` with every ``ledger_iva_aggregation`` binding drawing ``fact`` removed.

    Models a revision declaring no binding for the fact at all. Stripping the
    committed revision, rather than keying on a modelo that happens to lack the
    fact today, keeps the case true once every form models it correctly.
    """
    kept = [
        binding
        for binding in revision.bindings
        if not (binding.source.value == "ledger_iva_aggregation" and getattr(binding.provider, "fact", None) == fact)
    ]
    return revision.model_copy(update={"bindings": tuple(kept)})


def _revision_without_import_base(revision: ModeloRevision) -> ModeloRevision:
    """Return ``revision`` without the ``base_amount_sum`` bindings that reach an import row.

    The fact stays declared for the domestic, intra-community and export rows, so
    this is the partitioned shape: the import base alone reaches no binding. The
    committed Modelo 303 binds that base to box [32], so the gap is planted in a
    copy rather than read off a live residue.
    """
    import_third_country = IvaCategory("import_third_country")
    kept = [
        binding
        for binding in revision.bindings
        if not (
            binding.source.value == "ledger_iva_aggregation"
            and getattr(binding.provider, "fact", None) == "base_amount_sum"
            and import_third_country in getattr(binding.provider, "categories", ())
        )
    ]
    assert len(kept) < len(revision.bindings), "the revision declares no import base binding to strip"
    return revision.model_copy(update={"bindings": tuple(kept)})


def _sale(
    provider_id: str,
    *,
    base: str,
    iva: str,
    recargo: str | None = None,
) -> Transaction:
    """A domestic standard-rate sale carrying base, cuota and optional recargo."""
    recargo_amount = None if recargo is None else Decimal(recargo)
    gross = Decimal(base) + Decimal(iva) + (recargo_amount or Decimal("0"))
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=date(2025, 2, 10),
        value_date=date(2025, 2, 10),
        amount=gross,
        currency="EUR",
        counterparty="Minorista Recargo SL",
        description=f"venta {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="a" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=_NOW,
            provider_name="manual",
        ),
        raw_fields={"row": provider_id},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": Decimal(base),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal(iva),
            "iva_category": IvaCategory("domestic_general"),
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": _NOW,
            "classified_by": "manual",
        },
    )


def _third_country_import() -> Transaction:
    """A third-country import carrying a base that only the quantity screen sees."""
    raw = RawTransaction(
        provider_transaction_id="import-1",
        booked_date=date(2025, 2, 10),
        value_date=date(2025, 2, 10),
        amount=Decimal("1000.00"),
        currency="EUR",
        counterparty="Proveedor extracomunitario",
        description="importacion de bienes",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="d" * 64,
            source_row_index=2,
            source_format=SourceFormat.MANUAL,
            ingested_at=_NOW,
            provider_name="manual",
        ),
        raw_fields={"row": "import-1"},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": Decimal("1000.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("210.00"),
            "iva_category": IvaCategory("import_third_country"),
            "deduction_fact_kind": IvaDeductionFactKind.from_registry("import_current"),
            "deduction_provenance": IvaDeductionClassificationProvenance(
                authority=IvaDeductionEvidenceAuthority.from_registry("customs_declaration"),
                source_locator="customs:import-1",
                evidence_digest="e" * 64,
            ),
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": _NOW,
            "classified_by": "manual",
        },
    )


def test_the_advisory_reaches_the_resolver_envelope(tmp_path: Path) -> None:
    """The quantity screen is wired into the live resolver envelope."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        repository.save(
            TransactionCatalogue.from_transactions(
                (_sale("s-1", base="1000.00", iva="210.00"),), authority=pinned_operation_for_tests()
            ),
            operation=pinned_operation_for_tests(),
        )
        with bundled_indexed_authority().operation() as operation:
            resolution = _resolver(repository).resolve(
                CalculationSourceContext(
                    bucket_id=_BUCKET_ID,
                    modelo="303",
                    filing_year=2025,
                    period=_Q1_2025,
                    revision=_revision_without_fact(_revision("303"), "base_amount_sum"),
                    operation=operation,
                ),
            )

    advisories = [
        diagnostic for diagnostic in resolution.diagnostics if diagnostic.reason == "unrouted_declarable_quantity"
    ]
    assert len(advisories) == 1, "a revision drawing no base must surface exactly one advisory"
    assert "base_amount_sum" in advisories[0].message
    assert "1000.00" in advisories[0].message, "the advisory must name the amount that goes undeclared"
    assert advisories[0].resolver_id == "ledger_iva_aggregation"


def test_the_committed_revision_raises_no_advisory_in_the_envelope(tmp_path: Path) -> None:
    """Against the committed revision, a covered row stays silent."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        repository.save(
            TransactionCatalogue.from_transactions(
                (_sale("s-1", base="1000.00", iva="210.00"),), authority=pinned_operation_for_tests()
            ),
            operation=pinned_operation_for_tests(),
        )
        with bundled_indexed_authority().operation() as operation:
            resolution = _resolver(repository).resolve(
                CalculationSourceContext(
                    bucket_id=_BUCKET_ID,
                    modelo="303",
                    filing_year=2025,
                    period=_Q1_2025,
                    revision=_revision("303"),
                    operation=operation,
                ),
            )

    assert not [
        diagnostic for diagnostic in resolution.diagnostics if diagnostic.reason == "unrouted_declarable_quantity"
    ]


def test_the_import_base_lands_in_box_32_on_the_committed_revision(tmp_path: Path) -> None:
    """A third-country import's base reaches box [32] and raises no residue advisory.

    Box [32] is the base of "cuotas soportadas en las importaciones de bienes
    corrientes", whose cuota is box [33]; both read the same import rows.
    """
    revision = _revision("303")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        repository.save(
            TransactionCatalogue.from_transactions((_third_country_import(),), authority=pinned_operation_for_tests()),
            operation=pinned_operation_for_tests(),
        )
        with bundled_indexed_authority().operation() as operation:
            resolution = _resolver(repository).resolve(
                CalculationSourceContext(
                    bucket_id=_BUCKET_ID,
                    modelo="303",
                    filing_year=2025,
                    period=_Q1_2025,
                    revision=revision,
                    operation=operation,
                ),
            )

    assert casillas_by_binding(revision)[_M303_IMPORT_BASE_BINDING] == (validated_casilla_id("32"),)
    assert resolution.binding_values[_M303_IMPORT_BASE_BINDING] == Decimal("1000.00")
    assert resolution.binding_values[_M303_IMPORT_CUOTA_BINDING] == Decimal("210.00")
    assert not [
        diagnostic for diagnostic in resolution.diagnostics if diagnostic.reason == "unrouted_declarable_quantity"
    ]


class _InvoiceCatalogueReader:
    def __init__(self, *invoices: Invoice) -> None:
        self._catalogue = InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices})

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self._catalogue


def _zero_rated_eu_service() -> Invoice:
    """A 0 % service invoiced to a German business, recorded under the domestic zero-rate category.

    An invoice with no IVA category is withheld under no regime with its own
    blocking finding, so the category is stated for the base to reach the screen.
    """
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": _BUCKET_ID,
            "kind": InvoiceKind.ISSUED.value,
            "iva_category": IvaCategory("domestic_zero"),
            "invoice_number": "2025-002",
            "issued_at": "2025-01-31",
            "counterparty_name": "Kunde GmbH",
            "counterparty_tax_id": "DE123456788",
            "counterparty_country": "DE",
            "base_total": "1500.00",
            "iva_total": "0.00",
            "grand_total": "1500.00",
            "currency": "EUR",
            "payment_status": "PENDING",
            "lines": [
                {
                    "description": "Servicio de consultoria",
                    "quantity": "1",
                    "unit_price": "1500.00",
                    "subtotal": "1500.00",
                    "iva_rate": IvaRate.from_registry("RATE_0").value,
                    "iva_amount": "0.00",
                },
            ],
        },
    )


def test_an_unrouted_invoice_base_is_named_by_its_invoice_date_and_amount(tmp_path: Path) -> None:
    """The note a blocked check rests on names the record, its date and the amount it leaves out.

    A base no box of the committed Modelo 303 draws still blocks; the note must
    tell the filer which invoice to correct, not only that some record is wrong.
    """
    invoice = _zero_rated_eu_service()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        resolver = LedgerIvaAggregationSourceResolver(
            transaction_repository=repository,
            invoice_catalogue_read_ports=InvoiceCatalogueReadPorts(
                invoice_reader=_InvoiceCatalogueReader(invoice),
                transaction_reader=_EmptyTransactionCatalogueReader(),
            ),
            prorrata_register_repository=ProrrataRegisterRepository(bucket_id=_BUCKET_ID),
            investment_asset_register=BienesInversionIvaRegister(),
            investment_asset_profile_id=_BUCKET_ID,
        )
        with bundled_indexed_authority().operation() as operation:
            resolution = resolver.resolve(
                CalculationSourceContext(
                    bucket_id=_BUCKET_ID,
                    modelo="303",
                    filing_year=2025,
                    period=_Q1_2025,
                    revision=_revision("303"),
                    operation=operation,
                ),
            )

    (note,) = [
        diagnostic for diagnostic in resolution.diagnostics if diagnostic.reason == "unrouted_declarable_quantity"
    ]
    assert note.source_ref == f"invoice:{invoice.invoice_id}"
    assert note.fact == CalculationNoteFact.of(
        CalculationNoteSentence.UNROUTED_IVA_BASE,
        rows=(f"invoice:{invoice.invoice_id}:0",),
        row_date="2025-01-31",
        row_amount=Decimal("1500.00"),
    )
    assert "base_amount_sum" in note.message
    assert "domestic_zero" in note.message


def test_the_advisory_names_the_categories_carrying_the_residue(tmp_path: Path) -> None:
    """A live residue advisory identifies the category carrying the amount, and only that one.

    The ledger holds a routed domestic sale beside a third-country import whose
    base the stripped revision leaves undrawn, so the advisory has to single out
    the import category rather than every category present.
    """
    revision = _revision_without_import_base(_revision("303"))
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        repository.save(
            TransactionCatalogue.from_transactions(
                (_sale("s-1", base="500.00", iva="105.00"), _third_country_import()),
                authority=pinned_operation_for_tests(),
            ),
            operation=pinned_operation_for_tests(),
        )
        with bundled_indexed_authority().operation() as operation:
            resolution = _resolver(repository).resolve(
                CalculationSourceContext(
                    bucket_id=_BUCKET_ID,
                    modelo="303",
                    filing_year=2025,
                    period=_Q1_2025,
                    revision=revision,
                    operation=operation,
                ),
            )

    advisories = [
        diagnostic for diagnostic in resolution.diagnostics if diagnostic.reason == "unrouted_declarable_quantity"
    ]
    assert len(advisories) == 1, "the import base residue must surface exactly one advisory"
    message = advisories[0].message
    assert "base_amount_sum" in message
    assert "import_third_country" in message
    assert "1000.00" in message, "the advisory must name the import base, not the routed sale base"
    for covered in (
        "domestic_general",
        "domestic_reduced",
        "domestic_super_reduced",
        "intra_community_acquisition_reverse_charge",
        "intra_community_service_acquisition_reverse_charge",
    ):
        assert covered not in message, f"{covered} draws base on this revision and must not be blamed"


def _envelope_years() -> tuple[int, ...]:
    """Every filing year the registry supports, read off its envelope."""
    support = published_authority_operation().modelo_directory("303").supported_filing_years
    assert support is not None
    upper = support.hard_ceiling if support.hard_ceiling is not None else support.horizon
    return tuple(range(support.floor, upper + 1))


def _exempt_row(provider_id: str, *, on: date, direction: TransactionDirection) -> Transaction:
    """A domestic operation exempt under LIVA art. 20: a base and no cuota."""
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=on,
        value_date=on,
        amount=Decimal("8000.00"),
        currency="EUR",
        counterparty="Paciente particular",
        description=f"operacion exenta {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="f" * 64,
            source_row_index=3,
            source_format=SourceFormat.MANUAL,
            ingested_at=_NOW,
            provider_name="manual",
        ),
        raw_fields={"row": provider_id},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": direction,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": Decimal("8000.00"),
            "iva_rate": Decimal("0"),
            "iva_amount": Decimal("0.00"),
            "iva_category": IvaCategory("domestic_exempt"),
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": _NOW,
            "classified_by": "manual",
        },
    )


def _resolve_exempt(
    tmp_path: Path,
    modelo: str,
    period: Period,
    row: Transaction,
    *,
    register: ProrrataRegister | None = None,
    operation: PinnedAuthorityOperation,
) -> tuple[ModeloRevision, CalculationSourceResolution]:
    """Resolve one exempt row against the revision the registry selects for ``period``, at calculation grade."""
    revision = (
        published_authority_operation()
        .snapshot(
            modelo,
            filing_year=period.filing_year,
            period=period.registry_token,
            grade=RegistryAuthorityGrade.CALCULATION,
        )
        .revision
    )
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        repository.save(TransactionCatalogue.from_transactions((row,), authority=operation), operation=operation)
        if register is not None:
            ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=profile.repository).save(
                register, operation=published_authority_operation()
            )
        with bundled_indexed_authority().operation() as operation:
            resolution = _resolver(repository).resolve(
                CalculationSourceContext(
                    bucket_id=_BUCKET_ID,
                    modelo=modelo,
                    filing_year=period.filing_year,
                    period=period,
                    revision=revision,
                    operation=operation,
                ),
            )
    return revision, resolution


def _apportioning_register(ejercicio: int) -> ProrrataRegister:
    """A general prorrata for ``ejercicio`` carried from the prior year's final-period 303."""
    prior = published_authority_operation().snapshot("303", filing_year=ejercicio - 1, period="4T")
    return ProrrataRegister(
        entries=(
            ProrrataRegisterEntry(
                ejercicio=ejercicio,
                regime=ProrrataRegisterRegime.from_registry("general"),
                especial_transition=None,
                provisional_percentage=Decimal("80"),
                provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
                source_observation_ref=f"303:{ejercicio - 1}:4T",
                source_registry_snapshot_refs=(prior.snapshot_ref,),
            ),
        ),
    )


def _source_refs(resolution: CalculationSourceResolution) -> tuple[str, ...]:
    return tuple(item.source_ref for item in resolution.provenance)


def _reasons(resolution: CalculationSourceResolution) -> list[str]:
    return [diagnostic.reason for diagnostic in resolution.diagnostics]


def test_an_exempt_sale_without_deduction_right_is_left_to_the_prorrata_on_the_periodic_return(
    tmp_path: Path,
) -> None:
    """Modelo 303 has no box for the base of an art. 20 exempt sale; it only drives the prorrata.

    The base is accounted for, so it raises no blocking unrouted quantity, while the
    advisory that the base is represented in no box of the revision stays.
    """
    for year in _envelope_years():
        period = Period.from_year_and_code(year, "1T")
        row = _exempt_row("asistencia-1", on=period.start_date, direction=TransactionDirection.INCOMING)
        _, resolution = _resolve_exempt(
            tmp_path / str(year), "303", period, row, operation=pinned_operation_for_tests()
        )

        assert "unrouted_declarable_quantity" not in _reasons(resolution), year
        assert "structurally_unroutable_base_category" in _reasons(resolution), year


def test_an_exempt_sale_left_to_an_unapplied_prorrata_is_recorded_for_the_verify_gate(tmp_path: Path) -> None:
    """LIVA art. 102.Uno: with no apportionment applied, the calculation records the exempt output it left over."""
    period = Period.from_year_and_code(max(_envelope_years()), "1T")
    row = _exempt_row("asistencia-1", on=period.start_date, direction=TransactionDirection.INCOMING)

    _, resolution = _resolve_exempt(tmp_path, "303", period, row, operation=pinned_operation_for_tests())

    assert recorded_prorrata_only_exempt_output(_source_refs(resolution)) == 1
    assert recorded_prorrata_apportionment(_source_refs(resolution)) is None


def test_an_exempt_sale_under_an_applied_prorrata_records_no_exempt_output_marker(tmp_path: Path) -> None:
    period = Period.from_year_and_code(max(_envelope_years()), "1T")
    row = _exempt_row("asistencia-1", on=period.start_date, direction=TransactionDirection.INCOMING)

    _, resolution = _resolve_exempt(
        tmp_path,
        "303",
        period,
        row,
        register=_apportioning_register(period.filing_year),
        operation=pinned_operation_for_tests(),
    )

    assert recorded_prorrata_apportionment(_source_refs(resolution)) is not None
    assert recorded_prorrata_only_exempt_output(_source_refs(resolution)) is None


def test_a_received_exempt_base_records_no_exempt_output_marker(tmp_path: Path) -> None:
    period = Period.from_year_and_code(max(_envelope_years()), "1T")
    row = _exempt_row("seguro-1", on=period.start_date, direction=TransactionDirection.OUTGOING)

    _, resolution = _resolve_exempt(tmp_path, "303", period, row, operation=pinned_operation_for_tests())

    assert recorded_prorrata_only_exempt_output(_source_refs(resolution)) is None


def test_a_received_exempt_base_is_owed_to_no_box_of_the_periodic_return(tmp_path: Path) -> None:
    """The Modelo 303 instructions keep exempt purchases out of the IVA deducible section; the 390 declares them.

    The advisory that no box of the revision represents the base stays, so the omission is never silent.
    """
    for year in _envelope_years():
        period = Period.from_year_and_code(year, "1T")
        row = _exempt_row("seguro-1", on=period.start_date, direction=TransactionDirection.OUTGOING)
        _, resolution = _resolve_exempt(
            tmp_path / str(year), "303", period, row, operation=pinned_operation_for_tests()
        )

        assert "unrouted_declarable_quantity" not in _reasons(resolution), year
        (note,) = [
            diagnostic
            for diagnostic in resolution.diagnostics
            if diagnostic.reason == "structurally_unroutable_base_category"
        ]
        assert "domestic_exempt" in note.message, year


def test_an_exempt_purchase_that_bore_a_cuota_is_left_out_and_named(tmp_path: Path) -> None:
    """A cuota contradicts the exemption, so the row asks for a correction and is never passed over as exempt."""
    period = Period.from_year_and_code(max(_envelope_years()), "1T")
    exempt = _exempt_row("seguro-1", on=period.start_date, direction=TransactionDirection.OUTGOING)
    row = exempt.model_copy(update={"iva_amount": Decimal("10.00")})

    _, resolution = _resolve_exempt(tmp_path, "303", period, row, operation=pinned_operation_for_tests())

    (note,) = resolution.diagnostics
    assert note.reason == "ledger_movement_incomplete"
    assert note.message.endswith("cuota_on_zero_rated_row")


def test_the_annual_summary_never_drops_an_exempt_sale_base(tmp_path: Path) -> None:
    """The exclusion belongs to the periodic return: on Modelo 390 the base is drawn or reported, never lost."""
    for year in _envelope_years():
        period = Period.from_year_and_code(year, "0A")
        row = _exempt_row("asistencia-1", on=period.start_date, direction=TransactionDirection.INCOMING)
        revision, resolution = _resolve_exempt(
            tmp_path / str(year), "390", period, row, operation=pinned_operation_for_tests()
        )

        drawn = sum(
            (
                resolution.binding_values.get(binding.id, Decimal("0"))
                for binding in revision.bindings
                if binding.source.value == "ledger_iva_aggregation"
                and getattr(binding.provider, "fact", None) == "base_amount_sum"
            ),
            Decimal("0"),
        )
        assert drawn == Decimal("8000.00") or "unrouted_declarable_quantity" in _reasons(resolution), year
