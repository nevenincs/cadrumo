"""The profile signing keypair holds its minting instant to the UTC contract.

Secure-object persistence and race behavior are covered by the outward adapter
test cluster.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..review_package_signing import ReviewPackageSigningKeypair

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon


@pytest.mark.parametrize(
    "instant",
    [
        datetime(_YEAR, 5, 3, 12, 0),  # naive: the shape under test
        datetime(_YEAR, 5, 3, 12, 0, tzinfo=timezone(timedelta(hours=1))),
    ],
)
def test_signing_keypair_refuses_a_non_utc_created_at(instant: datetime) -> None:
    """A key's minting instant is held to the UTC contract the report signature uses."""
    with pytest.raises(ValidationError):
        ReviewPackageSigningKeypair(
            bucket_id="bucket",
            private_key_hex="a" * 64,
            public_key_hex="b" * 64,
            created_at=instant,
        )


def test_signing_keypair_accepts_a_utc_created_at() -> None:
    """Positive control: the UTC shape the mint path produces is still accepted."""
    minted_at = datetime(_YEAR, 5, 3, 12, 0, tzinfo=UTC)

    keypair = ReviewPackageSigningKeypair(
        bucket_id="bucket",
        private_key_hex="a" * 64,
        public_key_hex="b" * 64,
        created_at=minted_at,
    )

    assert keypair.created_at == minted_at
