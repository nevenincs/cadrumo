"""A text search validates only the stored rows that could hold the text, and keeps every row it would match.

The property half encodes generated documents every way a JSON writer may
(raw UTF-8, ASCII escapes, escaped solidus, every character escaped, a repeated
key) and asserts that the pre-match keeps every document holding a string the
ledger text filter would match. The repository half stores rows over real
encrypted storage and compares the narrowed read with the canonical text
filter applied to the whole window.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pydantic_core
import pytest
from pydantic import BaseModel

from .....application.ledger import actions_manual
from .....application.ledger.models import LedgerReviewQuery, ManualLedgerTransactionCommand
from .....application.ledger.review_projection import filter_ledger_review_rows
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.enums import TransactionDirection
from .....domain.transactions.models import Transaction
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import isolated_runtime_profile
from .. import transactions as transactions_module
from ..stored_row_text import stored_row_may_mention
from .ledger_action_persistence_support import BUCKET_ID, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

#: Characters that stress case folding, escaping and the multi-character folds.
_ALPHABET = (
    "abcxyzABCXYZ0123456789 .,-_/:"
    '"\\'
    "\n\t\r\b\f\x00\x01\x1f\x7f"
    "áéíóúÁÉÍÓÚñÑüÜçÇàÀ"
    "ßẞİ\u0131Ii\u03c3\u03c2ΣﬃﬁǅǄǆ"
    "\u0301\u0130\u2028\u2029\ufeff"
    "€😀\U0001d504"
)


def _escape_everything(text: str) -> str:
    """Encode ``text`` as a JSON string body with every character written as ``\\uXXXX``."""
    escaped: list[str] = []
    for character in text:
        code = ord(character)
        if code > 0xFFFF:
            code -= 0x10000
            escaped.extend((f"\\u{0xD800 + (code >> 10):04X}", f"\\u{0xDC00 + (code & 0x3FF):04x}"))
        else:
            escaped.append(f"\\u{code:04x}")
    return "".join(escaped)


def _encodings(fields: dict[str, str]) -> Iterator[bytes]:
    """Yield ``fields`` as a stored row's JSON every way a writer may encode it."""
    document = {"schema_version": 1, "payload": {"raw": dict(fields), "amount": "12.30"}}
    yield pydantic_core.to_json(document)
    yield json.dumps(document, ensure_ascii=False).encode("utf-8")
    yield json.dumps(document, ensure_ascii=True).encode("ascii")
    yield json.dumps(document, ensure_ascii=True).replace("/", "\\/").encode("ascii")
    members = ",".join(f'"{name}":"{_escape_everything(value)}"' for name, value in fields.items())
    yield ('{"schema_version":1,"payload":{"raw":{' + members + '},"amount":"12.30"}}').encode("ascii")
    # A repeated key: whichever value a decoder keeps, the test must still see it.
    first, *_ = fields
    repeated = json.dumps({first: "placeholder"}, ensure_ascii=False)[1:-1]
    rest = json.dumps(fields, ensure_ascii=False)[1:-1]
    yield ("{" + repeated + "," + rest + "}").encode("utf-8")


class _Draws:
    """Reproducible draws from a counter's SHA-256, so every run checks the same cases."""

    def __init__(self, seed: str) -> None:
        self._seed = seed
        self._count = 0

    def below(self, bound: int) -> int:
        """Return a draw in ``[0, bound)``."""
        self._count += 1
        digest = hashlib.sha256(f"{self._seed}:{self._count}".encode()).digest()
        return int.from_bytes(digest[:8], "big") % bound

    def between(self, low: int, high: int) -> int:
        """Return a draw in ``[low, high]``."""
        return low + self.below(high - low + 1)


def _text(draws: _Draws, *, longest: int) -> str:
    return "".join(_ALPHABET[draws.below(len(_ALPHABET))] for _ in range(draws.between(0, longest)))


def _needle_inside(draws: _Draws, value: str) -> str:
    """Return a slice of ``value`` with its letter case scrambled, as an operator might type it."""
    start = draws.between(0, len(value))
    piece = value[start : draws.between(start, len(value))]
    cases = (str.upper, str.lower, str.casefold, str)
    return "".join(cases[draws.below(len(cases))](character) for character in piece)


def test_the_pre_match_keeps_every_encoded_row_whose_searched_field_the_text_filter_matches() -> None:
    draws = _Draws("keeps")
    checked = 0
    for _ in range(3000):
        fields = {
            "description": _text(draws, longest=24),
            "counterparty": _text(draws, longest=12),
            "category_id": _text(draws, longest=8),
        }
        searched = tuple(fields.values())[draws.below(len(fields))]
        typed = _needle_inside(draws, searched)
        # The ledger filter's own predicate decides which needles must be kept.
        needle = typed.casefold()
        if not any(needle in value.casefold() for value in fields.values()):
            continue
        for payload in _encodings(fields):
            assert stored_row_may_mention(payload, needle), (fields, typed, payload)
            checked += 1
    assert checked > 10000


def test_the_pre_match_drops_an_unescaped_row_that_holds_the_text_nowhere() -> None:
    draws = _Draws("drops")
    for _ in range(500):
        fields = {"description": _text(draws, longest=24), "counterparty": _text(draws, longest=12)}
        needle = "zz-absent-qq"
        payload = pydantic_core.to_json({"payload": {"raw": fields}})
        assert needle not in payload.decode("utf-8").casefold()
        assert not stored_row_may_mention(payload, needle)
        assert not stored_row_may_mention(json.dumps({"payload": {"raw": fields}}).encode("ascii"), needle)


def test_the_pre_match_keeps_a_row_it_cannot_decode_so_validation_still_refuses_it() -> None:
    assert stored_row_may_mention(b"\xff\xfe not utf-8", "anything")
    assert stored_row_may_mention(b'{"broken": "\\', "anything")


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile:
        yield profile.repository


def _day(month: int, day: int) -> date:
    support = published_supported_filing_years()
    assert support is not None
    return date(support.horizon, month, day)


_DESCRIPTIONS = (
    ("alquiler", "Pago ALQUILER local", "Inmobiliaria Norte"),
    ("quoted", 'Recibo "Alquiler" C\\ Mayor', None),
    ("accented", "Cuota gestoría", "Asesoría Fiscal Ñandú"),
    ("folded", "STRASSE Lieferung", "Großhandel"),
    ("plain", "Compra material", "Ferretería Sur"),
    ("emoji", "Cena 😀 equipo", "Bar Σίσυφος"),
    ("newline", "Línea uno\nlínea dos", None),
)

_NEEDLES = (
    "alquiler",
    '"alquiler"',
    "c\\ mayor",
    "gestoría",
    "ñandú",
    "straße",
    "groß",
    "😀",
    "σίσυφοσ",
    "\nlínea",
    "fiscal ñ",
    "material",
    "nothing-here",
    "a",
)


def _stored_rows(operation: PinnedAuthorityOperation) -> tuple[Transaction, ...]:
    return tuple(
        actions_manual.transaction_from_command(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=_day(3, index + 1),
                amount=Decimal("10.00") + index,
                direction=TransactionDirection.OUTGOING,
                description=description,
                counterparty=counterparty,
                idempotency_key=f"text-{key}",
            ),
            occurred_at=datetime(_day(3, 1).year, 5, 1, 8, 0, tzinfo=UTC),
            operation=operation,
        )
        for index, (key, description, counterparty) in enumerate(_DESCRIPTIONS)
    )


def _counting_validations(monkeypatch: pytest.MonkeyPatch) -> Callable[[], int]:
    real = transactions_module.validate_authenticated_stored_transaction_json
    calls = 0

    def counted[ModelT: BaseModel](model: type[ModelT], payload: bytes, *, authority: GovernedFactSource) -> ModelT:
        nonlocal calls
        calls += 1
        return real(model, payload, authority=authority)

    monkeypatch.setattr(transactions_module, "validate_authenticated_stored_transaction_json", counted)
    return lambda: calls


def test_the_text_window_holds_every_row_the_text_filter_keeps_and_validates_no_other(
    secure_objects: SecureObjectRepository,
    authority_operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer, events = repositories(secure_objects)
    writer.insert_with_secure_object_writes(_stored_rows(authority_operation), (), operation=authority_operation)
    start, end = _day(3, 1), _day(3, 31)
    in_window = writer.partition_by_date_range(start, end, operation=authority_operation).in_window
    window = tuple(in_window.values())
    assert len(window) == len(_DESCRIPTIONS)

    for needle in _NEEDLES:
        expected = {
            row.transaction_id
            for row in filter_ledger_review_rows(
                rows=window,
                query=LedgerReviewQuery(bucket_id=BUCKET_ID, text=needle),
                catalogue=in_window,
                bucket_event_repository=events,
            )
        }
        reader, _ = repositories(secure_objects)
        validations = _counting_validations(monkeypatch)
        narrowed = reader.load_window_mentioning(start, end, needle, operation=authority_operation)
        kept = set(narrowed.transactions)
        assert expected <= kept, needle
        assert validations() == len(kept), needle
        filtered = {
            row.transaction_id
            for row in filter_ledger_review_rows(
                rows=tuple(narrowed.values()),
                query=LedgerReviewQuery(bucket_id=BUCKET_ID, text=needle),
                catalogue=narrowed,
                bucket_event_repository=events,
            )
        }
        assert filtered == expected, needle
        monkeypatch.undo()
    # The narrowing is real: a needle no row holds validates nothing.
    reader, _ = repositories(secure_objects)
    validations = _counting_validations(monkeypatch)
    assert not reader.load_window_mentioning(start, end, "nothing-here", operation=authority_operation).transactions
    assert validations() == 0
