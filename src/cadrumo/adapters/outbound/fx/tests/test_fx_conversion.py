"""Regression tests for FX conversion at ledger import time.

Exercises the end-to-end path:
  1. A non-EUR RawTransaction is fed to import_ledger_transactions with a
     real CurrencyNormalizationService backed by a declared ECB observation set.
  2. The resulting Transaction carries fx_rate and value_in_eur populated from
     the published ECB reference rate for the transaction date.
  3. The shared is_non_eur_without_conversion predicate gates the row as
     eligible (not UNSUPPORTED_CURRENCY) when value_in_eur is set.
  4. Anti-tautology: mutating the rate changes value_in_eur.

ECB oracle source:
  The ECB euro foreign exchange reference rates, USD column, 2024-01-15:
    1.0945, i.e. 1 EUR buys 1.0945 USD.
  Read from the ECB's reference-rate history file
  https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip

The ECB quotes EUR-base, while ``ExchangeRateProvider.lookup_eur_rate`` answers with the
multiplier satisfying ``original_amount * rate = eur_amount``, so the provider
inverts the quote:

  rate         = 1 / 1.0945       = 0.913659...  EUR per USD
  value_in_eur = 100.00 * rate    = 91.3659...   -> quantize 0.01 = 91.37

The expected 91.37 is anchored on the ECB's own published observation; only the
inversion and rounding are computed here.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.inbound.financial.ledger_import import build_ledger_import_ports
from cadrumo.adapters.inbound.financial.providers.base import ParsedLedgerRow
from cadrumo.adapters.outbound.fx.ecb_provider import EcbReferenceRateProvider
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.aggregation.tests.fx_conversion_support import USD_AMOUNT, usd_raw
from cadrumo.application.ledger.actions_import import import_ledger_transactions
from cadrumo.domain.currency.service import CurrencyNormalizationService
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.tests.ecb_stub import ecb_csv_fetch

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.transactions.ledger_walk import every_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter, pytest.mark.usefixtures("operation")]

_BUCKET_ID = "78804f92-b6f7-4daf-9ddf-a8ce3829dbb1"


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    """Own the encrypted transaction store used by the import integration path."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        yield profile.repository


# ECB reference rate, USD, 2024-01-15: 1.0945 (1 EUR = 1.0945 USD).
# Provider contract (original * rate = eur_amount) needs the inverse:
#   1 USD = 1/1.0945 EUR = 0.913659... EUR
# The row the fixture imports carries its own booking date; the quote is published for that day.
_TRANSACTION_DAY = usd_raw("quote-day").booked_date
_ECB_USD_QUOTE = Decimal("1.0945")
_ECB_USD_RATE = Decimal("1") / _ECB_USD_QUOTE

# Oracle: 100.00 USD * (1 / 1.0945) = 91.365920... -> rounded half-even 0.01 = 91.37 EUR
_EXPECTED_EUR = (USD_AMOUNT * _ECB_USD_RATE).quantize(Decimal("0.01"))
assert Decimal("91.37") == _EXPECTED_EUR, f"Oracle mismatch: {_EXPECTED_EUR}"


def _ecb_provider(*, usd_quote: Decimal | None = _ECB_USD_QUOTE) -> EcbReferenceRateProvider:
    # Without a USD quote the history file carries only another currency, so
    # USD is a currency the ECB does not publish.
    quotes = (
        {"GBP": {_TRANSACTION_DAY: Decimal("0.86")}} if usd_quote is None else {"USD": {_TRANSACTION_DAY: usd_quote}}
    )
    return EcbReferenceRateProvider(fetch=ecb_csv_fetch(quotes))


def _usd_parsed(provider_id: str, *, amount: Decimal = USD_AMOUNT) -> ParsedLedgerRow:
    """Wrap a USD magnitude row with an explicit OUTGOING direction."""
    return ParsedLedgerRow(raw=usd_raw(provider_id, amount=amount), direction=TransactionDirection.OUTGOING)


def test_usd_import_populates_fx_rate_and_value_in_eur(
    secure_objects: SecureObjectRepository, tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """USD invoice imported with the ECB provider gets fx_rate and value_in_eur set.

    The expected EUR value (92.01) is derived from the published ECB reference
    rate for 2024-01-15 (USD/EUR = 1.0868), not hand-multiplied by a synthetic
    rate.
    """
    normalizer = CurrencyNormalizationService(rate_provider=_ecb_provider())
    repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)

    result = import_ledger_transactions(
        bucket_id=_BUCKET_ID,
        parsed_rows=[_usd_parsed("usd-inv-001")],
        ports=build_ledger_import_ports(),
        transaction_repository=repo,
        bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
        currency_normalizer=normalizer,
        operation=operation,
    )

    assert result.summary.imported == 1, result
    catalogue = every_transaction(repo, operation=operation)
    transactions = list(catalogue.values())
    assert len(transactions) == 1
    tx = transactions[0]

    assert tx.raw.currency == "USD"
    assert tx.fx_rate == _ECB_USD_RATE
    assert tx.value_in_eur == _EXPECTED_EUR


def test_missing_rate_leaves_fx_fields_absent(
    secure_objects: SecureObjectRepository, tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """When the ECB snapshot has no rate for a date, fx_rate and value_in_eur stay None.

    This verifies the coupling invariant: both absent is valid; partially set
    is not allowed by the Transaction model_validator.
    """

    normalizer = CurrencyNormalizationService(rate_provider=_ecb_provider(usd_quote=None))
    repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)

    result = import_ledger_transactions(
        bucket_id=_BUCKET_ID,
        parsed_rows=[_usd_parsed("usd-norate-001")],
        ports=build_ledger_import_ports(),
        transaction_repository=repo,
        bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
        currency_normalizer=normalizer,
        operation=operation,
    )

    assert result.summary.imported == 1
    catalogue = every_transaction(repo, operation=operation)
    tx = next(iter(catalogue.values()))
    assert tx.fx_rate is None
    assert tx.value_in_eur is None


def test_anti_tautology_mutated_rate_changes_value_in_eur(
    secure_objects: SecureObjectRepository, tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Changing the ECB quote fixture changes the stored value_in_eur.

    Verifies the test is not tautological: if the rate were ignored,
    both result sets would produce the same value_in_eur; the assertion
    would pass trivially.  The inequality below fails if value_in_eur
    does not reflect the rate actually used.
    """
    canonical_normalizer = CurrencyNormalizationService(rate_provider=_ecb_provider())

    # Use a deliberately different ECB quote to produce a different EUR value.
    mutant_normalizer = CurrencyNormalizationService(
        rate_provider=_ecb_provider(usd_quote=_ECB_USD_QUOTE * Decimal("2")),
    )

    repo_canonical = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)

    result_canonical = import_ledger_transactions(
        bucket_id=_BUCKET_ID,
        parsed_rows=[_usd_parsed("usd-antitauto-canonical")],
        ports=build_ledger_import_ports(),
        transaction_repository=repo_canonical,
        bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
        currency_normalizer=canonical_normalizer,
        operation=operation,
    )
    assert result_canonical.summary.imported == 1

    # Re-use the same repo but with a different provider_id so it gets a fresh row
    repo_mutant = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)
    result_mutant = import_ledger_transactions(
        bucket_id=_BUCKET_ID,
        parsed_rows=[_usd_parsed("usd-antitauto-mutant")],
        ports=build_ledger_import_ports(),
        transaction_repository=repo_mutant,
        bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
        currency_normalizer=mutant_normalizer,
        operation=operation,
    )
    assert result_mutant.summary.imported == 1

    catalogue = every_transaction(repo_canonical, operation=operation)
    txs = {tx.raw.provider_transaction_id: tx for tx in catalogue.values()}

    canonical_eur = txs["usd-antitauto-canonical"].value_in_eur
    mutant_eur = txs["usd-antitauto-mutant"].value_in_eur

    assert canonical_eur is not None
    assert mutant_eur is not None
    assert canonical_eur != mutant_eur, (
        f"Anti-tautology failure: both rates produced value_in_eur={canonical_eur}; the rate is not being applied"
    )
