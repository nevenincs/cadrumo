"""Corpus-fidelity gate for the ledger operator-testimonial corpus.

Imports the raw bank-export corpus through the real
:class:`~adapters.inbound.financial.providers.CsvProvider`, applies the
ground-truth oracle classification (``ground-truth.manifest.json``), wires a
corpus-local ECB observation set into :class:`~domain.currency.CurrencyNormalizationService`
for the foreign-currency rows, builds strict :class:`~domain.transactions.Transaction`
records, and runs the real aggregation pipelines.

The oracle states each row's expected typed facts and target bucket; the
pipelines independently route and gate from the typed fields. The assertions
verify routing/gating/normalization (the system under test) against the oracle's
independent expectation -- they do NOT re-compute registry tax formulas
(per ``aeat-quality-gates``).

See Also:
    Fixture corpus
        ``tests/fixtures/financial/ledger-corpus`` contains the raw bank-export
        files and ground-truth manifest consumed by this gate.
    :class:`~domain.transactions.TransactionCatalogue`
        Strict transaction collection passed to the aggregation pipelines.
    :func:`~application.aggregation.aggregate_iva_ledger_observations`
        IVA projection path checked for gating and category/flow fidelity.
    :func:`~application.aggregation.aggregate_renta_income_ledger`
        M130 income projection path checked for trabajo/capital exclusions.

The ledger commits to a raw-corpus-plus-typed-oracle contract, and the ECB
conversion seam grounds every foreign-currency row's normalisation.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

from cadrumo.adapters.inbound.financial.providers.csv import CsvProvider
from cadrumo.adapters.outbound.fx.ecb_provider import EcbReferenceRateProvider
from cadrumo.application.aggregation.iva_ledger import (
    IvaLedgerAggregationIssueReason,
    aggregate_iva_ledger_observations,
)
from cadrumo.application.aggregation.renta_income_ledger import (
    aggregate_renta_income_ledger,
)
from cadrumo.application.aggregation.tests.renta_income_aggregation_support import (
    M130_INGRESOS_CASILLA,
    M130_MODELO,
    m130_activity_category_matcher,
    m130_employment_category_matcher,
)
from cadrumo.core.period import Period, PeriodKind
from cadrumo.domain.bienes_inversion.register import BienesInversionIvaRegister
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.ledger_iva_bindings import IvaLedgerObservation
from cadrumo.domain.currency.models import CurrencyNormalizationStatus, MonetaryAmount
from cadrumo.domain.currency.service import CurrencyNormalizationService
from cadrumo.domain.iva.flow import IvaFlowDirection
from cadrumo.domain.iva.schema import IvaCategory
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.tests.ecb_stub import ecb_csv_fetch
from cadrumo.tests.inventory import FIXTURES_DIR

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource, governed_facts_in_scope


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_inbound_adapter,
]

_CORPUS = FIXTURES_DIR / "financial" / "ledger-corpus"
_CENT = Decimal("0.01")


def _corpus_dates() -> tuple[date, ...]:
    """Return every booked and value date the corpus files print, read through the real provider."""
    manifest = json.loads((_CORPUS / "ground-truth.manifest.json").read_text(encoding="utf-8"))
    provider = CsvProvider()
    return tuple(
        day
        for account in manifest["accounts"]
        for parsed in provider.ingest(_CORPUS / account["file"])
        for day in (parsed.raw.booked_date, parsed.raw.value_date or parsed.raw.booked_date)
    )


# The corpus period is whatever its files print; nothing here restates it.
_CORPUS_DATES = _corpus_dates()
_CLASSIFIED_AT = datetime.combine(max(_CORPUS_DATES) + timedelta(days=1), time(12, 0), tzinfo=UTC)

# Corpus FX oracle, in the ECB's own EUR-base direction. The quotes are chosen so
# their inverses -- the CCY->EUR multipliers the provider returns -- are exactly
# 1.18 EUR per GBP and 0.92 EUR per USD, keeping the manifest's expected EUR
# values exact rather than rounding-dependent.
#
# The rate is deliberately held flat across the whole corpus period: this corpus
# pins classification and aggregation fidelity, so a moving rate would couple its
# expected EUR totals to FX movement it is not testing. Real per-date ECB
# resolution is covered by the provider's own suite. The quote is declared on
# every day of the period rather than on one day, because the provider bounds its
# working-day fallback to a short window and must never reach back a year.
_CORPUS_FX_START = min(_CORPUS_DATES) - timedelta(days=31)
_CORPUS_FX_END = max(_CORPUS_DATES) + timedelta(days=31)
_CORPUS_FLAT_QUOTES = {
    "GBP": Decimal("0.8474576271186440677966101695"),
    "USD": Decimal("1.086956521739130434782608696"),
}
_CORPUS_QUOTES = {
    currency: {
        _CORPUS_FX_START + timedelta(days=offset): quote
        for offset in range((_CORPUS_FX_END - _CORPUS_FX_START).days + 1)
    }
    for currency, quote in _CORPUS_FLAT_QUOTES.items()
}


def _load_manifest() -> dict[str, Any]:
    return json.loads((_CORPUS / "ground-truth.manifest.json").read_text(encoding="utf-8"))


def _match_rule(description: str, rules: list[dict[str, Any]]) -> dict[str, Any] | None:
    for rule in rules:
        if rule["match"] in description:
            return rule
    return None


def _q(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _derive_base_iva(
    rule: dict[str, Any],
    native_amount_abs: Decimal,
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Return (taxable_base, iva_rate, iva_amount) per the oracle base_mode."""
    mode = rule["base_mode"]
    rate = Decimal(rule["iva_rate"]) if rule.get("iva_rate") else None
    if mode == "gated":
        return (None, None, None)
    if mode == "no_iva":
        return (native_amount_abs, None, None)
    if mode == "gross_includes_iva":
        r = rate or Decimal("0")
        base = _q(native_amount_abs / (Decimal("1") + r))
        return (base, rate, _q(native_amount_abs - base))
    if mode == "net_is_cash":
        base = native_amount_abs
        iva = _q(base * rate) if (rate is not None and rate) and rate > 0 else Decimal("0.00")
        return (base, rate, iva)
    raise AssertionError(f"unknown base_mode {mode!r}")


def _build_transactions() -> list[tuple[Transaction, dict[str, Any], str]]:
    """Import every corpus row and classify it per the oracle.

    Returns a list of (transaction, rule, currency) triples.
    """
    manifest = _load_manifest()
    rules = manifest["rules"]
    fx = CurrencyNormalizationService(rate_provider=EcbReferenceRateProvider(fetch=ecb_csv_fetch(_CORPUS_QUOTES)))
    provider = CsvProvider()

    built: list[tuple[Transaction, dict[str, Any], str]] = []
    for account in manifest["accounts"]:
        for parsed in provider.ingest(_CORPUS / account["file"]):
            raw = parsed.raw
            rule = _match_rule(raw.description, rules)
            assert rule is not None, f"no oracle rule for {raw.description!r}"

            fx_rate: Decimal | None = None
            value_in_eur: Decimal | None = None
            if raw.currency != "EUR":
                normalized = fx.normalize(
                    MonetaryAmount(amount=raw.amount, currency=raw.currency),
                    raw.value_date or raw.booked_date,
                )
                assert normalized.status is CurrencyNormalizationStatus.NORMALIZED, (
                    f"foreign row failed to normalize: {raw.description!r} -> {normalized.status}"
                )
                assert normalized.eur_amount is not None
                fx_rate = normalized.rate
                value_in_eur = abs(normalized.eur_amount)

            taxable_base, iva_rate, iva_amount = _derive_base_iva(rule, abs(raw.amount))

            iva_category = rule.get("iva_category")
            eu_member_state = rule.get("eu_member_state")
            # A non-EU counterparty (export) has no eu_member_state at all, but the
            # export exemption still turns on where the counterparty is ESTABLISHED,
            # so those rules state their own counterparty_country explicitly rather
            # than leaving establishment unset.
            counterparty_country = rule.get("counterparty_country") or (
                eu_member_state.upper() if eu_member_state else None
            )
            payload: dict[str, Any] = {
                "raw": raw,
                "direction": TransactionDirection(rule["direction"]),
                "business_classification": BusinessClassification(rule["classification"]),
                "taxable_base": taxable_base,
                "iva_rate": iva_rate,
                "iva_amount": iva_amount,
                "category_id": rule.get("category_id"),
                "iva_category": IvaCategory(iva_category) if iva_category else None,
                "counterparty_country": counterparty_country,
                "counterparty_identification_state": eu_member_state.lower() if eu_member_state else None,
                "irpf_category": rule.get("irpf_category"),
                "source_jurisdiction": "ES",
                "group_label": None,
                "fx_rate": fx_rate,
                "value_in_eur": value_in_eur,
                "lifecycle_state": TransactionLifecycleState.ACTIVE,
                "classified_at": _CLASSIFIED_AT,
                "classified_by": "manual",
            }
            if rule["classification"] == "MIXED":
                payload["business_pct"] = Decimal(rule["business_pct"])
            built.append((Transaction.model_validate(payload), rule, raw.currency))
    return built


type _CorpusRows = list[tuple[Transaction, dict[str, Any], str]]


@pytest.fixture(scope="module")
def built() -> _CorpusRows:
    """Build the corpus once per module inside one generation-pinned operation.

    Each row building through the strict pydantic model is itself a fidelity
    assertion (invalid field combinations would raise here).
    """
    with bundled_indexed_authority().operation():
        return _build_transactions()


_QUARTERLY_TEST_PERIODS = tuple(
    sorted(
        {Period.containing(day, PeriodKind.QUARTERLY) for day in _CORPUS_DATES},
        key=lambda period: period.start_date,
    )
)


def test_corpus_is_operating_scale(built: _CorpusRows) -> None:
    assert len(built) >= 500
    assert all(isinstance(tx, Transaction) for tx, _, _ in built)


def test_foreign_currency_rows_carry_eur_conversion(built: _CorpusRows) -> None:
    foreign = [(tx, ccy) for tx, _, ccy in built if ccy != "EUR"]
    assert foreign, "corpus must contain foreign-currency rows"
    for tx, _ccy in foreign:
        assert tx.fx_rate is not None
        assert tx.value_in_eur is not None


def _catalogue(built: _CorpusRows, *, authority: GovernedFactSource) -> TransactionCatalogue:
    return TransactionCatalogue.from_transactions(tuple(tx for tx, _, _ in built), authority=authority)


def test_iva_pipeline_gates_transfers_personal_and_nondeclarable(built: _CorpusRows) -> None:
    """No gated row may ever surface as an IVA observation, any period."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        gated_ids = {tx.transaction_id for tx, rule, _ in built if not rule.get("iva_declarable", False)}
        catalogue = _catalogue(built, authority=_authority_operation_for_test)
        emitted: set[str] = set()
        for period in _QUARTERLY_TEST_PERIODS:
            result = aggregate_iva_ledger_observations(
                catalogue,
                period=period,
                ledger_profile_id="corpus-test",
                investment_asset_register=BienesInversionIvaRegister(),
                investment_asset_profile_id="corpus-test",
                operation=_authority_operation_for_test,
            )
            emitted.update(o.ledger_id for o in result.observations)
        leaked = emitted & gated_ids
        assert not leaked, f"{len(leaked)} non-declarable rows leaked into IVA observations"


def test_iva_observations_match_oracle_category_and_flow(built: _CorpusRows) -> None:
    """Every emitted observation matches the oracle's category and flow."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        by_id = {tx.transaction_id: rule for tx, rule, _ in built}
        catalogue = _catalogue(built, authority=_authority_operation_for_test)
        seen = 0
        for period in _QUARTERLY_TEST_PERIODS:
            result = aggregate_iva_ledger_observations(
                catalogue,
                period=period,
                ledger_profile_id="corpus-test",
                investment_asset_register=BienesInversionIvaRegister(),
                investment_asset_profile_id="corpus-test",
                operation=_authority_operation_for_test,
            )
            # Issues are the pipeline's gating signal for transfers / personal /
            # no-IVA rows; they are expected for a mixed corpus, not an error.
            for obs in result.observations:
                rule = by_id[obs.ledger_id]
                assert obs.category == IvaCategory(rule["iva_category"]), (
                    f"{rule['match']}: {obs.category} != {rule['iva_category']}"
                )
                expected_flow = (
                    IvaFlowDirection.from_registry("repercutido")
                    if rule["direction"] == "INCOMING"
                    else IvaFlowDirection.from_registry("soportado")
                )
                # Reverse-charge / intra-community acquisition / import self-assess
                # as inversion sujeto pasivo; allow either the directional flow or ISP.
                assert obs.flow_direction in {expected_flow, IvaFlowDirection.from_registry("inversion_sujeto_pasivo")}
                seen += 1
        assert seen > 0


#: The reasons a received row's deduction is withheld for: the missing kind, or
#: the document LIVA art. 97 requires of it when nothing on the row justifies it.
_WITHHELD_DEDUCTION_REASONS = frozenset(
    {
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_CLASSIFICATION,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_INVOICE,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_IMPORT_DOCUMENT,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_REAGP_RECEIPT,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_RECTIFICATION_DOCUMENT,
    }
)


def test_iva_pipeline_refuses_input_categories_without_authoritative_deduction_evidence(built: _CorpusRows) -> None:
    """Corpus input rows hold no deduction evidence, so every deduction they would claim is withheld and named."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        catalogue = _catalogue(built, authority=_authority_operation_for_test)
        categories: set[IvaCategory] = set()
        reverse_charge_acquisitions: list[IvaLedgerObservation] = []
        withheld_ids: set[str] = set()
        for period in _QUARTERLY_TEST_PERIODS:
            result = aggregate_iva_ledger_observations(
                catalogue,
                period=period,
                ledger_profile_id="corpus-test",
                investment_asset_register=BienesInversionIvaRegister(),
                investment_asset_profile_id="corpus-test",
                operation=_authority_operation_for_test,
            )
            categories.update(o.category for o in result.observations)
            reverse_charge_acquisitions.extend(
                o
                for o in result.observations
                if o.category == IvaCategory("intra_community_acquisition_reverse_charge")
            )
            withheld_ids.update(
                issue.transaction_id for issue in result.issues if issue.reason in _WITHHELD_DEDUCTION_REASONS
            )
        for required in (
            IvaCategory("domestic_general"),
            IvaCategory("intra_community_supply"),
            IvaCategory("export_third_country_zero_rated"),
        ):
            assert required in categories, f"{required} never reached M303"
        # A self-assessed acquisition declares its devengo with the operation
        # (LIVA arts. 75 and 84.Uno.2), while its deduction waits for the evidence
        # (art. 97.Uno): it reaches M303 carrying no deduction authority, and the
        # withheld deduction is named on the row.
        assert reverse_charge_acquisitions, "the corpus acquisitions never reached M303 for their devengo"
        assert all(
            o.deduction_fact_kind is None and o.deduction_provenance is None for o in reverse_charge_acquisitions
        )
        assert {o.ledger_id for o in reverse_charge_acquisitions} <= withheld_ids
        assert IvaCategory("import_third_country") not in categories


def test_renta_income_excludes_salary_rent_and_interest_from_m130(built: _CorpusRows) -> None:
    """Trabajo / capital income must not feed M130 actividad income."""
    excluded_ids = {tx.transaction_id for tx, rule, _ in built if "excluded_m130" in rule.get("feeds", [])}
    assert excluded_ids, "corpus must contain salary/rent/interest income"
    emitted: set[str] = set()
    with bundled_indexed_authority().operation() as operation:
        catalogue = _catalogue(built, authority=operation)
        for period in _QUARTERLY_TEST_PERIODS:
            result = aggregate_renta_income_ledger(
                catalogue,
                bucket_id="corpus",
                period=period,
                modelo=M130_MODELO,
                target_casilla_id=M130_INGRESOS_CASILLA,
                activity_category_matcher=m130_activity_category_matcher,
                employment_category_matcher=m130_employment_category_matcher,
                authority=_pinned_operation(),
            )
            emitted.update(o.transaction_id for o in result.observations)
    leaked = emitted & excluded_ids
    assert not leaked, f"{len(leaked)} trabajo/capital rows leaked into M130 income"


def test_recargo_equivalencia_is_not_deductible_input_iva(built: _CorpusRows) -> None:
    """The RE anomaly row must never surface as deductible soportado IVA."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        re_ids = {
            tx.transaction_id
            for tx, rule, _ in built
            if rule.get("iva_category") == IvaCategory("recargo_equivalencia").value
        }
        assert re_ids, "corpus must contain the recargo-equivalencia anomaly row"
        catalogue = _catalogue(built, authority=_authority_operation_for_test)
        for period in _QUARTERLY_TEST_PERIODS:
            result = aggregate_iva_ledger_observations(
                catalogue,
                period=period,
                ledger_profile_id="corpus-test",
                investment_asset_register=BienesInversionIvaRegister(),
                investment_asset_profile_id="corpus-test",
                operation=_authority_operation_for_test,
            )
            soportado = {
                o.ledger_id
                for o in result.observations
                if o.flow_direction == IvaFlowDirection.from_registry("soportado")
            }
            assert not (soportado & re_ids), "RE row leaked into deductible soportado IVA"
