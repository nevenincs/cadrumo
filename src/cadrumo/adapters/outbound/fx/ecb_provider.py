"""ECB euro reference-rate exchange-rate provider.

Implements the :class:`domain.currency.service.ExchangeRateProvider` protocol against the
European Central Bank's published euro foreign exchange reference rates. The ECB
rates are the official exchange rate of Spanish law (Ley 46/1998 art. 36)
accepted for IRPF, IVA, and PGC conversion.

The ECB publishes EUR-base quotes (``1 EUR = rate CCY``). The
:class:`domain.currency.service.CurrencyNormalizationService` expects a CCY->EUR
rate (so ``eur = amount * rate``), so this provider answers with ``1 / ecb_rate``.

The ECB publishes only on TARGET working days, so a lookup reaches back by
:data:`LOOKBACK_DAYS` and takes the most recent published observation on or
before the requested date, recording that observation's own date.

Two ECB sources answer, each for its own currencies:

* The reference-rate history file (:data:`ECB_HISTORY_URL`) holds every
  publication of every currency it has a column for, in one download. A
  currency with a column is answered from that file alone: it is read once per
  process, and read again only when a lookup asks for a date after its newest
  row and later than any date asked of an earlier read, since that date may
  postdate the download. A blank (``N/A``) cell is no publication that day.
* A currency the file has no column for is asked of the ECB Data Portal one
  calendar year at a time (from :data:`LOOKBACK_DAYS` before 1 January, so an
  early-January date still reaches the last December publication). The Portal
  answers HTTP 404 for a series it does not publish, which the transport
  reports as ``None`` and the provider as an unsupported currency. A caller
  holding many dates over several years reads those years ahead, several at
  once.

A transport or protocol failure, and a history file that is not in the shape
the ECB publishes, raise :exc:`domain.currency.errors.ExchangeRateProviderError`
rather than answering: an unreachable ECB must not be indistinguishable from a
currency the ECB does not publish, which would silently degrade ledger rows to a
zero EUR value. Without the history file no foreign currency is answered, since
which currencies it carries is unknown until it is read.

The default transport (:func:`https_fetch`) reaches the live European Central
Bank hosts unconditionally, because reaching them is what this adapter is for.
Holding a deterministic suite off those hosts is a TEST concern, carried by the
``aeat_live`` marker rather than by a production branch: a deterministic suite
injects a :data:`RateFetch` transport (``tests.ecb_stub.ecb_csv_fetch``), and a
test that genuinely wants the published rates declares ``aeat_live`` and is
selected only by the live lane.
"""

from __future__ import annotations

import csv
import io
import re
import time
import zipfile
from array import array
from bisect import bisect_right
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
from ....core.logging import get_logger
from ....core.parsing.codes import normalise_iso_4217_currency
from ....core.parsing.dates import parse_iso8601_date
from ....domain.currency.errors import ExchangeRateProviderError
from ....domain.currency.models import EurRateLookup, EurRateLookupStatus
from ....domain.currency.service import ECB_RATE_SOURCE_ID

_LOGGER = get_logger(__name__)

ECB_DATA_API_HOST = "data-api.ecb.europa.eu"
ECB_EXR_ENDPOINT = f"https://{ECB_DATA_API_HOST}/service/data/EXR"
_ECB_EXR_PATH_PREFIX = "/service/data/EXR/"

ECB_WEBSITE_HOST = "www.ecb.europa.eu"
ECB_HISTORY_PATH = "/stats/eurofxref/eurofxref-hist.zip"
ECB_HISTORY_URL = f"https://{ECB_WEBSITE_HOST}{ECB_HISTORY_PATH}"
#: The one member of the history archive.
ECB_HISTORY_MEMBER = "eurofxref-hist.csv"
#: The history CSV is about 2 MB; a member claiming far more is not the ECB's file.
_HISTORY_MAX_BYTES = 64 * 1024 * 1024
_HISTORY_DATE_HEADER = "Date"
_HISTORY_CURRENCY = re.compile(r"[A-Z]{3}")
#: A row: its date, then per currency a plain decimal quote or N/A, then the closing empty cell.
_HISTORY_ROW = re.compile(r"\d{4}-\d{2}-\d{2}(?:,(?:N/A|\d+(?:\.\d+)?))*,")

# The longest ECB non-publication run is the TARGET year-end closure plus its
# adjacent weekends, comfortably under a week; 14 days leaves margin without
# ever reaching back into a materially different rate. A year-end request on a
# closure day therefore resolves to the last publication before it.
LOOKBACK_DAYS = 14

#: How many years a read-ahead asks the Data Portal for at the same time.
_YEARS_READ_AT_ONCE = 8

#: Transport contract: given a URL, return the response body, or ``None`` when
#: the ECB answers that it publishes nothing there (HTTP 404).
RateFetch = Callable[[str], bytes | None]


class ReferenceRateHistory:
    """The ECB reference-rate history, held as its own CSV rows and parsed per lookup.

    Rows are kept as text in date order with their dates beside them, so the
    table costs about the size of the published file; a cell becomes a
    ``Decimal`` only when a lookup reads it.
    """

    __slots__ = ("_columns", "_days", "_rows")

    def __init__(self, columns: Mapping[str, int], days: array[int], rows: tuple[str, ...]) -> None:
        """Hold ``rows``, oldest first, with their ``days`` as ordinals and each currency's cell index."""
        self._columns = dict(columns)
        self._days = days
        self._rows = rows

    @property
    def currencies(self) -> frozenset[str]:
        """Return the currencies the file has a column for."""
        return frozenset(self._columns)

    @property
    def newest(self) -> date:
        """Return the date of the file's newest row."""
        return date.fromordinal(self._days[-1])

    def latest_in_window(self, currency: str, start: date, end: date) -> tuple[date, Decimal] | None:
        """Return the latest usable publication of ``currency`` from ``start`` to ``end``, both included."""
        column = self._columns[currency]
        position = bisect_right(self._days, end.toordinal())
        first = start.toordinal()
        while position > 0 and self._days[position - 1] >= first:
            position -= 1
            quote = _usable_quote(self._rows[position].split(",")[column])
            if quote is not None:
                return date.fromordinal(self._days[position]), quote
        return None


class EcbReferenceRateProvider:
    """EUR reference-rate provider backed by the ECB's published reference rates."""

    def __init__(
        self,
        *,
        fetch: RateFetch | None = None,
        lookback_days: int = LOOKBACK_DAYS,
    ) -> None:
        """Construct the provider.

        Args:
            fetch: Transport returning a response body for a URL. Defaults to a
                guarded HTTPS reader bound to the ECB hosts; tests inject a fake
                so no suite depends on the network.
            lookback_days: How far back a lookup may reach for the most recent
                prior publication when the requested date is not a TARGET
                working day.
        """
        self._fetch = fetch or https_fetch
        self._lookback = timedelta(days=lookback_days)
        # Resolved results are memoized per (currency, date). The history file
        # is held once read, with the latest date any read of it was asked to
        # cover; a currency without a column has its published year memoized
        # per (currency, year), None for a series the ECB does not publish.
        self._resolved: dict[tuple[str, date], EurRateLookup] = {}
        self._history: ReferenceRateHistory | None = None
        self._history_covers: date | None = None
        self._years: dict[tuple[str, int], tuple[tuple[date, Decimal], ...] | None] = {}

    @property
    def rate_source_id(self) -> str:
        """Return :data:`ECB_RATE_SOURCE_ID`, the stamped rate authority."""
        return ECB_RATE_SOURCE_ID

    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        """Return the CCY->EUR rate for ``rate_date`` or the most recent publication before it.

        The answer is unsupported when the ECB publishes no rate for
        ``currency`` and missing when it has no usable publication in the
        look-back window ending at ``rate_date``.

        Raises:
            ExchangeRateProviderError: When the ECB cannot be reached or returns
                an unusable response.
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
        """Read what the given currencies and dates need before each is looked up.

        That is the history file, and for currencies it has no column for, their
        Data Portal years, several at once: the Portal answers one year in
        seconds and many years in one request too slowly for the lookup timeout.
        A read that fails is left unread: its lookup asks again and raises if
        the ECB still does not answer.
        """
        wanted = dict.fromkeys((_normalise_ecb_currency(currency), day) for currency, day in lookups)
        foreign = [(code, day) for code, day in wanted if code != DEFAULT_CURRENCY]
        if not foreign:
            return
        try:
            history = self._history_through(max(day for _, day in foreign))
        except ExchangeRateProviderError:
            return
        unread = [
            key
            for key in dict.fromkeys((code, day.year) for code, day in foreign if code not in history.currencies)
            if key not in self._years
        ]
        if len(unread) < 2:
            return
        with ThreadPoolExecutor(max_workers=_YEARS_READ_AT_ONCE, thread_name_prefix="ecb-rates") as pool:
            reads = {key: pool.submit(copy_context().run, self._read_year, *key) for key in unread}
        for key, read in reads.items():
            if not isinstance(read.exception(), ExchangeRateProviderError):
                self._years[key] = read.result()

    def _resolve(self, code: str, rate_date: date) -> EurRateLookup:
        history = self._history_through(rate_date)
        if code in history.currencies:
            return _answer(history.latest_in_window(code, rate_date - self._lookback, rate_date), rate_date)
        return self._resolve_series(code, rate_date)

    def _history_through(self, rate_date: date) -> ReferenceRateHistory:
        """Return the history file, read again when ``rate_date`` may postdate every read so far."""
        history = self._history
        covers = self._history_covers
        if history is not None and (rate_date <= history.newest or (covers is not None and rate_date <= covers)):
            return history
        history = self._read_history()
        self._history = history
        self._history_covers = rate_date if covers is None else max(covers, rate_date)
        return history

    def _read_history(self) -> ReferenceRateHistory:
        began = time.monotonic()
        try:
            payload = self._fetch(ECB_HISTORY_URL)
            if payload is None:
                msg = "the ECB answered that it publishes no reference-rate history file"
                raise ExchangeRateProviderError(msg)
            return parse_reference_rate_history(payload)
        except ExchangeRateProviderError:
            _LOGGER.warning("ECB reference-rate history not read seconds=%.2f", time.monotonic() - began)
            raise

    def _published_beyond(self, code: str, rate_date: date) -> bool:
        """Whether an observation already read postdates ``rate_date``, so its window cannot gain one."""
        return any(
            published is not None and bool(published) and rate_date <= published[-1][0]
            for year in (rate_date.year, rate_date.year + 1)
            for published in (self._years.get((code, year)),)
        )

    def _resolve_series(self, code: str, rate_date: date) -> EurRateLookup:
        published = self._published_year(code, rate_date.year)
        if published is None:
            return _unsupported(rate_date)
        if self._published_beyond(code, rate_date):
            window_start = rate_date - self._lookback
            return _latest_in_window([row for row in published if window_start <= row[0] <= rate_date], rate_date)
        payload = self._fetch(observation_url(code, rate_date - self._lookback, rate_date))
        if payload is None:
            return _unsupported(rate_date)
        return _latest_in_window(parse_observations(_text(payload)), rate_date)

    def _published_year(self, code: str, year: int) -> tuple[tuple[date, Decimal], ...] | None:
        """Return the year's observations in date order, read once, or ``None`` for an unpublished series."""
        key = (code, year)
        if key not in self._years:
            self._years[key] = self._read_year(code, year)
        return self._years[key]

    def _read_year(self, code: str, year: int) -> tuple[tuple[date, Decimal], ...] | None:
        """Ask for the year, from early enough that an early-January date finds its publication."""
        payload = self._fetch(observation_url(code, date(year, 1, 1) - self._lookback, date(year, 12, 31)))
        return None if payload is None else tuple(sorted(parse_observations(_text(payload))))


def _unsupported(rate_date: date) -> EurRateLookup:
    return EurRateLookup(
        status=EurRateLookupStatus.UNSUPPORTED_CURRENCY,
        rate_date=rate_date,
        source=ECB_RATE_SOURCE_ID,
    )


def _latest_in_window(observations: list[tuple[date, Decimal]], rate_date: date) -> EurRateLookup:
    # The window ends at rate_date, so the latest observation in it is the
    # operation-date rate or the most recent prior publication.
    return _answer(max(observations, key=lambda row: row[0]) if observations else None, rate_date)


def _answer(observation: tuple[date, Decimal] | None, rate_date: date) -> EurRateLookup:
    if observation is None:
        return EurRateLookup(
            status=EurRateLookupStatus.MISSING_RATE,
            rate_date=rate_date,
            source=ECB_RATE_SOURCE_ID,
        )
    # Every observation either source yields is finite and strictly positive,
    # so the inversion below cannot divide by zero or by a non-finite value.
    observed_on, ecb_rate = observation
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


def _text(payload: bytes) -> str:
    try:
        return payload.decode(UTF_8_ENCODING)
    except UnicodeDecodeError as exc:
        msg = "the ECB Data Portal answered with a body that is not UTF-8"
        raise ExchangeRateProviderError(msg) from exc


def _refused_history(reason: str) -> ExchangeRateProviderError:
    return ExchangeRateProviderError(f"refusing the ECB reference-rate history file: {reason}")


def parse_reference_rate_history(payload: bytes) -> ReferenceRateHistory:
    """Read the ECB reference-rate history archive, refusing anything not in its published shape.

    The archive holds one CSV: a ``Date`` header cell, then one three-letter
    column per currency, then an empty cell closing every line; a row per
    publication day, newest first, each cell a plain decimal quote or ``N/A``.

    Raises:
        ExchangeRateProviderError: When the archive, its header or any row is
            not in that shape.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            members = archive.infolist()
            if (
                len(members) != 1
                or members[0].filename != ECB_HISTORY_MEMBER
                or members[0].file_size > _HISTORY_MAX_BYTES
            ):
                raise _refused_history("the archive does not hold exactly the history CSV")
            text = archive.read(members[0]).decode("ascii")
    except (zipfile.BadZipFile, EOFError, NotImplementedError, RuntimeError, UnicodeDecodeError, ValueError) as exc:
        raise _refused_history("the archive cannot be read") from exc
    lines = text.split("\n")
    if len(lines) < 3 or lines[-1] != "":
        raise _refused_history("the file holds no rows or does not end its last line")
    header = lines[0].split(",")
    codes = header[1:-1]
    if (
        header[0] != _HISTORY_DATE_HEADER
        or header[-1] != ""
        or not codes
        or len(set(codes)) != len(codes)
        or not all(_HISTORY_CURRENCY.fullmatch(code) for code in codes)
    ):
        raise _refused_history("the header is not a date column followed by currency columns")
    separators = len(header) - 1
    days = array("i")
    for line in lines[1:-1]:
        if line.count(",") != separators or not _HISTORY_ROW.fullmatch(line):
            raise _refused_history("a row is not a date followed by a quote or N/A for each currency")
        day = parse_iso8601_date(line[:10])
        if day is None or (days and day.toordinal() >= days[-1]):
            raise _refused_history("the rows are not one per date, newest first")
        days.append(day.toordinal())
    days.reverse()
    return ReferenceRateHistory(
        columns={code: index for index, code in enumerate(codes, start=1)},
        days=days,
        rows=tuple(reversed(lines[1:-1])),
    )


def parse_observations(payload: str) -> list[tuple[date, Decimal]]:
    """Parse an ECB ``csvdata`` response into ``[(date, ecb_eur_base_rate)]``.

    A non-publication window yields an empty body, and the ECB emits rows with a
    blank ``OBS_VALUE`` for series gaps; both produce no observations rather
    than an error, so the caller reports a missing rate.

    An unusable ``OBS_VALUE`` is decided by :func:`_usable_quote`, and the test
    is USABILITY rather than convertibility. ``Decimal`` converts ``NaN`` and
    the infinities happily: ``NaN`` used to reach a ``<= 0`` comparison that
    raises :exc:`~decimal.InvalidOperation` for a quiet NaN, escaping as a raw
    decimal exception instead of the provider's typed error, and ``Infinity``
    inverted to an effectively-zero exchange rate, converting every amount to
    nothing at all. A non-finite or non-positive value is therefore treated
    exactly as a malformed one: no observation.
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
    quote = _usable_quote(value)
    return None if quote is None else (day, quote)


def _usable_quote(value: str) -> Decimal | None:
    """Return a published quote as a finite, strictly positive ``Decimal``, or ``None`` for a gap."""
    try:
        quote = Decimal(value)
    except InvalidOperation:
        return None
    if not quote.is_finite() or quote <= 0:
        return None
    return quote


def _is_ecb_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.params or parsed.fragment:
        return False
    if parsed.netloc == ECB_WEBSITE_HOST:
        return parsed.path == ECB_HISTORY_PATH and not parsed.query
    return parsed.netloc == ECB_DATA_API_HOST and parsed.path.startswith(_ECB_EXR_PATH_PREFIX)


def https_fetch(url: str) -> bytes | None:
    """Read ``url`` over HTTPS, constrained to the history file and the Data Portal's EXR series.

    A 404 is the ECB saying it publishes nothing there, which is an answer about
    the currency, so it returns ``None`` rather than raising.

    Carries no test-awareness. Keeping a deterministic suite off the live hosts
    is enforced by the ``aeat_live`` marker contract, not by a production
    branch reading a pytest-only opt-in.
    """
    if not _is_ecb_url(url):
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
            return response.content
    except (httpx.HTTPError, TimeoutError, OSError) as exc:
        msg = f"ECB euro reference-rate lookup failed for {url!r}: {exc}"
        raise ExchangeRateProviderError(msg) from exc


@lru_cache(maxsize=1)
def default_ecb_rate_provider() -> EcbReferenceRateProvider:
    """Return the process-wide :class:`EcbReferenceRateProvider` (cached).

    Caching the instance keeps its history file and per-(currency, date) memo
    shared across every lookup in the process, so a multi-row ledger import
    re-uses resolved rates. Process hosts bind this as their exchange-rate
    provider factory; conversion code resolves the bound provider rather than
    calling this directly.
    """
    return EcbReferenceRateProvider()


__all__ = [
    "ECB_DATA_API_HOST",
    "ECB_EXR_ENDPOINT",
    "ECB_HISTORY_MEMBER",
    "ECB_HISTORY_URL",
    "ECB_WEBSITE_HOST",
    "LOOKBACK_DAYS",
    "EcbReferenceRateProvider",
    "RateFetch",
    "ReferenceRateHistory",
    "default_ecb_rate_provider",
]
