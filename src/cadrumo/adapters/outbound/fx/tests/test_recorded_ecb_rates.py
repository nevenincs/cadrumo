"""The recorded ECB rates convert what they hold and refuse what they do not."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from itertools import pairwise

import pytest

from .....domain.currency.errors import ExchangeRateProviderError
from .....domain.currency.models import EurRateLookupStatus
from ..ecb_provider import LOOKBACK_DAYS, EcbReferenceRateProvider, observation_url
from .recorded_ecb_rates import recorded_ecb_fetch, recorded_ecb_rate_provider, recorded_ecb_rates

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]


def test_every_recorded_cell_converts_through_the_real_provider() -> None:
    provider = recorded_ecb_rate_provider()
    first, last = provider.span
    cells = {key: quote for key, quote in recorded_ecb_rates().items() if first <= key[1] <= last}
    assert cells, "the recording holds no cell inside the span it answers"

    for (currency, day), quote in cells.items():
        lookup = provider.lookup_eur_rate(currency, day)
        assert (lookup.observation_date, lookup.rate) == (day, Decimal("1") / Decimal(quote))


def test_a_date_outside_the_recorded_span_refuses_instead_of_reporting_no_publication() -> None:
    provider = recorded_ecb_rate_provider()
    first, last = provider.span
    currency = next(iter(recorded_ecb_rates()))[0]

    for unrecorded in (first - timedelta(days=1), last + timedelta(days=1)):
        with pytest.raises(ExchangeRateProviderError, match="no recorded ECB answer"):
            provider.lookup_eur_rate(currency, unrecorded)


def test_the_span_starts_a_full_look_back_after_the_first_recorded_row() -> None:
    first, _ = recorded_ecb_rate_provider().span

    assert min(day for _, day in recorded_ecb_rates()) <= first - timedelta(days=LOOKBACK_DAYS)


def test_an_unrecorded_currency_refuses_at_the_data_portal() -> None:
    _, last = recorded_ecb_rate_provider().span

    with pytest.raises(ExchangeRateProviderError, match="no recorded ECB answer"):
        recorded_ecb_rate_provider().lookup_eur_rate("ZAR", last)
    with pytest.raises(ExchangeRateProviderError, match="no recorded ECB answer"):
        recorded_ecb_fetch(observation_url("USD", last - timedelta(days=LOOKBACK_DAYS), last))


def test_a_recorded_currency_on_a_day_without_publication_falls_back() -> None:
    provider = recorded_ecb_rate_provider()
    first, last = provider.span
    published = sorted(day for currency, day in recorded_ecb_rates() if currency == "USD" and first <= day <= last)
    gap = next(day + timedelta(days=1) for day, after in pairwise(published) if after - day > timedelta(days=1))

    lookup = provider.lookup_eur_rate("USD", gap)

    assert lookup.status is EurRateLookupStatus.FOUND
    assert lookup.observation_date == gap - timedelta(days=1)


def test_the_host_provider_is_the_recorded_one() -> None:
    provider = recorded_ecb_rate_provider()

    assert provider is recorded_ecb_rate_provider()
    assert provider.rate_source_id == EcbReferenceRateProvider().rate_source_id
