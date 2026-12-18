"""The bundled corpus answers a search for the simplified amortisation table with the Orden that approves it."""

from __future__ import annotations

from pathlib import Path

import pytest

from ..lexical_index import build_lexical_index, iter_corpus_chunks, search_lexical

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_ORDEN_REF = "corpus/normatives/html/orden-1998-03-27.html"


def test_the_simplified_table_search_ranks_the_orden_first(tmp_path: Path) -> None:
    database = tmp_path / "corpus.sqlite3"
    build_lexical_index(database, iter_corpus_chunks())

    hits = search_lexical(database, "tabla de amortización simplificada estimación directa", limit=5)

    assert hits
    assert hits[0].corpus_ref == _ORDEN_REF
    table = next(hit for hit in hits if hit.corpus_ref == _ORDEN_REF)
    assert "Equipos para tratamiento de la información y sistemas y programas informáticos" in table.text
