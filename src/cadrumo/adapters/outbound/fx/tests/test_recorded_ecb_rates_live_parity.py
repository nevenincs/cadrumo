"""The recorded ECB rates still match what the live reference-rate history file publishes.

Lane suites convert currency against the recording, so a recording that has
drifted from the published file would make them assert stale euro figures. The
live history file is read once and every recorded cell compared with it, as the
provider reads them; every day the file publishes a recorded currency inside the
recorded dates must be recorded too.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from .....tests.live_gate import requires_live_enabled
from ..ecb_provider import ECB_HISTORY_URL, https_fetch, parse_reference_rate_history
from .recorded_ecb_rates import recorded_ecb_rates

pytestmark = [pytest.mark.aeat_live, pytest.mark.hex_outbound_adapter]


def test_every_recorded_cell_matches_the_live_history_file() -> None:
    requires_live_enabled()
    recorded = {key: Decimal(quote) for key, quote in recorded_ecb_rates().items()}
    assert recorded, "the recording is empty"
    payload = https_fetch(ECB_HISTORY_URL)
    assert payload is not None, "the ECB no longer publishes its reference-rate history file"
    live = parse_reference_rate_history(payload)
    currencies = {currency for currency, _ in recorded}
    assert currencies <= live.currencies, f"the live file lacks {sorted(currencies - live.currencies)}"

    first = min(day for _, day in recorded)
    days = [first + timedelta(days=offset) for offset in range((max(day for _, day in recorded) - first).days + 1)]
    drifted = [
        (currency, day)
        for currency in sorted(currencies)
        for day in days
        if live.latest_in_window(currency, day, day)
        != (None if (currency, day) not in recorded else (day, recorded[(currency, day)]))
    ]

    assert not drifted, f"{len(drifted)} recorded ECB cells no longer match the live file: {drifted[:3]}"
