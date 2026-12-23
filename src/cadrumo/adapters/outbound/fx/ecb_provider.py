"""ECB euro reference-rate exchange-rate provider.

Implements the :class:`domain.currency.service.ExchangeRateProvider` protocol against the
European Central Bank Data Portal, resolving each rate from the published series
at lookup time. The ECB rates are the official exchange rate of Spanish law (Ley
46/1998 art. 36) accepted for IRPF, IVA, and PGC conversion.

The ECB publishes EUR-base quotes (``1 EUR = rate CCY``). The
:class:`domain.currency.service.CurrencyNormalizationService` expects a CCY->EUR
rate (so ``eur = amount * rate``), so this provider answers with ``1 / ecb_rate``.

The ECB publishes only on TARGET working days and the Data Portal answers a
non-publication date with an empty result set, so a lookup reaches back by
:data:`LOOKBACK_DAYS` and takes the most recent published observation on or
before the requested date, recording that observation's own date. A currency
the ECB publishes no series for answers HTTP 404, which the transport reports as
``None`` and the provider as an unsupported currency.

A lookup reads the currency's whole calendar year in one request (from
:data:`LOOKBACK_DAYS` before 1 January, so an early-January date still reaches
the last December publication) and answers every later date of that year up to
the year's latest observation from it. A statement of a year's foreign rows then
costs one request per currency rather than one per row date, which a ledger
import's settlement wait cannot afford over the network. A date after that
latest observation may postdate the read, so it asks for its own window. A
caller holding many dates over several years reads those years ahead, several at
once.

A transport or protocol failure raises
:exc:`domain.currency.errors.ExchangeRateProviderError` rather than answering:
an unreachable ECB must not be indistinguishable from a currency the ECB does
not publish, which would silently degrade ledger rows to a zero EUR value.

The default transport (:func:`https_fetch`) reaches the live European Central
Bank host unconditionally, because reaching it is what this adapter is for.
Holding a deterministic suite off that host is a TEST concern, carried by the
``aeat_live`` marker rather than by a production branch: a deterministic suite
injects a :data:`RateFetch` transport (``tests.ecb_stub.ecb_csv_fetch``), and a
test that genuinely wants the published series declares ``aeat_live`` and is
selected only by the live lane.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from urllib.parse import urlparse

from ....core.config import load_settings
from ....core.errors.hierarchy import CoreValidationError
from ....core.external_constants import DEFAULT_CURRENCY, UTF_8_ENCODING
from ....core.parsing.codes import normalise_iso_4217_currency
from ....core.parsing.dates import parse_iso8601_date
from ....domain.currency.errors import ExchangeRateProviderError
from ....domain.currency.models import EurRateLookup, EurRateLookupStatus
from ....domain.currency.service import ECB_RATE_SOURCE_ID

ECB_DATA_API_HOST = "data-api.ecb.europa.eu"
ECB_EXR_ENDPOINT = f"https://{ECB_DATA_API_HOST}/service/data/EXR"

# The longest ECB non-publication run is the TARGET year-end closure plus its
# adjacent weekends, comfortably under a week; 14 days leaves margin without
# ever reaching back into a materially different rate. A year-end request on a
# closure day therefore resolves to the last publication before it.
LOOKBACK_DAYS = 14

#: How many years a read-ahead asks the Data Portal for at the same time.
_YEARS_READ_AT_ONCE = 8

#: Transport contract: given a URL, return the response body as text, or ``None``
#: when the Data Portal publishes no series for the requested currency.
RateFetch = Callable[[str], str | None]


class EcbReferenceRateProvider:
    """EUR reference-rate provider backed by the live ECB Data Portal series."""

    def __init__(
        self,
        *,
        fetch: RateFetch | None = None,
        lookback_days: int = LOOKBACK_DAYS,
    ) -> None:
        """Construct the provider.

        Args:
            fetch: Transport returning a response body for a URL. Defaults to a
                guarded HTTPS reader bound to the ECB Data Portal host; tests
                inject a fake so no suite depends on the network.
            lookback_days: How far back a lookup may reach for the most recent
                prior publication when the requested date is not a TARGET
                working day.
        """
        self._fetch = fetch or https_fetch
        self._lookback = timedelta(days=lookback_days)
        # Resolved results are memoized per (currency, date), and each
        # currency's published year per (currency, year), None for a series
        # the ECB does not publish.
        self._resolved: dict[tuple[str, date], EurRateLookup] = {}
        self._years: dict[tuple[str, int], tuple[tuple[date, Decimal], ...] | None] = {}

    @property
    def rate_source_id(self) -> str:
        """Return :data:`ECB_RATE_SOURCE_ID`, the stamped rate authority."""
        return ECB_RATE_SOURCE_ID

    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        """Return the CCY->EUR rate for ``rate_date`` or the most recent publication before it.

        The answer is unsupported when the ECB publishes no series for
        ``currency`` and missing when the series has no usable observation in
        the look-back window ending at ``rate_date``.

        Raises:
            ExchangeRateProviderError: When the ECB Data Portal cannot be
                reached or returns an unusable response.
        """
        code = _normalise_ecb_currency(currency)
        if code == DEFAULT_CURRENCY:
            return EurRateLookup(
                status=EurRateLookupStatus.FOUND,
                rate_date=rate_date,
                source=ECB_RATE_SOURCE_ID,
                rate=Decimal("1"),
                observation_date=rate_date,
            )
        key = (code, rate_date)
        if key not in self._resolved:
            self._resolved[key] = self._resolve(code, rate_date)
        return self._resolved[key]

    def read_ahead(self, lookups: Iterable[tuple[str, date]]) -> None:
        """Read the years of the given currencies and dates, several at once, before each is looked up.

        The ECB answers one year in seconds and many years in one request too
        slowly for the lookup timeout, so a batch over many years asks for each
        year on its own connection. A year that cannot be read is left unread:
        its lookup asks again and raises if the ECB still does not answer.
        """
        wanted = dict.fromkeys((_normalise_ecb_currency(currency), day.year) for currency, day in lookups)
        unread = [key for key in wanted if key[0] != DEFAULT_CURRENCY and key not in self._years]
        if len(unread) < 2:
            return
        with ThreadPoolExecutor(max_workers=_YEARS_READ_AT_ONCE, thread_name_prefix="ecb-rates") as pool:
            reads = {key: pool.submit(copy_context().run, self._read_year, *key) for key in unread}
        for key, read in reads.items():
            if not isinstance(read.exception(), ExchangeRateProviderError):
                self._years[key] = read.result()

    def _published_beyond(self, code: str, rate_date: date) -> bool:
        """Whether an observation already read postdates ``rate_date``, so its window cannot gain one."""
        return any(
            published is not None and bool(published) and rate_date <= published[-1][0]
            for year in (rate_date.year, rate_date.year + 1)
            for published in (self._years.get((code, year)),)
        )

    def _resolve(self, code: str, rate_date: date) -> EurRateLookup:
        published = self._published_year(code, rate_date.year)
        if published is None:
            return EurRateLookup(
                status=EurRateLookupStatus.UNSUPPORTED_CURRENCY,
                rate_date=rate_date,
                source=ECB_RATE_SOURCE_ID,
            )
        if self._published_beyond(code, rate_date):
            window_start = rate_date - self._lookback
            return self._latest_in_window([row for row in published if window_start <= row[0] <= rate_date], rate_date)
        payload = self._fetch(observation_url(code, rate_date - self._lookback, rate_date))
        if payload is None:
            return EurRateLookup(
                status=EurRateLookupStatus.UNSUPPORTED_CURRENCY,
                rate_date=rate_date,
                source=ECB_RATE_SOURCE_ID,
            )
        return self._latest_in_window(parse_observations(payload), rate_date)

    def _published_year(self, code: str, year: int) -> tuple[tuple[date, Decimal], ...] | None:
        """Return the year's observations in date order, read once, or ``None`` for an unpublished series."""
        key = (code, year)
        if key not in self._years:
            self._years[key] = self._read_year(code, year)
        return self._years[key]

    def _read_year(self, code: str, year: int) -> tuple[tuple[date, Decimal], ...] | None:
        """Ask for the year, from early enough that an early-January date finds its publication."""
        payload = self._fetch(observation_url(code, date(year, 1, 1) - self._lookback, date(year, 12, 31)))
        return None if payload is None else tuple(sorted(parse_observations(payload)))

    @staticmethod
    def _latest_in_window(observations: list[tuple[date, Decimal]], rate_date: date) -> EurRateLookup:
        if not observations:
            return EurRateLookup(
                status=EurRateLookupStatus.MISSING_RATE,
                rate_date=rate_date,
                source=ECB_RATE_SOURCE_ID,
            )
        # The window ends at rate_date, so the latest observation in it is the
        # operation-date rate or the most recent prior publication. Every
        # observation the parser yields is finite and strictly positive, so
        # the inversion below cannot divide by zero or by a non-finite value.
        observed_on, ecb_rate = max(observations, key=lambda row: row[0])
        # ECB quotes EUR-base (1 EUR = ecb_rate CCY); CCY->EUR is the inverse.
        return EurRateLookup(
            status=EurRateLookupStatus.FOUND,
            rate_date=rate_date,
            source=ECB_RATE_SOURCE_ID,
            rate=Decimal("1") / ecb_rate,
            observation_date=observed_on,
        )


def observation_url(currency: str, start: date, end: date) -> str:
    """Build the ECB Data Portal daily-spot observation URL for one currency."""
    code = _normalise_ecb_currency(currency)
    return (
        f"{ECB_EXR_ENDPOINT}/D.{code}.EUR.SP00.A"
        f"?startPeriod={start.isoformat()}&endPeriod={end.isoformat()}&format=csvdata"
    )


def _normalise_ecb_currency(currency: str) -> str:
    """Return a canonical currency code safe to embed in an ECB series path."""
    try:
        return normalise_iso_4217_currency(currency)
    except CoreValidationError as exc:
        msg = f"ECB exchange-rate currency must be a three-letter ISO 4217 code; got {currency!r}"
        raise ExchangeRateProviderError(msg) from exc


def parse_observations(payload: str) -> list[tuple[date, Decimal]]:
    """Parse an ECB ``csvdata`` response into ``[(date, ecb_eur_base_rate)]``.

    A non-publication window yields an empty body, and the ECB emits rows with a
    blank ``OBS_VALUE`` for series gaps; both produce no observations rather
    than an error, so the caller reports a missing rate.

    This is the single place that decides whether an ``OBS_VALUE`` is a usable
    quote, and the test is USABILITY rather than convertibility. Only
    ``InvalidOperation`` used to be caught, so ``Decimal`` conversion success
    stood in for the question — and ``Decimal`` converts ``NaN`` and the
    infinities happily. Two failures followed, both downstream of here and
    neither visible as a parse problem: ``NaN`` reached the caller's ``<= 0``
    comparison, which raises :exc:`~decimal.InvalidOperation` for a quiet NaN,
    so a corrupted response escaped as a raw decimal exception instead of the
    provider's promised typed error; and ``Infinity`` passed that comparison
    and inverted to an effectively-zero exchange rate, converting every amount
    to nothing at all.

    A non-finite or non-positive value is therefore treated exactly as a
    malformed one — no observation — which keeps this function's documented
    "unusable value is a gap" policy single-valued rather than splitting it
    into a parse rule and a separate caller-side rule that disagreed about
    which values count.
    """
    if not payload.strip():
        return []
    observations: list[tuple[date, Decimal]] = []
    for row in csv.DictReader(io.StringIO(payload)):
        observation = _parse_observation_row(row)
        if observation is not None:
            observations.append(observation)
    return observations


def _parse_observation_row(
    row: Mapping[str | None, str | None],
) -> tuple[date, Decimal] | None:
    """Return one usable ECB observation, or ``None`` for a gap/malformed row."""
    period = (row.get("TIME_PERIOD") or "").strip()
    value = (row.get("OBS_VALUE") or "").strip()
    if not period or not value:
        return None
    day = parse_iso8601_date(period)
    if day is None:
        return None
    try:
        quote = Decimal(value)
    except InvalidOperation:
        return None
    if not quote.is_finite() or quote <= 0:
        return None
    return day, quote


def https_fetch(url: str) -> str | None:
    """Read ``url`` over HTTPS, constrained to the ECB Data Portal host.

    A 404 is the Data Portal saying it publishes no such series, which is an
    answer about the currency, so it returns ``None`` rather than raising.

    Carries no test-awareness. Keeping a deterministic suite off the live host is
    enforced by the ``aeat_live`` marker contract, not by a production branch
    reading a pytest-only opt-in.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != ECB_DATA_API_HOST:
        msg = f"refusing non-https or non-ECB exchange-rate URL: {url!r}"
        raise ExchangeRateProviderError(msg)
    # The HTTP client loads only when a rate is actually fetched, so a host can
    # compose this provider without paying for the transport.
    import httpx

    settings = load_settings()
    timeout = settings.cadrumo_fx_rate_lookup_timeout_s
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.get(url)
            if response.status_code == httpx.codes.NOT_FOUND:
                return None
            response.raise_for_status()
            return response.content.decode(UTF_8_ENCODING)
    except (httpx.HTTPError, TimeoutError, OSError) as exc:
        msg = f"ECB euro reference-rate lookup failed for {url!r}: {exc}"
        raise ExchangeRateProviderError(msg) from exc


@lru_cache(maxsize=1)
def default_ecb_rate_provider() -> EcbReferenceRateProvider:
    """Return the process-wide :class:`EcbReferenceRateProvider` (cached).

    Caching the instance keeps its per-(currency, date) memo shared across every
    lookup in the process, so a multi-row ledger import re-uses resolved rates.
    Process hosts bind this as their exchange-rate provider factory; conversion
    code resolves the bound provider rather than calling this directly.
    """
    return EcbReferenceRateProvider()


__all__ = [
    "ECB_DATA_API_HOST",
    "ECB_EXR_ENDPOINT",
    "LOOKBACK_DAYS",
    "EcbReferenceRateProvider",
    "RateFetch",
    "default_ecb_rate_provider",
]
