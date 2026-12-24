"""Tests for the ECB euro reference-rate provider."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest

from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.currency.errors import ExchangeRateProviderError
from .....domain.currency.models import CurrencyNormalizationStatus, EurRateLookupStatus, MonetaryAmount
from .....domain.currency.service import CurrencyNormalizationService
from .....tests.ecb_stub import (
    Quotes,
    ecb_csv_fetch,
    is_history_request,
    reference_rate_history_archive,
    reference_rate_history_csv,
)
from .. import ecb_provider
from ..ecb_provider import (
    ECB_HISTORY_URL,
    EcbReferenceRateProvider,
    default_ecb_rate_provider,
    observation_url,
    parse_reference_rate_history,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

# Euro reference rates in the shape the ECB publishes them (EUR-base: 1 EUR = quote CCY).
# The ECB publishes on working days only. The Friday below is followed by a weekend with no
# publication, so the fallback dates rely on that calendar gap; the Friday is found from the
# calendar rather than assumed to keep its weekday from year to year.
_YEAR = filing_year_envelope().horizon


def _friday_on_or_after(day: date) -> date:
    return day + timedelta(days=(4 - day.weekday()) % 7)


_FRIDAY = _friday_on_or_after(date(_YEAR, 3, 14))
_THURSDAY = _FRIDAY - timedelta(days=1)
_SUNDAY = _FRIDAY + timedelta(days=2)
_MONTH_START = _FRIDAY.replace(day=1)
_ECB_QUOTES = {
    "USD": {
        _THURSDAY: Decimal("1.0830"),
        _FRIDAY: Decimal("1.0889"),
    },
    "GBP": {
        _THURSDAY: Decimal("0.83778"),
        _FRIDAY: Decimal("0.84183"),
    },
}
#: A currency the history file has no column for but the Data Portal publishes.
_SERIES = {"ARS": {_THURSDAY: Decimal("1000.5"), _FRIDAY: Decimal("1001.25")}}


@pytest.fixture
def provider() -> EcbReferenceRateProvider:
    return EcbReferenceRateProvider(fetch=ecb_csv_fetch(_ECB_QUOTES, series=_SERIES))


def _counting(quotes: Quotes, calls: list[str], *, series: Quotes | None = None) -> ecb_provider.RateFetch:
    inner = ecb_csv_fetch(quotes, series=series)

    def counting_fetch(url: str) -> bytes | None:
        calls.append(url)
        return inner(url)

    return counting_fetch


def _portal(calls: list[str]) -> list[str]:
    return [url for url in calls if not is_history_request(url)]


def test_eur_is_identity(provider: EcbReferenceRateProvider) -> None:
    lookup = provider.lookup_eur_rate("EUR", _FRIDAY)

    assert lookup.status is EurRateLookupStatus.FOUND
    assert lookup.rate == Decimal("1")
    assert lookup.observation_date == _FRIDAY


def test_lookup_inverts_ecb_eur_base_quote(provider: EcbReferenceRateProvider) -> None:
    # 1 EUR = 1.0889 USD -> USD->EUR = 1/1.0889.
    assert provider.lookup_eur_rate("USD", _FRIDAY).rate == Decimal("1") / Decimal("1.0889")
    # 1 EUR = 0.84183 GBP -> GBP->EUR = 1/0.84183 (>1, since GBP is stronger).
    rate = provider.lookup_eur_rate("GBP", _FRIDAY).rate
    assert rate is not None
    assert rate == Decimal("1") / Decimal("0.84183")
    assert rate > Decimal("1")


@pytest.mark.parametrize(("currency", "quote"), (("USD", "1.0889"), ("ARS", "1001.25")))
def test_non_publication_date_falls_back_to_prior_working_day_and_names_it(
    provider: EcbReferenceRateProvider, currency: str, quote: str
) -> None:
    # The Sunday after the Friday; the ECB published no rate, so the most recent
    # prior publication (the Friday) applies -- not the Thursday before it --
    # and the lookup records Friday as the observation it used. Both sources agree.
    on_sunday = provider.lookup_eur_rate(currency, _SUNDAY)

    assert on_sunday.rate == Decimal("1") / Decimal(quote)
    assert on_sunday.rate_date == _SUNDAY
    assert on_sunday.observation_date == _FRIDAY


def test_currency_the_ecb_does_not_publish_is_unsupported_not_missing(
    provider: EcbReferenceRateProvider,
) -> None:
    lookup = provider.lookup_eur_rate("XYZ", _FRIDAY)

    assert lookup.status is EurRateLookupStatus.UNSUPPORTED_CURRENCY
    assert lookup.rate is None
    assert lookup.observation_date is None


@pytest.mark.parametrize("currency", ("USD", "ARS"))
def test_date_outside_the_lookback_window_is_a_missing_rate(provider: EcbReferenceRateProvider, currency: str) -> None:
    # Far earlier than any published observation: the widened window is empty.
    lookup = provider.lookup_eur_rate(currency, date(_YEAR - 1, 12, 1))

    assert lookup.status is EurRateLookupStatus.MISSING_RATE
    assert lookup.rate is None


def test_a_currency_after_its_last_publication_has_no_published_rate() -> None:
    # A currency the ECB stopped publishing keeps its column, blank from then on.
    stopped = _FRIDAY - timedelta(days=21)
    quotes = {"USD": {stopped: Decimal("1.08"), _FRIDAY: Decimal("1.0889")}, "BGN": {stopped: Decimal("1.95583")}}
    provider = EcbReferenceRateProvider(fetch=ecb_csv_fetch(quotes))

    assert provider.lookup_eur_rate("BGN", stopped + timedelta(days=3)).observation_date == stopped
    assert provider.lookup_eur_rate("BGN", _FRIDAY).status is EurRateLookupStatus.MISSING_RATE


def test_a_currency_the_data_portal_does_not_publish_answers_from_the_history_file() -> None:
    # The Data Portal has no series for ROL or TRL, but the ECB published both
    # until their redenominations, and the history file carries those rates.
    quotes = {"ROL": {_FRIDAY: Decimal("36345")}, "TRL": {_FRIDAY: Decimal("1678000")}}
    calls: list[str] = []
    provider = EcbReferenceRateProvider(fetch=_counting(quotes, calls))

    assert provider.lookup_eur_rate("ROL", _FRIDAY).rate == Decimal("1") / Decimal("36345")
    assert provider.lookup_eur_rate("TRL", _FRIDAY).rate == Decimal("1") / Decimal("1678000")
    assert calls == [ECB_HISTORY_URL]


@pytest.mark.parametrize("currency", ("usd", " usd "))
def test_observation_url_normalises_currency_before_constructing_the_ecb_path(currency: str) -> None:
    assert observation_url(currency, _MONTH_START, _FRIDAY) == (
        "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A"
        f"?startPeriod={_MONTH_START.isoformat()}&endPeriod={_FRIDAY.isoformat()}&format=csvdata"
    )


@pytest.mark.parametrize("currency", ("USD/../../EVIL", "USD?evil=1", "US D", "US", "USDD"))
def test_observation_url_refuses_malformed_currency_before_constructing_the_ecb_path(currency: str) -> None:
    with pytest.raises(ExchangeRateProviderError, match="three-letter ISO 4217 code"):
        observation_url(currency, _MONTH_START, _FRIDAY)


def _transport_that_must_not_be_reached(url: str) -> bytes:
    """A :data:`RateFetch` proving the currency refusal precedes any transport call."""
    raise AssertionError(f"provider issued a request for a refused currency: {url!r}")


@pytest.mark.parametrize("currency", ("USD/../../EVIL", "USD?evil=1"))
def test_provider_refuses_path_containing_currency_before_lookup(currency: str) -> None:
    provider = EcbReferenceRateProvider(fetch=_transport_that_must_not_be_reached)

    with pytest.raises(ExchangeRateProviderError, match="three-letter ISO 4217 code"):
        provider.lookup_eur_rate(currency, _FRIDAY)


def test_the_history_file_answers_every_currency_and_year_in_one_request() -> None:
    # A statement's foreign rows fall on many dates over many years and
    # currencies; the history file is read once for all of them.
    days = [date(_YEAR - 3, 1, 5) + timedelta(days=offset) for offset in range(0, 3 * 365, 9)]
    quotes = {
        code: {day: Decimal("1.08") + Decimal(index) / 1000 + Decimal(shift) for index, day in enumerate(days)}
        for shift, code in enumerate(("USD", "GBP", "CHF"))
    }
    calls: list[str] = []
    provider = EcbReferenceRateProvider(fetch=_counting(quotes, calls))
    needed = [(code, day + timedelta(days=2)) for code in quotes for day in days[:-1]]

    provider.read_ahead(needed)
    lookups = [provider.lookup_eur_rate(code, day) for code, day in needed]

    assert calls == [ECB_HISTORY_URL]
    assert [lookup.observation_date for lookup in lookups] == [day - timedelta(days=2) for _, day in needed]
    assert [lookup.rate for lookup in lookups] == [
        Decimal("1") / quotes[code][day - timedelta(days=2)] for code, day in needed
    ]


def test_resolved_rates_are_memoized_per_currency_and_date() -> None:
    calls: list[str] = []
    provider = EcbReferenceRateProvider(fetch=_counting(_ECB_QUOTES, calls, series=_SERIES))

    assert provider.lookup_eur_rate("USD", _FRIDAY) == provider.lookup_eur_rate("USD", _FRIDAY)
    assert provider.lookup_eur_rate("ARS", _FRIDAY) == provider.lookup_eur_rate("ARS", _FRIDAY)
    assert len(calls) == 2, "a repeated (currency, date) lookup must not ask the ECB again"


def test_an_early_january_date_reaches_the_last_december_publication() -> None:
    december = date(_YEAR - 1, 12, 30)
    january = date(_YEAR, 1, 2)
    provider = EcbReferenceRateProvider(
        fetch=ecb_csv_fetch(
            {"USD": {december: Decimal("1.0400"), january: Decimal("1.0500")}},
            series={"ARS": {december: Decimal("1100"), january: Decimal("1110")}},
        )
    )

    for currency, quote in (("USD", "1.0400"), ("ARS", "1100")):
        new_year = provider.lookup_eur_rate(currency, date(_YEAR, 1, 1))
        assert new_year.observation_date == december
        assert new_year.rate == Decimal("1") / Decimal(quote)


def test_a_date_after_the_newest_row_reads_the_file_again_once() -> None:
    # The file was read before Friday's publication existed; Friday must get
    # its own rate, never Thursday's carried forward from the earlier read.
    quotes = {"USD": {_THURSDAY: Decimal("1.0830")}, "GBP": {_THURSDAY: Decimal("0.83778")}}
    calls: list[str] = []
    provider = EcbReferenceRateProvider(fetch=_counting(quotes, calls))
    assert provider.lookup_eur_rate("USD", _THURSDAY).observation_date == _THURSDAY

    quotes["USD"][_FRIDAY] = Decimal("1.0889")
    on_friday = provider.lookup_eur_rate("USD", _FRIDAY)

    assert (on_friday.observation_date, on_friday.rate) == (_FRIDAY, Decimal("1") / Decimal("1.0889"))
    assert calls == [ECB_HISTORY_URL, ECB_HISTORY_URL]


def test_a_date_after_the_newest_row_already_asked_for_is_not_read_again() -> None:
    quotes = {"USD": {_THURSDAY: Decimal("1.0830")}, "GBP": {_THURSDAY: Decimal("0.83778")}}
    calls: list[str] = []
    provider = EcbReferenceRateProvider(fetch=_counting(quotes, calls))

    provider.read_ahead([("USD", _SUNDAY), ("GBP", _FRIDAY)])
    friday = [provider.lookup_eur_rate(code, _FRIDAY) for code in ("USD", "GBP")]
    sunday = [provider.lookup_eur_rate(code, _SUNDAY) for code in ("USD", "GBP")]
    provider.lookup_eur_rate("USD", _SUNDAY + timedelta(days=1))

    assert {lookup.observation_date for lookup in (*friday, *sunday)} == {_THURSDAY}
    assert calls == [ECB_HISTORY_URL, ECB_HISTORY_URL]


def test_reading_ahead_asks_the_data_portal_only_for_currencies_without_a_column() -> None:
    """Dates over three years cost one Data Portal request each year, a year-end closure day included."""
    calls: list[str] = []
    year_end = {date(year, 12, 30): Decimal("1100") + Decimal(year % 10) for year in range(_YEAR - 2, _YEAR)}
    series = {"ARS": {**year_end, _FRIDAY: Decimal("1001.25")}}
    provider = EcbReferenceRateProvider(fetch=_counting(_ECB_QUOTES, calls, series=series))
    needed = [("ARS", day) for day in (*year_end, _FRIDAY)] + [("USD", _FRIDAY), ("GBP", _FRIDAY), ("EUR", _FRIDAY)]

    provider.read_ahead(needed)
    provider.read_ahead(needed)

    assert calls.count(ECB_HISTORY_URL) == 1
    assert len(_portal(calls)) == len(set(_portal(calls))) == 3
    for published_on, quote in year_end.items():
        for asked in (published_on, date(published_on.year, 12, 31), date(published_on.year + 1, 1, 1)):
            lookup = provider.lookup_eur_rate("ARS", asked)
            assert (lookup.rate, lookup.observation_date) == (Decimal("1") / quote, published_on)
    assert provider.lookup_eur_rate("ARS", _FRIDAY).rate == Decimal("1") / Decimal("1001.25")
    assert provider.lookup_eur_rate("USD", _FRIDAY).rate == Decimal("1") / Decimal("1.0889")
    assert len(calls) == 4


def test_a_year_that_could_not_be_read_ahead_is_asked_again_by_its_lookup() -> None:
    """One Data Portal request the ECB does not answer costs a second one, not the whole batch."""
    answer = ecb_csv_fetch(_ECB_QUOTES, series={**_SERIES, "MAD": {_FRIDAY: Decimal("10.9")}})
    failed: list[str] = []

    def fetch(url: str) -> bytes | None:
        if ".MAD." in url and not failed:
            failed.append(url)
            raise ExchangeRateProviderError("timed out")
        return answer(url)

    provider = EcbReferenceRateProvider(fetch=fetch)
    provider.read_ahead([("ARS", _FRIDAY), ("MAD", _FRIDAY)])

    assert len(failed) == 1
    assert provider.lookup_eur_rate("MAD", _FRIDAY).rate == Decimal("1") / Decimal("10.9")


def test_a_date_after_the_series_years_latest_publication_asks_for_its_own_window() -> None:
    series = {"ARS": {_THURSDAY: Decimal("1000.5")}}
    calls: list[str] = []
    provider = EcbReferenceRateProvider(fetch=_counting(_ECB_QUOTES, calls, series=series))
    assert provider.lookup_eur_rate("ARS", _THURSDAY).observation_date == _THURSDAY

    series["ARS"][_FRIDAY] = Decimal("1001.25")
    on_friday = provider.lookup_eur_rate("ARS", _FRIDAY)

    assert (on_friday.observation_date, on_friday.rate) == (_FRIDAY, Decimal("1") / Decimal("1001.25"))
    assert _portal(calls)[-1] == observation_url("ARS", _FRIDAY - timedelta(days=ecb_provider.LOOKBACK_DAYS), _FRIDAY)
    assert len(_portal(calls)) == 2


def test_an_unpublished_series_is_asked_once_per_year() -> None:
    calls: list[str] = []
    provider = EcbReferenceRateProvider(fetch=_counting(_ECB_QUOTES, calls))

    lookups = [provider.lookup_eur_rate("XYZ", _FRIDAY - timedelta(days=offset)) for offset in range(3)]

    assert {lookup.status for lookup in lookups} == {EurRateLookupStatus.UNSUPPORTED_CURRENCY}
    assert len(_portal(calls)) == 1


def test_transport_failure_raises_rather_than_reporting_a_missing_rate() -> None:
    # A network fault must be distinguishable from "the ECB publishes no such
    # rate": collapsing the two would silently book the row at zero EUR.
    def failing_fetch(url: str) -> bytes:
        msg = "connection reset"
        raise ExchangeRateProviderError(msg)

    provider = EcbReferenceRateProvider(fetch=failing_fetch)
    with pytest.raises(ExchangeRateProviderError):
        provider.lookup_eur_rate("USD", _FRIDAY)


@pytest.mark.parametrize("currency", ("USD", "ARS", "XYZ"))
def test_without_the_history_file_no_foreign_currency_is_answered_and_the_portal_is_not_asked(currency: str) -> None:
    answer = ecb_csv_fetch(_ECB_QUOTES, series=_SERIES)
    portal: list[str] = []

    def fetch(url: str) -> bytes | None:
        if is_history_request(url):
            raise ExchangeRateProviderError("timed out")
        portal.append(url)
        return answer(url)

    provider = EcbReferenceRateProvider(fetch=fetch)
    provider.read_ahead([(currency, _FRIDAY), ("GBP", _THURSDAY), ("MAD", _FRIDAY)])

    with pytest.raises(ExchangeRateProviderError):
        provider.lookup_eur_rate(currency, _FRIDAY)
    assert provider.lookup_eur_rate("EUR", _FRIDAY).rate == Decimal("1")
    assert portal == []


def test_a_history_file_the_ecb_does_not_publish_is_a_failure_not_an_unsupported_currency() -> None:
    provider = EcbReferenceRateProvider(fetch=lambda url: None)

    with pytest.raises(ExchangeRateProviderError):
        provider.lookup_eur_rate("USD", _FRIDAY)


def _archive(csv_text: str, *, member: str = ecb_provider.ECB_HISTORY_MEMBER) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(member, csv_text)
    return buffer.getvalue()


_GOOD_HISTORY = reference_rate_history_csv(_ECB_QUOTES)


def _replace_line(index: int, line: str) -> str:
    lines = _GOOD_HISTORY.split("\n")
    lines[index] = line
    return "\n".join(lines)


@pytest.mark.parametrize(
    "payload",
    (
        pytest.param(b"not a zip", id="not-a-zip"),
        pytest.param(_archive(_GOOD_HISTORY, member="other.csv"), id="other-member"),
        pytest.param(_archive(_GOOD_HISTORY.replace("Date,", "Fecha,", 1)), id="date-header"),
        pytest.param(_archive(_GOOD_HISTORY.replace("GBP,", "gbp,", 1)), id="currency-header"),
        pytest.param(_archive(_GOOD_HISTORY.replace("GBP,USD,", "GBP,GBP,", 1)), id="repeated-currency"),
        pytest.param(_archive(_GOOD_HISTORY.replace("GBP,USD,\n", "GBP,USD\n", 1)), id="unclosed-header"),
        pytest.param(_archive("Date,GBP,USD,\n"), id="no-rows"),
        pytest.param(_archive(f"Date,\n{_FRIDAY},\n"), id="no-currencies"),
        pytest.param(_archive(_GOOD_HISTORY.rstrip("\n")), id="unterminated"),
        pytest.param(_archive(_GOOD_HISTORY.replace("\n", "\r\n")), id="crlf"),
        pytest.param(_archive(_replace_line(1, f"{_FRIDAY},0.84183,")), id="short-row"),
        pytest.param(_archive(_replace_line(1, f"{_FRIDAY},0.84183,NaN,")), id="nan-cell"),
        pytest.param(_archive(_replace_line(1, f"{_FRIDAY},0.84183,-1.0889,")), id="negative-cell"),
        pytest.param(_archive(_replace_line(1, f"{_FRIDAY},0.84183,,")), id="blank-cell"),
        pytest.param(_archive(_replace_line(1, f"{_THURSDAY},0.84183,1.0889,")), id="repeated-date"),
        pytest.param(_archive(_replace_line(1, f"{_FRIDAY:%d/%m/%Y},0.84183,1.0889,")), id="date-format"),
    ),
)
def test_a_history_file_not_in_the_published_shape_is_refused(payload: bytes) -> None:
    with pytest.raises(ExchangeRateProviderError, match="refusing the ECB reference-rate history file"):
        parse_reference_rate_history(payload)

    provider = EcbReferenceRateProvider(fetch=lambda url: payload)
    with pytest.raises(ExchangeRateProviderError):
        provider.lookup_eur_rate("USD", _FRIDAY)


def test_the_history_columns_come_from_its_header() -> None:
    history = parse_reference_rate_history(reference_rate_history_archive(_GOOD_HISTORY))

    assert history.currencies == {"GBP", "USD"}
    assert history.newest == _FRIDAY


def _scripted(monkeypatch: pytest.MonkeyPatch, respond: Callable[[httpx.Request], httpx.Response]) -> None:
    real_client = httpx.Client

    def scripted_client(**kwargs: object) -> httpx.Client:
        return real_client(transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "Client", scripted_client)


@pytest.mark.parametrize(("status", "outcome"), ((404, None), (200, b"body")))
@pytest.mark.parametrize("url", (ECB_HISTORY_URL, observation_url("XYZ", _MONTH_START, _FRIDAY)))
def test_the_live_transport_reports_an_unpublished_answer_as_none(
    monkeypatch: pytest.MonkeyPatch, status: int, outcome: bytes | None, url: str
) -> None:
    """The ECB answers HTTP 404 for what it does not publish; that is an answer, not a fault."""
    _scripted(monkeypatch, lambda request: httpx.Response(status, content=b"body"))

    assert ecb_provider.https_fetch(url) == outcome


def test_the_live_transport_still_raises_on_a_server_fault(monkeypatch: pytest.MonkeyPatch) -> None:
    _scripted(monkeypatch, lambda request: httpx.Response(503))

    with pytest.raises(ExchangeRateProviderError):
        ecb_provider.https_fetch(observation_url("USD", _MONTH_START, _FRIDAY))


@pytest.mark.parametrize(
    "url",
    (
        "http://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip",
        "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml",
        "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip?x=1",
        "https://ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip",
        "https://data-api.ecb.europa.eu/service/data/ICP/M.U2.N.000000.4.ANR",
        "https://data-api.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip",
        "https://www.ecb.europa.eu.example/stats/eurofxref/eurofxref-hist.zip",
    ),
)
def test_the_live_transport_refuses_any_other_address(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    _scripted(monkeypatch, lambda request: pytest.fail(f"the transport reached {request.url}"))

    with pytest.raises(ExchangeRateProviderError, match="refusing non-https or non-ECB"):
        ecb_provider.https_fetch(url)


def test_default_provider_is_cached() -> None:
    assert default_ecb_rate_provider() is default_ecb_rate_provider()


def test_normalizer_converts_gbp_to_eur_via_provider() -> None:
    # End-to-end: the service multiplies amount * rate, so a GBP amount converts
    # to a larger EUR amount (GBP stronger than EUR).
    service = CurrencyNormalizationService(rate_provider=EcbReferenceRateProvider(fetch=ecb_csv_fetch(_ECB_QUOTES)))
    result = service.normalize(MonetaryAmount(amount=Decimal("1000.00"), currency="GBP"), _FRIDAY)
    assert result.status is CurrencyNormalizationStatus.NORMALIZED
    assert result.eur_amount == (Decimal("1000.00") * (Decimal("1") / Decimal("0.84183"))).quantize(Decimal("0.01"))
    assert result.eur_amount is not None
    assert result.eur_amount > Decimal("1000.00")
    assert result.rate_observation_date == _FRIDAY


def test_normalizer_reports_an_unpublished_currency_without_a_euro_amount() -> None:
    service = CurrencyNormalizationService(rate_provider=EcbReferenceRateProvider(fetch=ecb_csv_fetch(_ECB_QUOTES)))

    result = service.normalize(MonetaryAmount(amount=Decimal("1000.00"), currency="XYZ"), _FRIDAY)

    assert result.status is CurrencyNormalizationStatus.UNSUPPORTED_CURRENCY
    assert result.eur_amount is None
