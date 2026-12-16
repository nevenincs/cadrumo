"""Prorrata apportionment regressions for the shared IVA ledger path.

See Also:
    :func:`~application.aggregation.iva_ledger.aggregate_iva_ledger_observations_from_repositories`
        Repository-backed aggregation path that loads the active prorrata
        register and emits the apportionment carrier under test.
    :func:`~application.aggregation.iva_ledger.resolve_iva_ledger_binding_values`
        Binding resolver wrapper that applies prorrata only to deducible cuota
        bindings.
    :mod:`~domain.prorrata_register`
        Register model used to record ``NINGUNA`` and active ``GENERAL``
        scenarios in these regressions.
    :class:`~application.aggregation.modelo_bindings_iva.LedgerIvaAggregationSourceResolver`
        Production source-mesh route that threads the same aggregation and
        binding resolver.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.prorrata_register import ProrrataRegisterRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.aggregation import iva_ledger
from cadrumo.application.aggregation.errors import AggregationValidationError
from cadrumo.application.aggregation.iva_ledger import (
    IvaLedgerSettlementApportionment,
    IvaLedgerSettlementSectorPercentage,
)
from cadrumo.application.aggregation.iva_ledger_apportionment import resolve_iva_ledger_binding_values
from cadrumo.core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from cadrumo.core.period import Period
from cadrumo.core.prorrata_register import (
    ProrrataProvisionalProvenance,
    ProrrataRegisterRegime,
    SectorDiferenciadoLetra,
)
from cadrumo.domain.bienes_inversion.register import BienesInversionIvaRegister
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.ids import BindingId
from cadrumo.domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from cadrumo.domain.iva.prorrata import InputClassification
from cadrumo.domain.prorrata_register.register import ProrrataRegister, ProrrataRegisterEntry, SectorDefinition
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat

from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]


_BUCKET_ID = "78787878-7878-4878-8878-787878787878"
_PERIOD = Period.from_year_and_code(2026, "1T")
_DEVENGADO_CUOTA_BINDING: BindingId = "modelo-303-iva-repercutido-general-cuota"
_DEDUCIBLE_BASE_BINDING: BindingId = "modelo-303-iva-soportado-interiores-base"
_DEDUCIBLE_CUOTA_BINDING: BindingId = "modelo-303-iva-soportado-interiores-cuota"


def _prior_m303_snapshot_ref():
    return published_authority_operation().snapshot("303", filing_year=2025, period="4T").snapshot_ref


def _deduction_authority(provider_id: str) -> dict[str, object]:
    return {
        "deduction_fact_kind": IvaDeductionFactKind.from_registry("domestic_current"),
        "deduction_provenance": IvaDeductionClassificationProvenance(
            authority=IvaDeductionEvidenceAuthority.from_registry("invoice_evidence"),
            source_locator=f"invoice:{provider_id}",
            evidence_digest="7" * 64,
        ),
    }


def aggregate_iva_ledger_observations_from_repositories(
    *,
    bucket_id: str,
    period: Period,
    transaction_repository: TransactionCatalogueRepository,
    invoice_reader: InvoiceCatalogueRepository,
    operation: PinnedAuthorityOperation,
):
    """Exercise the injected-repository path with its explicit asset authority."""
    return iva_ledger.aggregate_iva_ledger_observations_from_repositories(
        bucket_id=bucket_id,
        period=period,
        transaction_repository=transaction_repository,
        invoice_reader=invoice_reader,
        prorrata_register_repository=ProrrataRegisterRepository(bucket_id=bucket_id),
        investment_asset_register=BienesInversionIvaRegister(),
        investment_asset_profile_id=bucket_id,
        operation=operation,
    )


def _raw_transaction(
    provider_id: str,
    *,
    amount: Decimal = Decimal("60.50"),
    counterparty: str = "Proveedor plenamente deducible",
) -> RawTransaction:
    return RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=date(2026, 2, 10),
        value_date=date(2026, 2, 10),
        amount=amount,
        currency="EUR",
        counterparty=counterparty,
        description=f"ledger row {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="7" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime(2026, 2, 11, 12, 0, tzinfo=UTC),
            provider_name="manual-ledger",
        ),
        raw_fields={"source_kind": "ledger_transaction"},
    )


def fully_taxable_purchase_row(provider_id: str) -> Transaction:
    return Transaction.model_validate(
        {
            "raw": _raw_transaction(provider_id),
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
            "category_id": "fully_taxable_purchase",
            "taxable_base": Decimal("50.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("10.50"),
            **_deduction_authority(provider_id),
            "classified_at": datetime(2026, 2, 11, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )


def _classified_purchase(provider_id: str, classification: InputClassification) -> Transaction:
    """A fully-domestic 21% purchase carrying an art. 106 input_classification.

    Same base/cuota shape as :func:`fully_taxable_purchase_row` (taxable_base
    50.00, iva 10.50) so the three art. 106 reglas can be exercised against a
    single deducible cuota binding.
    """
    return Transaction.model_validate(
        {
            "raw": _raw_transaction(provider_id),
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
            "category_id": "classified_purchase",
            "taxable_base": Decimal("50.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("10.50"),
            "input_classification": classification,
            **_deduction_authority(provider_id),
            "classified_at": datetime(2026, 2, 11, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )


def fully_taxable_sale_row(provider_id: str) -> Transaction:
    return Transaction.model_validate(
        {
            "raw": _raw_transaction(
                provider_id,
                amount=Decimal("121.00"),
                counterparty="Cliente plenamente sujeto",
            ),
            "direction": TransactionDirection.INCOMING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
            "category_id": "fully_taxable_sale",
            "taxable_base": Decimal("100.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("21.00"),
            "classified_at": datetime(2026, 2, 11, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )


def _canonical_binding_bytes(values: Mapping[BindingId, Decimal]) -> bytes:
    return json.dumps(
        {binding_id: str(values[binding_id]) for binding_id in sorted(values)},
        separators=(",", ":"),
        sort_keys=True,
    ).encode()


def test_repository_aggregation_refuses_an_implicit_prorrata_store(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """A caller must name the encrypted register it expects to consume."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (fully_taxable_purchase_row("missing-prorrata-owner"),), authority=authority_operation
            ),
            operation=authority_operation,
        )

        with pytest.raises(TypeError, match="prorrata_register_repository"):
            cast(Any, iva_ledger.aggregate_iva_ledger_observations_from_repositories)(
                bucket_id=_BUCKET_ID,
                period=_PERIOD,
                transaction_repository=tx_repo,
                investment_asset_register=BienesInversionIvaRegister(),
                investment_asset_profile_id=_BUCKET_ID,
            )


def test_non_prorrata_register_keeps_fully_taxable_deducible_aggregation_byte_identical(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A taxpayer recorded as no-prorrata keeps the previous full-deduction output."""
    revision = published_authority_operation().revision_with_export_layouts("303", "2022")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (fully_taxable_purchase_row("purchase-full"),), authority=authority_operation
            ),
            operation=authority_operation,
        )

        baseline = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        baseline_binding_bytes = _canonical_binding_bytes(
            resolve_iva_ledger_binding_values(
                revision,
                baseline.observations,
                prorrata_apportionment=baseline.prorrata_apportionment,
                operation=authority_operation,
            ),
        )
        baseline_aggregation_bytes = baseline.model_dump_json().encode()

        ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=objects).save(
            ProrrataRegister(
                entries=(
                    ProrrataRegisterEntry(
                        ejercicio=2026,
                        regime=ProrrataRegisterRegime.from_registry("ninguna"),
                        especial_transition=None,
                        source_registry_snapshot_refs=(),
                    ),
                ),
            ),
            operation=published_authority_operation(),
        )
        non_prorrata = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        non_prorrata_binding_bytes = _canonical_binding_bytes(
            resolve_iva_ledger_binding_values(
                revision,
                non_prorrata.observations,
                prorrata_apportionment=non_prorrata.prorrata_apportionment,
                operation=authority_operation,
            ),
        )

    assert non_prorrata.model_dump_json().encode() == baseline_aggregation_bytes
    assert non_prorrata_binding_bytes == baseline_binding_bytes


def test_general_prorrata_register_reduces_deducible_cuota_without_reducing_base(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The active provisional percentage bites only on deducible IVA cuota fields."""
    revision = published_authority_operation().revision_with_export_layouts("303", "2022")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (
                    fully_taxable_sale_row("sale-full"),
                    fully_taxable_purchase_row("purchase-prorrata"),
                ),
                authority=authority_operation,
            ),
            operation=authority_operation,
        )

        baseline = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        baseline_values = resolve_iva_ledger_binding_values(
            revision,
            baseline.observations,
            prorrata_apportionment=baseline.prorrata_apportionment,
            operation=authority_operation,
        )

        ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=objects).save(
            ProrrataRegister(
                entries=(
                    ProrrataRegisterEntry(
                        ejercicio=2026,
                        regime=ProrrataRegisterRegime.from_registry("general"),
                        especial_transition=None,
                        provisional_percentage=Decimal("80"),
                        provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
                        source_observation_ref="303:2025:4T",
                        source_registry_snapshot_refs=(_prior_m303_snapshot_ref(),),
                    ),
                ),
            ),
            operation=published_authority_operation(),
        )
        apportioned = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        apportioned_values = resolve_iva_ledger_binding_values(
            revision,
            apportioned.observations,
            prorrata_apportionment=apportioned.prorrata_apportionment,
            operation=authority_operation,
        )

    assert baseline.prorrata_apportionment is None
    assert apportioned.prorrata_apportionment is not None
    assert apportioned.prorrata_apportionment.percentage == Decimal("80")
    assert apportioned.prorrata_apportionment.regime == ProrrataRegisterRegime.from_registry("general")
    assert apportioned.prorrata_apportionment.provenance == ProrrataProvisionalProvenance.from_registry(
        "carried_prior_definitiva"
    )
    assert apportioned_values[_DEDUCIBLE_CUOTA_BINDING] < baseline_values[_DEDUCIBLE_CUOTA_BINDING]
    assert apportioned_values[_DEDUCIBLE_BASE_BINDING] == baseline_values[_DEDUCIBLE_BASE_BINDING]
    assert apportioned_values[_DEVENGADO_CUOTA_BINDING] == baseline_values[_DEVENGADO_CUOTA_BINDING]


def _seed_register(
    objects: SecureObjectRepository,
    *,
    regime: ProrrataRegisterRegime,
    percentage: Decimal,
) -> None:
    ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=objects).save(
        ProrrataRegister(
            entries=(
                ProrrataRegisterEntry(
                    ejercicio=2026,
                    regime=regime,
                    especial_transition=None,
                    provisional_percentage=percentage,
                    provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
                    source_observation_ref="303:2025:4T",
                    source_registry_snapshot_refs=(_prior_m303_snapshot_ref(),),
                ),
            ),
        ),
        operation=published_authority_operation(),
    )


def test_general_regime_apportionment_is_byte_identical_to_pre_especial(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The GENERAL path stays the flat `cuota * percentage` behaviour.

    The deducible cuota is pinned to the exact pre-especial value
    (10.50 * 80% = 8.400): the regime-aware branch must not perturb a single
    Decimal on the general path. The base and devengado bindings are untouched.
    """
    revision = published_authority_operation().revision_with_export_layouts("303", "2022")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (
                    fully_taxable_sale_row("sale-general"),
                    fully_taxable_purchase_row("purchase-general"),
                ),
                authority=authority_operation,
            ),
            operation=authority_operation,
        )
        _seed_register(objects, regime=ProrrataRegisterRegime.from_registry("general"), percentage=Decimal("80"))
        aggregation = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        values = resolve_iva_ledger_binding_values(
            revision,
            aggregation.observations,
            prorrata_apportionment=aggregation.prorrata_apportionment,
            operation=authority_operation,
        )

    assert aggregation.prorrata_apportionment is not None
    assert aggregation.prorrata_apportionment.regime == ProrrataRegisterRegime.from_registry("general")
    # 10.50 * 80/100 == 8.400, exactly as the pre-especial flat multiplier produced.
    assert values[_DEDUCIBLE_CUOTA_BINDING] == Decimal("10.50") * (Decimal("80") / Decimal("100"))
    assert values[_DEDUCIBLE_CUOTA_BINDING] == Decimal("8.400")
    assert values[_DEDUCIBLE_BASE_BINDING] == Decimal("50.00")
    assert values[_DEVENGADO_CUOTA_BINDING] == Decimal("21.00")


def test_especial_regime_routes_each_input_by_art_106_classification(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Prorrata especial routes deducible cuota per LIVA art. 106.Uno reglas.

    Three domestic 21% purchases each carrying iva cuota 10.50 are classified
    exclusively-deductible (regla 1.ª, 100%), exclusively-non-deductible
    (regla 2.ª, 0%) and common-use (regla 3.ª, the general 80%). The deducible
    interiores cuota is therefore 10.50 (full) + 0 (dropped) + 8.40 (10.50*80%)
    = 18.90 — an art. 106 result, not the flat general 80% of the whole
    (which would be 25.20). Bases stay full; devengado is untouched.
    """
    revision = published_authority_operation().revision_with_export_layouts("303", "2022")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (
                    fully_taxable_sale_row("sale-especial"),
                    _classified_purchase("buy-excl-ded", InputClassification.from_registry("exclusively_deductible")),
                    _classified_purchase(
                        "buy-excl-non", InputClassification.from_registry("exclusively_non_deductible")
                    ),
                    _classified_purchase("buy-common", InputClassification.from_registry("common")),
                ),
                authority=authority_operation,
            ),
            operation=authority_operation,
        )
        _seed_register(objects, regime=ProrrataRegisterRegime.from_registry("especial"), percentage=Decimal("80"))
        aggregation = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        values = resolve_iva_ledger_binding_values(
            revision,
            aggregation.observations,
            prorrata_apportionment=aggregation.prorrata_apportionment,
            operation=authority_operation,
        )

    assert aggregation.prorrata_apportionment is not None
    assert aggregation.prorrata_apportionment.regime == ProrrataRegisterRegime.from_registry("especial")
    # regla 1.ª (100%) + regla 2.ª (0%) + regla 3.ª (general 80%): 10.50 + 0 + 8.40.
    assert values[_DEDUCIBLE_CUOTA_BINDING] == Decimal("10.50") + Decimal("10.50") * (Decimal("80") / Decimal("100"))
    assert values[_DEDUCIBLE_CUOTA_BINDING] == Decimal("18.900")
    # Strictly less than the flat general 80% of the whole 31.50 soportado (25.20).
    assert values[_DEDUCIBLE_CUOTA_BINDING] < Decimal("31.50") * (Decimal("80") / Decimal("100"))
    # Bases are declared in full under especial (only cuotas apportion).
    assert values[_DEDUCIBLE_BASE_BINDING] == Decimal("150.00")
    assert values[_DEVENGADO_CUOTA_BINDING] == Decimal("21.00")


def test_especial_all_common_reduces_to_general_byte_identical(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """An all-common especial bucket collapses to the general result, byte-identical.

    Especial reuses the one canonical binding resolver: when every input is
    common-use (regla 3.ª), the art. 106 routing must reproduce the general
    percentage applied to the whole deducible cuota, proving especial is an
    extension of the single aggregation path rather than a fork.
    """
    revision = published_authority_operation().revision_with_export_layouts("303", "2022")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (
                    fully_taxable_sale_row("sale-cmp"),
                    _classified_purchase("buy-common-a", InputClassification.from_registry("common")),
                    _classified_purchase("buy-common-b", InputClassification.from_registry("common")),
                ),
                authority=authority_operation,
            ),
            operation=authority_operation,
        )
        _seed_register(objects, regime=ProrrataRegisterRegime.from_registry("especial"), percentage=Decimal("80"))
        especial = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        especial_bytes = _canonical_binding_bytes(
            resolve_iva_ledger_binding_values(
                revision,
                especial.observations,
                prorrata_apportionment=especial.prorrata_apportionment,
                operation=authority_operation,
            ),
        )

        _seed_register(objects, regime=ProrrataRegisterRegime.from_registry("general"), percentage=Decimal("80"))
        general = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        general_bytes = _canonical_binding_bytes(
            resolve_iva_ledger_binding_values(
                revision,
                general.observations,
                prorrata_apportionment=general.prorrata_apportionment,
                operation=authority_operation,
            ),
        )

    assert especial.prorrata_apportionment is not None
    assert especial.prorrata_apportionment.regime == ProrrataRegisterRegime.from_registry("especial")
    assert especial_bytes == general_bytes


def test_especial_refuses_an_unclassified_deducible_input(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Prorrata especial refuses a deducible input with no art. 106 classification.

    Art. 106.Uno routes each cuota by its use: full, none, or the general
    percentage only for common-use inputs. An unclassified input has no rule,
    so it is refused rather than treated as common use, which would deduct
    the general percentage of a cuota that may be wholly deductible or wholly
    non-deductible.
    """
    revision = published_authority_operation().revision_with_export_layouts("303", "2022")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (
                    fully_taxable_sale_row("sale-unclassified"),
                    _classified_purchase("buy-common", InputClassification.from_registry("common")),
                    fully_taxable_purchase_row("buy-unclassified"),
                ),
                authority=authority_operation,
            ),
            operation=authority_operation,
        )
        _seed_register(objects, regime=ProrrataRegisterRegime.from_registry("especial"), percentage=Decimal("80"))
        aggregation = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        with pytest.raises(AggregationValidationError) as raised:
            resolve_iva_ledger_binding_values(
                revision,
                aggregation.observations,
                prorrata_apportionment=aggregation.prorrata_apportionment,
                operation=authority_operation,
            )

    assert str(raised.value) == "aggregation.iva_ledger.errors.especial_missing_input_classification"


# --- Sectores diferenciados (LIVA arts. 9.1.c / 101) --------------------------


def _sectored_purchase(provider_id: str, sector_id: str | None) -> Transaction:
    """A fully-domestic 21% purchase (base 50, cuota 10.50) tagged to a sector.

    ``sector_id`` ``None`` is a common-use input; a value references a declared
    differentiated sector so the sector-aware apportionment applies that sector's
    percentage.
    """
    payload: dict[str, object] = {
        "raw": _raw_transaction(provider_id),
        "direction": TransactionDirection.OUTGOING,
        "business_classification": BusinessClassification.BUSINESS,
        "source_jurisdiction": "ES",
        "group_label": None,
        "category_id": "sectored_purchase",
        "taxable_base": Decimal("50.00"),
        "iva_rate": Decimal("0.21"),
        "iva_amount": Decimal("10.50"),
        **_deduction_authority(provider_id),
        "classified_at": datetime(2026, 2, 11, 13, 0, tzinfo=UTC),
        "classified_by": "manual",
    }
    if sector_id is None:
        payload["input_classification"] = InputClassification.from_registry("common")
    else:
        payload["prorrata_sector_id"] = sector_id
    return Transaction.model_validate(payload)


def _sector_entry(sector_id: str | None, percentage: Decimal) -> ProrrataRegisterEntry:
    return ProrrataRegisterEntry(
        ejercicio=2026,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        sector_id=sector_id,
        provisional_percentage=percentage,
        provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
        source_observation_ref=f"303:2025:4T:{sector_id or 'comun'}",
        source_registry_snapshot_refs=(_prior_m303_snapshot_ref(),),
    )


def test_single_sector_all_inputs_equals_whole_entity_general_byte_identical(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A one-sector register with every input in that sector equals whole-entity general.

    Routing every deducible cuota through a single differentiated sector at 80%
    must reproduce, byte-for-byte, the whole-entity general 80% result — proving
    the sector-aware path composes correctly and does not perturb the aggregate
    when the partition is trivial.
    """
    revision = published_authority_operation().revision_with_export_layouts("303", "2022")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (
                    fully_taxable_sale_row("sale-1sec"),
                    _sectored_purchase("buy-1sec-a", "comercio"),
                    _sectored_purchase("buy-1sec-b", "comercio"),
                ),
                authority=authority_operation,
            ),
            operation=authority_operation,
        )
        ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=objects).save(
            ProrrataRegister(
                entries=(
                    _sector_entry(None, Decimal("80")),
                    _sector_entry("comercio", Decimal("80")),
                ),
                sector_definitions=(
                    SectorDefinition(
                        sector_id="comercio",
                        letra=SectorDiferenciadoLetra.from_registry("a"),
                        member_activity_codes=("4711",),
                    ),
                ),
            ),
            operation=published_authority_operation(),
        )
        sectored = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        sectored_bytes = _canonical_binding_bytes(
            resolve_iva_ledger_binding_values(
                revision,
                sectored.observations,
                prorrata_apportionment=sectored.prorrata_apportionment,
                operation=authority_operation,
            ),
        )

        # Untag every purchase and drop the partition: whole-entity general 80%.
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (
                    fully_taxable_sale_row("sale-1sec"),
                    _sectored_purchase("buy-1sec-a", None),
                    _sectored_purchase("buy-1sec-b", None),
                ),
                authority=authority_operation,
            ),
            operation=authority_operation,
        )
        ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=objects).save(
            ProrrataRegister(entries=(_sector_entry(None, Decimal("80")),)),
            operation=published_authority_operation(),
        )
        whole_entity = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        whole_entity_bytes = _canonical_binding_bytes(
            resolve_iva_ledger_binding_values(
                revision,
                whole_entity.observations,
                prorrata_apportionment=whole_entity.prorrata_apportionment,
                operation=authority_operation,
            ),
        )

    assert sectored.prorrata_apportionment is not None
    assert sectored.prorrata_apportionment.sector_apportionments  # sectorized carrier
    assert whole_entity.prorrata_apportionment is not None
    assert not whole_entity.prorrata_apportionment.sector_apportionments  # whole-entity carrier
    assert sectored_bytes == whole_entity_bytes


def test_each_input_routes_to_its_own_sector_percentage(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Two differentiated sectors (>50pp spread) each apply their own percentage.

    Wiring proof for the per-sector routing: a purchase in the high-deduction
    sector (90%), a purchase in the low-deduction sector (20%, a 70-point spread)
    and a common-use purchase (art. 104.Dos common 50%) each contribute their own
    apportioned cuota. The declared-sector percentages must each bite on their
    own input, not a single whole-entity percentage across all three. The exact
    figure is an oracle claim proven in the verification test; here the
    structural claim is that the three percentages are applied independently.
    """
    revision = published_authority_operation().revision_with_export_layouts("303", "2022")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (
                    fully_taxable_sale_row("sale-2sec"),
                    _sectored_purchase("buy-high", "comercio"),
                    _sectored_purchase("buy-low", "arrendamiento"),
                    _sectored_purchase("buy-common", None),
                ),
                authority=authority_operation,
            ),
            operation=authority_operation,
        )
        ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=objects).save(
            ProrrataRegister(
                entries=(
                    _sector_entry(None, Decimal("50")),
                    _sector_entry("comercio", Decimal("90")),
                    _sector_entry("arrendamiento", Decimal("20")),
                ),
                sector_definitions=(
                    SectorDefinition(
                        sector_id="comercio",
                        letra=SectorDiferenciadoLetra.from_registry("a"),
                        member_activity_codes=("4711",),
                    ),
                    SectorDefinition(
                        sector_id="arrendamiento",
                        letra=SectorDiferenciadoLetra.from_registry("a"),
                        member_activity_codes=("6820",),
                    ),
                ),
            ),
            operation=published_authority_operation(),
        )
        aggregation = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        values = resolve_iva_ledger_binding_values(
            revision,
            aggregation.observations,
            prorrata_apportionment=aggregation.prorrata_apportionment,
            operation=authority_operation,
        )

    apportionment = aggregation.prorrata_apportionment
    assert apportionment is not None
    # The common (art. 104.Dos) percentage is the top-level carrier percentage.
    assert apportionment.percentage == Decimal("50")
    # Both sectors resolve independently with a >50-point spread.
    by_sector = {sector.sector_id: sector.percentage for sector in apportionment.sector_apportionments}
    assert by_sector == {"comercio": Decimal("90"), "arrendamiento": Decimal("20")}
    assert max(by_sector.values()) - min(by_sector.values()) > Decimal("50")
    # comercio 10.50*90% + arrendamiento 10.50*20% + common 10.50*50%.
    expected = (
        Decimal("10.50") * (Decimal("90") / Decimal("100"))
        + Decimal("10.50") * (Decimal("20") / Decimal("100"))
        + Decimal("10.50") * (Decimal("50") / Decimal("100"))
    )
    assert values[_DEDUCIBLE_CUOTA_BINDING] == expected
    # Not a single whole-entity percentage across the 31.50 soportado.
    for single in (Decimal("90"), Decimal("50"), Decimal("20")):
        assert values[_DEDUCIBLE_CUOTA_BINDING] != Decimal("31.50") * (single / Decimal("100"))
    # Bases stay full; devengado untouched.
    assert values[_DEDUCIBLE_BASE_BINDING] == Decimal("150.00")
    assert values[_DEVENGADO_CUOTA_BINDING] == Decimal("21.00")

    sector_input = next(row for row in aggregation.observations if row.prorrata_sector_id == "comercio")
    with pytest.raises(
        AggregationValidationError,
        match=r"aggregation\.iva_ledger\.errors\.sectorized_input_missing_sector_identity",
    ):
        resolve_iva_ledger_binding_values(
            revision,
            (sector_input.model_copy(update={"prorrata_sector_id": None, "input_classification": None}),),
            prorrata_apportionment=apportionment,
            operation=authority_operation,
        )
    with pytest.raises(
        AggregationValidationError,
        match=r"aggregation\.iva_ledger\.errors\.sectorized_input_unknown_sector",
    ):
        resolve_iva_ledger_binding_values(
            revision,
            (sector_input.model_copy(update={"prorrata_sector_id": "unknown"}),),
            prorrata_apportionment=apportionment,
            operation=authority_operation,
        )


@pytest.mark.parametrize(
    ("sector_regime", "message"),
    (
        (None, "aggregation.iva_ledger.errors.differentiated_sector_without_filing_year_entry"),
        ("ninguna", "aggregation.iva_ledger.errors.differentiated_sector_inactive_for_filing_year"),
        ("general", "aggregation.iva_ledger.errors.differentiated_sector_without_provisional_percentage"),
    ),
)
def test_sectorized_register_refuses_missing_inactive_or_unresolved_sector_entry(
    tmp_path: Path,
    sector_regime: str | None,
    message: str,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repository = ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        entries = [_sector_entry(None, Decimal("50"))]
        if sector_regime is not None:
            entries.append(
                ProrrataRegisterEntry.model_validate(
                    {
                        "ejercicio": 2026,
                        "sector_id": "comercio",
                        "regime": sector_regime,
                        "especial_transition": None,
                        "source_registry_snapshot_refs": (),
                    }
                )
            )
        repository.save(
            ProrrataRegister(
                entries=tuple(entries),
                sector_definitions=(
                    SectorDefinition(
                        sector_id="comercio",
                        letra=SectorDiferenciadoLetra.from_registry("a"),
                        member_activity_codes=("4711",),
                    ),
                ),
            ),
            operation=published_authority_operation(),
        )
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository)
        with pytest.raises(AggregationValidationError, match=message):
            iva_ledger.aggregate_iva_ledger_observations_from_repositories(
                bucket_id=_BUCKET_ID,
                period=_PERIOD,
                prorrata_register_repository=repository,
                transaction_repository=tx_repo,
                invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=profile.repository),
                operation=authority_operation,
            )


# --- Settlement liquidation at the definitive percentages (LIVA art. 105.Cuatro) ------


def test_especial_settlement_applies_the_definitive_percentage_to_the_common_slice_only(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """At settlement the regla 3.ª common slice takes the definitive 56 %; the 100 % and 0 % slices stay.

    Three 10,50 cuotas classified exclusively deductible, exclusively
    non-deductible and common deduct 10,50 + 0 + 10,50 x 56 % = 16,38 when the
    settlement liquidation is the quarter they fall in.
    """
    revision = published_authority_operation().revision_with_export_layouts("303", "2022")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (
                    fully_taxable_sale_row("sale-especial-settlement"),
                    _classified_purchase("buy-excl-ded", InputClassification.from_registry("exclusively_deductible")),
                    _classified_purchase(
                        "buy-excl-non", InputClassification.from_registry("exclusively_non_deductible")
                    ),
                    _classified_purchase("buy-common", InputClassification.from_registry("common")),
                ),
                authority=authority_operation,
            ),
            operation=authority_operation,
        )
        _seed_register(objects, regime=ProrrataRegisterRegime.from_registry("especial"), percentage=Decimal("80"))
        aggregation = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        assert aggregation.prorrata_apportionment is not None
        settled = aggregation.prorrata_apportionment.model_copy(
            update={"settlement": IvaLedgerSettlementApportionment(period=_PERIOD, percentage=Decimal("56"))}
        )
        values = resolve_iva_ledger_binding_values(
            revision,
            aggregation.observations,
            prorrata_apportionment=settled,
            operation=authority_operation,
        )

    assert values[_DEDUCIBLE_CUOTA_BINDING] == Decimal("10.50") + Decimal("10.50") * Decimal("0.56")


def test_sectorized_settlement_applies_each_sector_definitive_and_refuses_a_partial_one(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Each sector deducts its settlement quarter at its own definitive percentage (LIVA art. 101.Uno).

    comercio settles at 70 %, arrendamiento at 40 % and the common slice at
    60 %: 10,50 x (70 % + 40 % + 60 %) = 17,85. A settlement that names only
    one of the two declared sectors is refused rather than mixing definitive
    and provisional sectors.
    """
    revision = published_authority_operation().revision_with_export_layouts("303", "2022")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        objects = profile.repository
        tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects)
        tx_repo.save(
            TransactionCatalogue.from_transactions(
                (
                    fully_taxable_sale_row("sale-2sec-settlement"),
                    _sectored_purchase("buy-high", "comercio"),
                    _sectored_purchase("buy-low", "arrendamiento"),
                    _sectored_purchase("buy-common", None),
                ),
                authority=authority_operation,
            ),
            operation=authority_operation,
        )
        ProrrataRegisterRepository(bucket_id=_BUCKET_ID, objects=objects).save(
            ProrrataRegister(
                entries=(
                    _sector_entry(None, Decimal("50")),
                    _sector_entry("comercio", Decimal("90")),
                    _sector_entry("arrendamiento", Decimal("20")),
                ),
                sector_definitions=(
                    SectorDefinition(
                        sector_id="comercio",
                        letra=SectorDiferenciadoLetra.from_registry("a"),
                        member_activity_codes=("4711",),
                    ),
                    SectorDefinition(
                        sector_id="arrendamiento",
                        letra=SectorDiferenciadoLetra.from_registry("a"),
                        member_activity_codes=("6820",),
                    ),
                ),
            ),
            operation=published_authority_operation(),
        )
        aggregation = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET_ID,
            period=_PERIOD,
            transaction_repository=tx_repo,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
            operation=authority_operation,
        )
        assert aggregation.prorrata_apportionment is not None
        both = IvaLedgerSettlementApportionment(
            period=_PERIOD,
            percentage=Decimal("60"),
            sector_percentages=(
                IvaLedgerSettlementSectorPercentage(sector_id="comercio", percentage=Decimal("70")),
                IvaLedgerSettlementSectorPercentage(sector_id="arrendamiento", percentage=Decimal("40")),
            ),
        )
        values = resolve_iva_ledger_binding_values(
            revision,
            aggregation.observations,
            prorrata_apportionment=aggregation.prorrata_apportionment.model_copy(update={"settlement": both}),
            operation=authority_operation,
        )
        partial = both.model_copy(update={"sector_percentages": both.sector_percentages[:1]})
        with pytest.raises(AggregationValidationError) as raised:
            resolve_iva_ledger_binding_values(
                revision,
                aggregation.observations,
                prorrata_apportionment=aggregation.prorrata_apportionment.model_copy(update={"settlement": partial}),
                operation=authority_operation,
            )

    assert values[_DEDUCIBLE_CUOTA_BINDING] == Decimal("10.50") * (Decimal("0.70") + Decimal("0.40") + Decimal("0.60"))
    assert str(raised.value) == "aggregation.iva_ledger.errors.settlement_apportionment_sector_mismatch"
