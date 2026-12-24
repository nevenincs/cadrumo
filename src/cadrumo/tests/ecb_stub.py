"""In-memory ECB transport for exchange-rate tests.

:class:`~adapters.outbound.fx.EcbReferenceRateProvider` reads the ECB's
reference-rate history file for every currency it has a column for, and asks the
ECB Data Portal one year at a time for any other currency. Each suite injects a
transport instead of reaching the network; :func:`ecb_csv_fetch` builds one from
declared observation tables.

The history file is served in the shape the ECB publishes it: a zip holding one
CSV, newest row first, ``N/A`` where a currency has no publication that day.
The Data Portal answer honours the ``startPeriod``/``endPeriod`` window of the
requested URL, exactly as the ECB does, so the provider's working-day fallback
stays under test for those currencies too: a stub that returned every seeded
observation regardless of range would make the fallback assertions tautological.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from ..core.parsing.dates import parse_iso8601_date

_HISTORY_PATH = "/stats/eurofxref/eurofxref-hist.zip"
_HISTORY_MEMBER = "eurofxref-hist.csv"
_CSV_HEADER = "KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE"

Quotes = Mapping[str, Mapping[date, Decimal]]


def reference_rate_history_csv(quotes: Quotes) -> str:
    """Return the history CSV the ECB would publish for ``quotes``, one row per date any currency was quoted."""
    codes = sorted(quotes)
    days = sorted({day for observations in quotes.values() for day in observations}, reverse=True)
    lines = [",".join(("Date", *codes, ""))]
    lines.extend(",".join((day.isoformat(), *(_cell(quotes[code].get(day)) for code in codes), "")) for day in days)
    return "\n".join(lines) + "\n"


def reference_rate_history_archive(history_csv: str) -> bytes:
    """Return ``history_csv`` zipped as the ECB publishes it."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(_HISTORY_MEMBER, history_csv)
    return buffer.getvalue()


def is_history_request(url: str) -> bool:
    """Whether ``url`` asks for the reference-rate history file."""
    return urlparse(url).path == _HISTORY_PATH


def ecb_csv_fetch(quotes: Quotes, *, series: Quotes | None = None) -> Callable[[str], bytes | None]:
    """Return a :data:`~adapters.outbound.fx.RateFetch` over declared quotes.

    Args:
        quotes: ``{currency: {publication_date: ecb_eur_base_quote}}`` in the
            ECB's own EUR-base direction (``1 EUR = quote CCY``), served as the
            columns of the history file. The file must hold at least one quote.
        series: Quotes for currencies the history file has no column for,
            served by the Data Portal. A currency in neither answers ``None``,
            the transport's report of the Portal's HTTP 404 for a series it does
            not publish; a declared series with no quote in the window answers
            an empty body, as the ECB does.

    Returns:
        A transport callable suitable for ``EcbReferenceRateProvider(fetch=...)``.
    """
    portal = series or {}
    overlap = set(quotes) & set(portal)
    if overlap:
        raise AssertionError(f"a currency is either a history column or a Data Portal series: {sorted(overlap)}")

    def _fetch(url: str) -> bytes | None:
        if is_history_request(url):
            # Built per request, so a test can publish a later day between reads.
            return reference_rate_history_archive(reference_rate_history_csv(quotes))
        parsed = urlparse(url)
        currency = parsed.path.rsplit("/", 1)[-1].split(".")[1]
        params = parse_qs(parsed.query)
        start = parse_iso8601_date(params["startPeriod"][0])
        end = parse_iso8601_date(params["endPeriod"][0])
        if start is None or end is None:
            raise AssertionError(f"provider issued an unparseable observation window: {url!r}")
        if currency in quotes:
            raise AssertionError(f"provider asked the Data Portal for a currency the history file carries: {url!r}")
        if currency not in portal:
            return None
        rows = [
            f"EXR.D.{currency}.EUR.SP00.A,D,{currency},EUR,SP00,A,{day.isoformat()},{quote}"
            for day, quote in sorted(portal[currency].items())
            if start <= day <= end
        ]
        if not rows:
            # The ECB answers an empty window with a 200 and no body at all.
            return b""
        return ("\n".join([_CSV_HEADER, *rows]) + "\n").encode()

    return _fetch


def _cell(quote: Decimal | None) -> str:
    return "N/A" if quote is None else str(quote)


__all__ = [
    "Quotes",
    "ecb_csv_fetch",
    "is_history_request",
    "reference_rate_history_archive",
    "reference_rate_history_csv",
]
