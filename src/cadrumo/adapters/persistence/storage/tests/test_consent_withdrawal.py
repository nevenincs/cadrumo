"""Consent withdrawal reads a stored reading's transport honestly.

An unreadable stamp or an unrecorded transport is surfaced rather than taken
for an on-host read.
"""

from __future__ import annotations

import pytest

from .....application.ledger.consent_withdrawal import artefact_is_cloud_derived
from .....core.provenance_stamp import LOCAL_TRANSPORT_LABEL, provenance_stamp_transport

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_CLOUD_STAMP = "llm:openai-text-extract:gpt-4.1:rates-2026A-abcdef"
_LOCAL_STAMP = "llm:local-text-extract:qwen2.5:3b:rates-2026A-abcdef"


# ── Reading a provenance stamp ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("stamp", "expected"),
    [
        (_CLOUD_STAMP, "openai"),
        (_LOCAL_STAMP, LOCAL_TRANSPORT_LABEL),
        ("llm:local-vision:qwen2.5vl:3b:rates-x", LOCAL_TRANSPORT_LABEL),
        ("llm:gemini-vision:gemini-2.5-pro:rates-x", "gemini"),
        ("classified_by_manual", None),
        ("llm:noseparator:model", None),
        ("", None),
    ],
)
def test_the_transport_is_read_from_the_stamp_or_reported_unknown(stamp: str, expected: str | None) -> None:
    """An unreadable stamp yields ``None``, never an optimistic ``local``."""
    assert provenance_stamp_transport(stamp) == expected


def test_an_unreadable_stamp_is_surfaced_rather_than_assumed_clean() -> None:
    """The uncertain case fails toward SHOWING the operator the artefact.

    A withdrawal that silently omits an artefact tells the operator they are
    clean when they may not be, which is the one direction this surface must
    never fail in. The cost of the other direction is one extra document to
    look at.
    """
    assert artefact_is_cloud_derived(()) is True, "an unestablished transport must be surfaced"
    assert artefact_is_cloud_derived(("openai",)) is True
    assert artefact_is_cloud_derived((LOCAL_TRANSPORT_LABEL, "openai")) is True, (
        "any off-host field makes the document off-host"
    )
    assert artefact_is_cloud_derived((LOCAL_TRANSPORT_LABEL,)) is False
