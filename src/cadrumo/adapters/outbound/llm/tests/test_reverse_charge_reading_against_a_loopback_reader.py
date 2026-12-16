"""The reverse-charge classification pair, read end to end off real documents.

Two documents that differ in one printed line, read through the agent's
model-run port, answered by a recording stand-in for the agent service on a
lane that stays on this computer. **No model is loaded and no inference runs**
-- the reply is authored by the test, exactly as the service would return a
run's final text, and everything on this side of the port is production code:
the real client, the real router, the real grounding stage.

**Both fixtures are real documents rather than authored drafts.** The mention
and the repercutido line are printed on the page and come back through the
transcription, so the reply reports what its document actually says. A pair of
hand-built drafts would exercise the finding while proving nothing about
whether a document reaches it -- a recurring failure shape in this codebase,
where a guard is correct in logic and unreachable in wiring because its tests
supplied the derived value directly.

**Why reverse charge specifically.** A domestic reverse charge prints no cuota
and *obliges the recipient to self-assess* output IVA, so mis-honouring it
OVER-declares rather than under-declares. That is the direction none of this
apparatus watches, and it is why the category is deliberately excluded from the
establishment-premise relief set while the two relieving categories are in it.
The exclusion is asserted here rather than left as a comment.

**The contradiction case asserts the OUTCOME, not a category.** The legend axis
withholds the category precisely on a contradiction, and its only production
consumer reads the outcome and never the derived value -- deliberately, so a
caller cannot use the value while ignoring the conflict. Asserting a category
there would assert something no consumer reads.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

import pytest

from cadrumo.adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile
from cadrumo.application.ledger import invoice_draft_extraction as invoice_draft_extraction_module
from cadrumo.application.ledger.evidence_input import EvidenceInput
from cadrumo.application.ledger.evidence_textlayer import transcribe_text_layer
from cadrumo.application.ledger.evidence_textlayer_ports import EvidenceTextLayerPorts
from cadrumo.application.ledger.invoice_extraction_authority import (
    default_invoice_extraction_period,
)
from cadrumo.application.ledger.regime_contradiction import (
    draft_prints_a_repercutido_line,
    regime_contradiction_finding,
)
from cadrumo.core.config import load_settings
from cadrumo.core.document_shape import DocumentShape
from cadrumo.core.draft_discrepancy import DraftDiscrepancyKind
from cadrumo.core.field_origin import FieldOrigin
from cadrumo.domain.calculations.registry.authority import (
    PinnedAuthorityOperation,
    bundled_indexed_authority,
)
from cadrumo.domain.calculations.registry.iva_category_catalogue import (
    registry_category_projection,
    require_iva_category,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.iva.legend_derivation import LegendDerivationOutcome, derive_category_from_regime_legend
from cadrumo.domain.iva.regime_legend import RegimeLegend, resolve_regime_legends

from .model_run_support import ON_HOST_LANE, serving_agent
from .text_layer_reader_support import text_layer_reader_ports

_ON_DATE = date(filing_year_envelope().horizon, 6, 15)


def _text_layer_ports_for_pages(pages: tuple[str, ...]) -> EvidenceTextLayerPorts:
    """Bind deterministic page text locally for this outbound reader integration."""

    def extract_pages_text(data: bytes) -> tuple[str, ...]:
        del data
        return pages

    return EvidenceTextLayerPorts(extract_pages_text=extract_pages_text)


pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


@pytest.fixture
def registry_legends() -> tuple[RegimeLegend, ...]:
    """Resolve the registry vocabulary on one pinned authority lease."""
    period = default_invoice_extraction_period()
    with bundled_indexed_authority().operation() as operation:
        return resolve_regime_legends(operation=operation, effective_date=period.end_date)


_CORPUS = Path(__file__).resolve().parents[4] / "application" / "ledger" / "tests" / "_evidence_corpus"
#: Prints the art. 84.Uno.2 mention and charges no output IVA -- the lawful
#: presentation of a domestic reverse charge.
_LAWFUL = _CORPUS / "es_reverse_charge_legend_no_repercutido.pdf"
#: The same invoice contradicting itself: the mention beside a 21 % line.
_CONTRADICTORY = _CORPUS / "es_reverse_charge_legend_beside_repercutido.pdf"

#: The mention as both documents print it, copied from the page rather than
#: composed here, so the legend table is matched against real printed text.
_PRINTED_MENTION = "Inversión del sujeto pasivo (art. 84.Uno.2º LIVA)"
_TEXT_LAYER_PORTS = _text_layer_ports_for_pages((_PRINTED_MENTION,))


_BASE_REPLY: dict[str, str | None] = {
    "supplier_tax_id": "B1234567X",
    "invoice_number": "RC-2026-0001",
    "invoice_date": "2026-06-11",
    "taxable_base": "766,30",
    "regime_legend": _PRINTED_MENTION,
    "currency": "EUR",
}

#: What the lawful document says: the mention, and no tax charged.
_LAWFUL_REPLY = _BASE_REPLY | {"iva_rate": "0", "iva_amount": "0", "grand_total": "766,30"}

#: What the contradictory document says: the same mention, and 21 % charged.
_CONTRADICTORY_REPLY = _BASE_REPLY | {
    "iva_rate": "21",
    "iva_amount": "160,92",
    "grand_total": "927,22",
}

#: A retención withheld on the lawful document, to prove the two response slots
#: survive the wire and the grounding stage rather than being dropped between
#: the reader's reply and the draft.
_RETENCION_REPLY = _LAWFUL_REPLY | {
    "retencion_rate": "15",
    "retencion_amount": "114,95",
    "grand_total": "651,35",
}


class _Script:
    """The reply the agent stand-in returns for the next run."""

    reply: ClassVar[str] = ""


@pytest.fixture
def serve(secure_object_test_profile: TestRuntimeProfile) -> Iterator[object]:
    """Bind the agent stand-in on an on-host lane; yield a callable taking the reply.

    Depends on ``secure_object_test_profile`` for the real bucket runtime, because the
    reading path writes run record through the profile-bound encrypted
    repository. Taking the shared fixture keeps this a real storage runtime
    rather than disabling the run-record write to make the test pass.
    """
    with serving_agent(lane=ON_HOST_LANE, answer=lambda _body: _Script.reply):

        def read(document: Path, reply: dict[str, str | None]):
            _Script.reply = json.dumps(reply)
            payload = document.read_bytes()
            evidence = EvidenceInput(
                mime_type="application/pdf",
                document_shape=DocumentShape.PDF_TEXT_LAYER,
                data=payload,
                content_sha256=hashlib.sha256(payload).hexdigest(),
                attachment_id="c" * 64,
            )
            return invoice_draft_extraction_module.read_transcription_semantically(
                evidence,
                transcribe_text_layer(evidence, text_layer_ports=_TEXT_LAYER_PORTS),
                settings=load_settings(),
                authority_period=default_invoice_extraction_period(),
                operation=operation,
                legends=legends,
                ports=text_layer_reader_ports(evidence, text_layer_ports=_TEXT_LAYER_PORTS, operation=operation),
            )

        with bundled_indexed_authority().operation() as operation:
            legends = resolve_regime_legends(
                operation=operation,
                effective_date=default_invoice_extraction_period().end_date,
            )
            yield read


def test_both_documents_print_the_mention_the_legend_table_matches(
    registry_legends: tuple[RegimeLegend, ...],
) -> None:
    """The premise both cases rest on, taken from the pages rather than assumed.

    If the printed wording drifted from what the legend table matches, every
    assertion below would still pass -- the derivation would simply return
    ABSENT and no contradiction could ever fire -- so the pair would go quiet in
    the direction it exists to catch.
    """
    for document in (_LAWFUL, _CONTRADICTORY):
        text = transcribe_text_layer(
            EvidenceInput(
                mime_type="application/pdf",
                document_shape=DocumentShape.PDF_TEXT_LAYER,
                data=document.read_bytes(),
                content_sha256=hashlib.sha256(document.read_bytes()).hexdigest(),
                attachment_id="c" * 64,
            ),
            text_layer_ports=_TEXT_LAYER_PORTS,
        ).text
        assert _PRINTED_MENTION in text, f"{document.name} no longer prints the mention this pair reads"

    derivation = derive_category_from_regime_legend(
        printed_legend=_PRINTED_MENTION,
        has_repercutido_line=False,
        legends=registry_legends,
    )
    assert derivation.outcome is LegendDerivationOutcome.DERIVED, (
        "the legend table no longer matches the phrase these documents print"
    )


def test_a_mention_with_no_repercutido_line_derives_the_reverse_charge(
    serve, registry_legends, operation: PinnedAuthorityOperation
) -> None:
    """The lawful presentation: the mention stands, no tax is charged, the category derives."""
    draft = serve(_LAWFUL, _LAWFUL_REPLY)

    assert draft.regime_legend == _PRINTED_MENTION
    assert not draft_prints_a_repercutido_line(draft), (
        "a zero rate and a zero cuota are the ordinary presentation of a reverse charge and must "
        "not read as tax charged, or the finding fires on the very documents it exists to respect"
    )
    derivation = derive_category_from_regime_legend(
        printed_legend=draft.regime_legend,
        has_repercutido_line=draft_prints_a_repercutido_line(draft),
        legends=registry_legends,
    )
    assert derivation.outcome is LegendDerivationOutcome.DERIVED
    assert derivation.category == require_iva_category(
        "domestic_reverse_charge", effective_date=_ON_DATE, authority=operation
    )
    assert regime_contradiction_finding(draft, legends=registry_legends) is None


def test_the_reverse_charge_is_not_relieved_on_an_establishment_premise(operation: PinnedAuthorityOperation) -> None:
    """The doctrinal distinction, asserted rather than left incidental.

    A reverse charge carries no cuota, which makes it look like the relieving
    categories, and it is deliberately NOT in the relief set: it obliges the
    recipient to self-assess output IVA, so mis-honouring it OVER-declares.
    The relief set exists for the under-declaring direction, where honouring a
    claim for a party nobody could place relieves a supply that was not
    relieved. Admitting reverse charge would withhold a treatment on a premise
    that does not apply to it.
    """
    relief_categories = registry_category_projection(
        "relief_on_establishment_premise", effective_date=_ON_DATE, authority=operation
    )
    assert (
        require_iva_category("domestic_reverse_charge", effective_date=_ON_DATE, authority=operation)
        not in relief_categories
    )
    # The membership assertion alone would pass against an empty set, which is
    # the shape that proves nothing about the distinction being drawn.
    assert {
        require_iva_category("intra_community_supply", effective_date=_ON_DATE, authority=operation),
        require_iva_category("export_third_country_zero_rated", effective_date=_ON_DATE, authority=operation),
    } == relief_categories


def test_a_mention_beside_a_repercutido_line_raises_a_blocking_finding(serve, registry_legends) -> None:
    """The contradiction: the document cannot be right on both halves.

    Asserted on the outcome and the finding, never on a category -- the axis
    withholds the category here, and its only production consumer reads the
    outcome, so a category assertion would pin a value nothing reads.
    """
    draft = serve(_CONTRADICTORY, _CONTRADICTORY_REPLY)

    assert draft.regime_legend == _PRINTED_MENTION
    assert draft_prints_a_repercutido_line(draft)
    derivation = derive_category_from_regime_legend(
        printed_legend=draft.regime_legend,
        has_repercutido_line=draft_prints_a_repercutido_line(draft),
        legends=registry_legends,
    )
    assert derivation.outcome is LegendDerivationOutcome.CONTRADICTED
    assert derivation.category is None, "the category must be withheld, not guessed, on a contradiction"

    finding = regime_contradiction_finding(draft, legends=registry_legends)
    assert finding is not None
    assert finding.kind is DraftDiscrepancyKind.REGIME_CONTRADICTED
    # The field names the mention rather than the category, because the category
    # was never established and would send an operator to a value that does not
    # exist. The mention is the half they can look at on the page.
    assert finding.field == "regime_legend"


def test_the_retencion_slots_survive_the_wire_to_the_draft(serve) -> None:
    """The regression: both response slots reach the draft as grounded figures.

    A withheld retención is money the payer owes AEAT rather than the supplier.
    Losing either slot between the reader's reply and the draft leaves the
    record stating a payment that was never made in full, and nothing downstream
    can recover the figure once it is gone.
    """
    draft = serve(_LAWFUL, _RETENCION_REPLY)

    assert draft.retencion_rate == Decimal("15")
    assert draft.retencion_amount == Decimal("114.95")

    # Provenance must survive with them. A figure that reached the draft with no
    # provenance entry is not recoverable as evidence later, and the two slots
    # are the ones most easily dropped: nothing downstream recomputes them.
    entries = {entry.field: entry for entry in draft.provenance}
    for field in ("retencion_rate", "retencion_amount"):
        assert field in entries, f"{field} reached the draft carrying no provenance entry"
        assert entries[field].origin is FieldOrigin.TEXT_LAYER
