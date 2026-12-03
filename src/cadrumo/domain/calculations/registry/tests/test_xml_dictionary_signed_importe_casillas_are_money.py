"""A box the official XML dictionary declares a signed importe is typed money in the registry.

The AEAT dictionary of every XML-filed modelo (the 100) gives each row a type
code. ``N102`` is the signed ten-digit amount with two decimals, which the
modelo's XSD declares as ``tipo_ImpNegativo``: an importe that may be negative,
such as the cuota diferencial [0610], the result of the declaration [0670] and
the result to pay or refund [0700]. A box typed otherwise loses its euros on
every surface that formats by type, the saved workbook first.
"""

from __future__ import annotations

import pytest

from .....core.export_layout_format import ExportLayoutFormat
from .....core.resources.bundled_data import resolve_corpus_binary
from ..export_xml_dictionary import xml_dictionary_entries
from .published_authority import published_revision_definitions, published_source_reference

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

#: The dictionary type code of a signed importe with two decimals (``tipo_ImpNegativo`` in the XSD).
_SIGNED_IMPORTE = "N102"


def test_every_signed_importe_row_reads_a_money_box() -> None:
    checked: set[tuple[str, str]] = set()
    wrong: list[tuple[str, str, str, str]] = []
    for modelo in published_revision_definitions():
        for revision in modelo.revisions.values():
            casillas = {str(casilla.id): casilla for casilla in revision.casillas}
            for layout in revision.export_layouts:
                if layout.format is not ExportLayoutFormat.XML_DICTIONARY:
                    continue
                assert layout.dictionary_source_ref is not None
                source = published_source_reference(str(layout.dictionary_source_ref))
                path = resolve_corpus_binary(*source.corpus_path.split("/"))
                assert path is not None, source.corpus_path
                entries = xml_dictionary_entries(
                    layout,
                    sources={str(source.id): source},
                    source_payloads={str(source.id): path.read_bytes()},
                    casillas=revision.casillas,
                )
                for entry in entries:
                    if entry.data_type.upper() != _SIGNED_IMPORTE or entry.casilla_id is None:
                        continue
                    casilla = casillas.get(str(entry.casilla_id))
                    if casilla is None:
                        continue
                    checked.add((str(modelo.id), str(revision.id)))
                    if str(casilla.data_type) != "money":
                        wrong.append((str(modelo.id), str(revision.id), str(casilla.id), str(casilla.data_type)))
    assert checked, "no XML dictionary declares a signed importe"
    assert not wrong, wrong
