"""Tests for transaction-id prefix resolution and display-id width."""

from __future__ import annotations

import pytest

from ....core.external_constants import SUPPORTED_OUTPUT_LANGUAGES
from ....core.i18n.render import tr
from ....domain.transactions.errors import TransactionIdPrefixError
from ..id_resolution import (
    MINIMUM_DISPLAY_ID_WIDTH,
    compute_display_id_width,
    resolve_transaction_id,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


_ID_A = "a" * 64
_ID_B = "b" * 64
_ID_AA = "a" + "0" * 63
_ID_AB = "a" + "1" * 63


def test_display_id_width_floors_at_minimum_for_empty_bucket() -> None:
    assert compute_display_id_width([]) == MINIMUM_DISPLAY_ID_WIDTH


def test_display_id_width_floors_at_minimum_for_well_separated_ids() -> None:
    assert compute_display_id_width([_ID_A, _ID_B]) == MINIMUM_DISPLAY_ID_WIDTH


def test_display_id_width_grows_when_minimum_collides() -> None:
    # _ID_A and _ID_AA share the first character "a"; their first 8 chars
    # are "aaaaaaaa" and "a0000000". They diverge at character 2 (index 1),
    # so width must be at least 2 to keep them unique. Since
    # MINIMUM_DISPLAY_ID_WIDTH=8 already separates them, width stays at 8.
    assert compute_display_id_width([_ID_A, _ID_AA]) == MINIMUM_DISPLAY_ID_WIDTH


def test_display_id_width_grows_when_ids_share_long_prefix() -> None:
    shared = "c" * 12
    a = shared + "1" * 52
    b = shared + "2" * 52
    # First 12 chars collide; first 13 diverge. With floor of 8 the
    # computed width must rise to 13.
    assert compute_display_id_width([a, b]) == 13


def test_resolve_full_id_passes_through() -> None:
    assert resolve_transaction_id(_ID_A, [_ID_A, _ID_B]) == _ID_A


def test_resolve_unique_prefix_resolves() -> None:
    assert resolve_transaction_id("a", [_ID_A, _ID_B]) == _ID_A


def test_resolve_ambiguous_prefix_refuses_with_collisions_listed() -> None:
    with pytest.raises(TransactionIdPrefixError) as exc_info:
        resolve_transaction_id("a", [_ID_A, _ID_AA, _ID_AB])
    # The refusal now carries a typed translated_message key + context (not a raw
    # args[0] string); assert the locale-independent identity and interpolation data.
    err = exc_info.value
    assert err.translated_message == "application.ledger.errors.transaction_id_prefix_ambiguous"
    assert err.context is not None
    assert err.context["count"] == 3
    matches_text = err.context["matches"]
    assert isinstance(matches_text, str)
    assert _ID_A in matches_text
    assert _ID_AA in matches_text
    assert _ID_AB in matches_text


def test_resolve_no_match_refuses() -> None:
    with pytest.raises(TransactionIdPrefixError) as exc_info:
        resolve_transaction_id("deadbeef", [_ID_A, _ID_B])
    assert exc_info.value.translated_message == "application.ledger.errors.transaction_id_prefix_no_match"


def test_resolve_empty_prefix_refuses() -> None:
    with pytest.raises(TransactionIdPrefixError) as exc_info:
        resolve_transaction_id("", [_ID_A])
    # This raise site historically carried a bare positional message with no
    # translated_message, so resolve_error_message fell through to the raw
    # English args[0] on every locale. Pin the fix: a real translation key.
    assert exc_info.value.translated_message == "application.ledger.errors.transaction_id_prefix_empty"


def test_resolve_non_hex_prefix_refuses() -> None:
    with pytest.raises(TransactionIdPrefixError) as exc_info:
        resolve_transaction_id("xyz", [_ID_A])
    assert exc_info.value.translated_message == "application.ledger.errors.transaction_id_prefix_non_hex"


def test_resolve_too_long_prefix_refuses() -> None:
    with pytest.raises(TransactionIdPrefixError) as exc_info:
        resolve_transaction_id("a" * 65, [_ID_A])
    assert exc_info.value.translated_message == "application.ledger.errors.transaction_id_prefix_too_long"


def test_resolve_prefix_is_case_insensitive_on_input() -> None:
    assert resolve_transaction_id(_ID_A.upper(), [_ID_A]) == _ID_A


@pytest.mark.parametrize("locale", SUPPORTED_OUTPUT_LANGUAGES)
def test_empty_prefix_translated_key_renders_per_locale(locale: str) -> None:
    """The empty-prefix condition renders real, non-key-fallback text everywhere.

    This is the one raise site that used to carry no ``translated_message`` at
    all, so ``resolve_error_message`` fell back to the raw English
    ``args[0]`` on every non-English locale regardless of which language the
    operator configured. Pin the fix directly against ``tr()`` per locale.
    """
    with pytest.raises(TransactionIdPrefixError) as exc_info:
        resolve_transaction_id("", [_ID_A])
    key = exc_info.value.translated_message
    assert key is not None
    rendered = tr(key, locale=locale)
    assert rendered, f"locale={locale!r}: got empty string"
    assert rendered != key, f"locale={locale!r}: tr() returned the key itself, indicating a missing catalogue entry"


def test_five_prefix_conditions_render_distinct_text() -> None:
    """Every distinct invariant violation must still read as distinct English text.

    Guards against a future edit collapsing two conditions onto the same
    translation key, which would read to the operator as one condition
    changing meaning rather than two conditions becoming indistinguishable.
    """

    def _rendered(prefix: str, ids: list[str]) -> str:
        with pytest.raises(TransactionIdPrefixError) as exc_info:
            resolve_transaction_id(prefix, ids)
        key = exc_info.value.translated_message
        assert key is not None
        interpolation = dict(exc_info.value.context or {})
        return tr(key, **interpolation)

    rendered_by_condition = {
        "empty": _rendered("", [_ID_A]),
        "non_hex": _rendered("xyz", [_ID_A]),
        "too_long": _rendered("a" * 65, [_ID_A]),
        "no_match": _rendered("deadbeef", [_ID_A, _ID_B]),
        "ambiguous": _rendered("a", [_ID_A, _ID_AA, _ID_AB]),
    }
    assert len(set(rendered_by_condition.values())) == len(rendered_by_condition), (
        f"two or more conditions rendered identical text: {rendered_by_condition}"
    )
