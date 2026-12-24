"""Recorded ECB reference rates for suites that must not reach the network.

The test host binds :func:`recorded_ecb_rate_provider` as its exchange-rate
provider, so ledger imports and invoice conversions run the real
:class:`~adapters.outbound.fx.ecb_provider.EcbReferenceRateProvider` parsing and
working-day fallback over rates the ECB actually published, served as its
reference-rate history file.

The recording holds a span of dates for a few currencies. A lookup outside that
span refuses with :class:`~domain.currency.errors.ExchangeRateProviderError`
rather than being answered as a date the ECB published nothing for, and a
currency the recording has no column for refuses at the Data Portal it would be
asked of: neither reaches the live hosts, and neither borrows a neighbouring
rate. The ``aeat_live`` parity test compares every recorded cell with the live
history file.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from functools import cache
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .....domain.currency.errors import ExchangeRateProviderError
from .....domain.currency.models import EurRateLookup
from .....tests.ecb_stub import is_history_request, reference_rate_history_archive
from .....tests.inventory import FIXTURES_DIR
from ..ecb_provider import ECB_HISTORY_URL, EcbReferenceRateProvider

RECORDED_ECB_RATES_PATH: Final[Path] = FIXTURES_DIR / "financial" / "ecb-reference-rate-history.recorded.json"
RECORDING_SCHEMA: Final = "cadrumo-recorded-ecb-history/v1"


class _Recording(BaseModel):
    """The checked-in recording; its header fields carry the capture provenance."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    schema_id: Literal["cadrumo-recorded-ecb-history/v1"] = Field(alias="schema")
    source: str
    captured_at: str
    provenance: str
    answers_from: date
    answers_through: date
    history_csv: str


@cache
def _recording() -> _Recording:
    try:
        recording = _Recording.model_validate_json(RECORDED_ECB_RATES_PATH.read_text(encoding="utf-8"))
    except ValidationError as error:
        raise ExchangeRateProviderError(f"unreadable ECB recording at {RECORDED_ECB_RATES_PATH}") from error
    if recording.source != ECB_HISTORY_URL:
        raise ExchangeRateProviderError("the ECB recording was captured from a different source")
    return recording


def recorded_history_csv() -> str:
    """Return the recorded rows of the ECB reference-rate history file."""
    return _recording().history_csv


@cache
def _recorded_archive() -> bytes:
    return reference_rate_history_archive(recorded_history_csv())


def recorded_ecb_fetch(url: str) -> bytes:
    """Answer the history file from the recording, and refuse every other request."""
    if is_history_request(url):
        return _recorded_archive()
    raise ExchangeRateProviderError(
        f"no recorded ECB answer for {url!r}; re-record {RECORDED_ECB_RATES_PATH.name} from the live file"
    )


class RecordedEcbRateProvider:
    """The real provider over the recording, refusing dates the recording does not span."""

    def __init__(self) -> None:
        recording = _recording()
        self._span = (recording.answers_from, recording.answers_through)
        self._provider = EcbReferenceRateProvider(fetch=recorded_ecb_fetch)

    @property
    def rate_source_id(self) -> str:
        """Return the real provider's rate source."""
        return self._provider.rate_source_id

    @property
    def span(self) -> tuple[date, date]:
        """Return the first and last dates the recording answers."""
        return self._span

    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        """Look ``currency`` up for ``rate_date``, or refuse a date outside the recording."""
        first, last = self._span
        if not first <= rate_date <= last:
            raise ExchangeRateProviderError(
                f"no recorded ECB answer for {currency} on {rate_date.isoformat()}; "
                f"re-record {RECORDED_ECB_RATES_PATH.name} from the live file"
            )
        return self._provider.lookup_eur_rate(currency, rate_date)

    def read_ahead(self, lookups: Iterable[tuple[str, date]]) -> None:
        """Read ahead what the recording can answer."""
        first, last = self._span
        self._provider.read_ahead((currency, day) for currency, day in lookups if first <= day <= last)


def recorded_ecb_rates() -> Mapping[tuple[str, date], str]:
    """Return every recorded cell as ``{(currency, date): quote}``, blanks left out."""
    lines = recorded_history_csv().splitlines()
    codes = lines[0].split(",")[1:-1]
    return {
        (code, date.fromisoformat(cells[0])): cell
        for cells in (line.split(",") for line in lines[1:])
        for code, cell in zip(codes, cells[1:-1], strict=True)
        if cell != "N/A"
    }


@cache
def recorded_ecb_rate_provider() -> RecordedEcbRateProvider:
    """Return one process-wide provider over the recording, like the live default."""
    return RecordedEcbRateProvider()


__all__ = [
    "RECORDED_ECB_RATES_PATH",
    "RECORDING_SCHEMA",
    "RecordedEcbRateProvider",
    "recorded_ecb_fetch",
    "recorded_ecb_rate_provider",
    "recorded_ecb_rates",
    "recorded_history_csv",
]
