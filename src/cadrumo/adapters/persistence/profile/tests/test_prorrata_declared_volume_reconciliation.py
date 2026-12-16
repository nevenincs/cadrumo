"""Real annual ledger evidence reaches the prorrata advisory without replacing declarations."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from .....application.aggregation.iva_ledger import aggregate_iva_ledger_observations_from_repositories
from .....application.aggregation.prorrata_volume import project_prorrata_declared_volume_rollup
from .....application.modelo.calculation_notes import BLOCKING_REASONS, note_attention
from .....application.modelo.prorrata_regularizacion_advisory import collect_prorrata_regularizacion_diagnostics
from .....core.casilla_id import validated_casilla_id
from .....core.period import Period
from .....core.prorrata_exclusions import Art104TresExclusion
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.calculations.registry.iva_category_catalogue import require_iva_category
from .....domain.calculations.registry.iva_legal_vocabulary import require_iva_exemption_article
from .....domain.transactions.models import Transaction, TransactionCatalogue
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..bienes_inversion import BienesInversionIvaRegisterRepository
from ..invoices import InvoiceCatalogueRepository
from ..prorrata_register import ProrrataRegisterRepository
from ..transactions import TransactionCatalogueRepository
from .test_iva_ledger_prorrata_apportionment import fully_taxable_purchase_row, fully_taxable_sale_row

_ON_DATE = date(filing_year_envelope().horizon, 6, 15)

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("operation")]
_BUCKET = "108e9631-8e8f-4a81-840f-39ba3e07a70b"
_SETTLEMENT = "4T"


def _sale(
    name: str,
    *,
    authority: PinnedAuthorityOperation,
    category: str = "domestic_general",
    article: str | None = None,
    excluded: bool = False,
    year: int = 2026,
) -> Transaction:
    original = fully_taxable_sale_row(name)
    data = original.model_dump()
    data.pop("transaction_id")
    raw = original.raw.model_dump()
    raw.update(booked_date=date(year, 10, 10), value_date=date(year, 10, 10))
    data.update(raw=raw, iva_category=require_iva_category(category, effective_date=_ON_DATE, authority=authority))
    if category == "domestic_exempt":
        raw["amount"] = Decimal("50")
        data.update(
            taxable_base=Decimal("50"),
            iva_rate=Decimal(0),
            iva_amount=Decimal(0),
            exemption_article=require_iva_exemption_article(
                article, effective_date=date(year, 10, 10), authority=authority
            )
            if (article is not None and article)
            else None,
        )
    if excluded:
        data["art_104_tres_exclusion"] = Art104TresExclusion("non_habitual_real_estate_or_financial")
    return Transaction.model_validate(data)


@pytest.mark.parametrize("unclassified", [False, True])
def test_annual_volume_comparison_preserves_authority_and_marks_incomplete_evidence(
    tmp_path: Path, unclassified: bool
) -> None:
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile,
        bundled_indexed_authority().operation() as operation,
    ):
        transactions = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)
        prorrata = ProrrataRegisterRepository(bucket_id=_BUCKET, objects=profile.repository)
        bienes = BienesInversionIvaRegisterRepository(bucket_id=_BUCKET, objects=profile.repository)
        rows = (
            _sale("first-sale", authority=operation),
            _sale("second-sale", authority=operation),
            _sale(
                "exempt-sale",
                authority=operation,
                category="domestic_exempt",
                article=None if unclassified else "art_20_uno_8",
            ),
            _sale("excluded-sale", authority=operation, excluded=True),
            _sale("prior-year-sale", authority=operation, year=2025),
            fully_taxable_purchase_row("purchase-not-turnover"),
        )
        transactions.save(TransactionCatalogue.from_transactions(rows, authority=operation), operation=operation)
        aggregation = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET,
            period=Period.from_year_and_code(2026, "0A"),
            transaction_repository=transactions,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository),
            prorrata_register_repository=prorrata,
            investment_asset_register=bienes.load(),
            investment_asset_profile_id=_BUCKET,
            operation=operation,
        )
        rollup = project_prorrata_declared_volume_rollup(
            aggregation,
            declared_volume_total=Decimal("999"),
            declared_volume_con_derecho=Decimal("999"),
            operation=operation,
        )
        assert rollup.ledger_volume_con_derecho == Decimal("200")
        assert rollup.ledger_volume_sin_derecho == (Decimal(0) if unclassified else Decimal("50"))
        assert set(rollup.included_ledger_ids) == {rows[0].transaction_id, rows[1].transaction_id} | (
            set() if unclassified else {rows[2].transaction_id}
        )
        assert rollup.art_104_tres_excluded_ledger_ids == (rows[3].transaction_id,)
        assert rollup.unclassified_ledger_ids == ((rows[2].transaction_id,) if unclassified else ())
        values = {
            validated_casilla_id("iva.prorrata-volumen-total", surface="test"): Decimal("999"),
            validated_casilla_id("iva.prorrata-volumen-con-derecho", surface="test"): Decimal("999"),
        }
        original = dict(values)
        diagnostics = collect_prorrata_regularizacion_diagnostics(
            operation.snapshot("303", filing_year=2026, period="4T").revision,
            values,
            modelo="303",
            period_token=_SETTLEMENT,
            filing_year=2026,
            bucket_id=_BUCKET,
            prorrata_register_repository=prorrata,
            transaction_repository=transactions,
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository),
            bienes_inversion_repository=bienes,
            operation=operation,
        )
        reasons = {diagnostic.reason for diagnostic in diagnostics}
        expected = "prorrata_volume_check_unavailable" if unclassified else "prorrata_volume_divergence"
        assert expected in reasons
        assert ("prorrata_volume_divergence" in reasons) is not unclassified
        assert not reasons & BLOCKING_REASONS
        assert values == original
        for diagnostic in diagnostics:
            note_attention(diagnostic.reason, box=None)
        if not unclassified:
            assert any("ledger_sin_derecho_volume" in diagnostic.message for diagnostic in diagnostics)


@pytest.mark.parametrize("period", ["1T", "4T"])
def test_unreadable_register_keeps_its_degraded_storage_advisory(tmp_path: Path, period: str) -> None:
    from sqlalchemy import update

    from .....domain.prorrata_register.register import ProrrataRegister
    from ...storage.secure_object_namespaces import PROFILE_PRORRATA_REGISTER_NAMESPACE
    from ...storage.sql.engine import get_engine
    from ...storage.sql.session import session_scope
    from ...storage.sql.tables import secure_objects_table

    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile,
        bundled_indexed_authority().operation() as operation,
    ):
        prorrata = ProrrataRegisterRepository(bucket_id=_BUCKET, objects=profile.repository)
        prorrata.save(ProrrataRegister(), operation=operation)
        with session_scope(get_engine(profile.settings)) as session:
            tampered = session.execute(
                update(secure_objects_table)
                .where(
                    secure_objects_table.c.namespace == PROFILE_PRORRATA_REGISTER_NAMESPACE.namespace,
                    secure_objects_table.c.object_key
                    == PROFILE_PRORRATA_REGISTER_NAMESPACE.require_default_object_key(),
                )
                .values(payload=b"unreadable-register-ciphertext"),
            )
            assert tampered.rowcount == 1
        diagnostics = collect_prorrata_regularizacion_diagnostics(
            operation.snapshot("303", filing_year=2026, period=period).revision,
            {},
            modelo="303",
            period_token=period,
            filing_year=2026,
            bucket_id=_BUCKET,
            prorrata_register_repository=prorrata,
            transaction_repository=TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository),
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository),
            bienes_inversion_repository=BienesInversionIvaRegisterRepository(
                bucket_id=_BUCKET, objects=profile.repository
            ),
            operation=operation,
        )
        assert [item.reason for item in diagnostics] == ["storage_degraded"]
        assert all(item.reason != "prorrata_volume_divergence" for item in diagnostics)
