"""A conservative text test on a stored row's authenticated JSON, run before the row is validated.

A text search keeps the rows whose description, counterparty or spending
category holds the searched text, compared with :meth:`str.casefold`. Validating
every row of a period only to discard most of them was the cost of the search,
so the read first asks whether a row's JSON could hold the text at all and
validates only those rows; the search itself then runs on the validated rows.

The test may keep a row the search discards, never the reverse. Case folding
maps each character on its own and folds no character into a quote, a
backslash or a control character, so text inside any JSON string survives
folding the whole document. Escapes are resolved before the test, by decoding
the document with every object member kept (a repeated key keeps both values)
and encoding it again without ASCII escapes.
"""

from __future__ import annotations

import json


def _members(pairs: list[tuple[str, object]]) -> list[tuple[str, object]]:
    """Keep every member of a decoded object, a repeated key included."""
    return pairs


def stored_row_may_mention(payload: bytes, needle: str) -> bool:
    """Return whether any string in the stored JSON ``payload`` could contain ``needle`` once case-folded.

    ``needle`` is the searched text already case-folded. A payload that does
    not decode is kept, so validation refuses it as it would without the test.
    """
    if b"\\" not in payload:
        try:
            return needle in payload.decode("utf-8").casefold()
        except UnicodeDecodeError:
            return True
    try:
        document = json.loads(payload, object_pairs_hook=_members)
    except ValueError:
        return True
    return json.dumps(needle, ensure_ascii=False)[1:-1] in json.dumps(document, ensure_ascii=False).casefold()


__all__ = ["stored_row_may_mention"]
