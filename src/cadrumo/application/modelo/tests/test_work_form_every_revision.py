"""Every revision a filer can open builds its editor form from its published layout.

The revisions are discovered in process from the pinned authority: every modelo
is asked, for every supported filing year and every accepted period code, which
revision governs that context, so the set is exactly the revisions the
workbench can open. Revisions only reachable outside the support envelope are
historical editions no filer can select and are not part of this population.

For each one the form must build without a layout refusal, from the generated
layout rather than the inspection-only fallback, and account for every casilla
of the revision, with repetitions limited to declared aliases: shown on a page, kept as a working figure, or
listed among the declaration's other boxes. No field is ever labelled with its own
identifier: a box the form gives no name says so in words.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

import pytest

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import lookup_translation
from ....core.period import Period, accepted_filing_period_codes
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.errors import EjercicioOrdenNotYetPublishedError, NoRevisionForPeriodError
from ....domain.calculations.registry.modelo_localization import binding_locale_key
from ....domain.modelos.codes import ModeloCode
from ..work_form import build_modelo_work_form
from ..work_form_field_vocabulary import (
    ModeloFormBindingAddressV1,
    ModeloFormEditability,
    ModeloFormOrigin,
    ModeloFormTextDisclosure,
    address_key,
)
from ..work_form_models import (
    ModeloFormLayoutProvenance,
    ModeloFormRepeatingBlock,
    ModeloWorkForm,
)
from ..work_form_service import modelo_form_snapshot
from .work_form_fixture import uncalculated_review

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]


def _reachable_contexts(operation: PinnedAuthorityOperation) -> dict[tuple[str, str], tuple[int, str]]:
    """One filing context per revision the support envelope reaches.

    A context a modelo does not file in, or whose year's orden is not yet
    published, has no revision; any other refusal is a defect and propagates.
    """
    contexts: dict[tuple[str, str], tuple[int, str]] = {}
    for modelo in operation.modelo_ids():
        for year in operation.supported_filing_years().years:
            for code in accepted_filing_period_codes():
                try:
                    revision = operation.revision_for_context(modelo, filing_year=year, period=code)
                except (NoRevisionForPeriodError, EjercicioOrdenNotYetPublishedError):
                    continue
                contexts.setdefault((modelo, str(revision.id)), (year, code))
    return contexts


def _form(operation: PinnedAuthorityOperation, modelo: str, year: int, code: str) -> tuple[ModeloWorkForm, set[str]]:
    period = Period.from_year_and_code(year, code)
    snapshot = modelo_form_snapshot(
        operation,
        ModeloCode(modelo),
        year,
        period,
        str(operation.revision_for_context(modelo, filing_year=year, period=period.registry_token).id),
    )
    review = uncalculated_review(snapshot, operation, modelo=modelo, filing_year=year, period=period)
    form = build_modelo_work_form(
        review=review,
        snapshot=snapshot,
        layout=operation.form_layout(modelo, snapshot.revision.id),
        revision=None,
        permitted_surface=None,
        entered_casilla_ids=frozenset(),
        overridden_binding_ids=frozenset(),
        language=OutputLanguage.ES,
    )
    return form, {str(casilla.id) for casilla in snapshot.revision.casillas}


def _shown_casillas(form: ModeloWorkForm) -> list[str]:
    """Every casilla a form accounts for: fields, repeating-group columns, working figures and other boxes."""
    shown = [key[1] for key in (address_key(field.address) for field in form.fields()) if key[0] == "casilla"]
    # A repeating group may open the rows behind a box the form already shows as their total.
    fields = set(shown)
    for page in form.pages:
        for section in page.sections:
            for block in section.blocks:
                if isinstance(block, ModeloFormRepeatingBlock):
                    shown.extend(
                        casilla for casilla in block.column_casilla_ids if casilla is not None and casilla not in fields
                    )
    return shown


def test_every_reachable_revision_builds_its_form_and_accounts_for_every_casilla(
    operation: PinnedAuthorityOperation,
) -> None:
    contexts = _reachable_contexts(operation)
    assert contexts, "the support envelope reaches no revision, so this proves nothing"

    failures: list[str] = []
    for (modelo, revision_id), (year, code) in sorted(contexts.items()):
        form, declared = _form(operation, modelo, year, code)
        if form.layout_provenance is ModeloFormLayoutProvenance.INSPECTION_ONLY:
            failures.append(f"{modelo}/{revision_id}: no usable layout ({form.inspection_reason})")
            continue
        shown = Counter(_shown_casillas(form))
        layout = operation.form_layout(modelo, revision_id)
        assert layout is not None
        expected = Counter({casilla: 1 for casilla in declared})
        for placement in layout.placements:
            expected[str(placement.casilla_id)] += len(placement.aliases)
        differing = {
            casilla: (shown[casilla], expected[casilla])
            for casilla in shown.keys() | expected.keys()
            if not 1 <= shown[casilla] <= expected[casilla]
        }
        if differing:
            failures.append(
                f"{modelo}/{revision_id}: actual/maximum counts {differing}, missing {sorted(declared - set(shown))[:5]}, "
                f"invented {sorted(set(shown) - declared)[:5]}"
            )
    assert not failures, "\n".join(failures)


def test_a_box_the_design_fixes_is_shown_fixed_and_never_invents_its_figure(
    operation: PinnedAuthorityOperation,
) -> None:
    """Modelo 303's rate boxes are printed by the design, so they are shown, fixed, and never offered.

    The published registry declares the literal's two decimal places, so box
    02 shows the official 4% rather than the literal's raw digits or an engine
    figure. A zero placeholder still claims no printed rate.
    """
    form, _declared = _form(operation, "303", 2026, "1T")
    rate = next(field for field in form.fields() if address_key(field.address) == ("casilla", "02"))

    assert rate.editability is ModeloFormEditability.DESIGN_CONSTANT
    assert rate.origin is ModeloFormOrigin.INFORMATIONAL
    assert rate.value == Decimal("4.00")
    assert rate.printed_rate is not None and rate.printed_rate.ratio == Decimal("0.04")
    placeholder = next(field for field in form.fields() if address_key(field.address) == ("casilla", "151"))
    assert placeholder.editability is ModeloFormEditability.DESIGN_CONSTANT
    assert placeholder.printed_rate is None


def test_no_field_of_any_reachable_revision_is_labelled_with_its_identifier(
    operation: PinnedAuthorityOperation,
) -> None:
    """A value the form gives no name reads as unnamed, in words, and keeps its identifier in its address."""
    labelled_by_id: list[str] = []
    for (modelo, revision_id), (year, code) in sorted(_reachable_contexts(operation).items()):
        form, _declared = _form(operation, modelo, year, code)
        for field in (*form.fields(), *form.working_figures, *form.other_boxes):
            identifier = address_key(field.address)[1]
            if field.label.text == identifier or field.label.disclosure is ModeloFormTextDisclosure.TECHNICAL:
                labelled_by_id.append(f"{modelo}/{revision_id}: {identifier}")
            if field.label.disclosure is ModeloFormTextDisclosure.UNNAMED:
                assert field.label.text == "Casilla sin nombre", identifier

    assert not labelled_by_id, "\n".join(labelled_by_id[:20])
    # The synthetic unproven binding in test_work_form_binding_labels exercises
    # UNNAMED even when every currently published manual input has a label.


def test_modelo_390s_named_first_page_inputs_keep_their_identifier_and_their_kind(
    operation: PinnedAuthorityOperation,
) -> None:
    form, _declared = _form(operation, "390", 2025, "0A")
    flag = next(
        field
        for field in form.fields()
        if field.address
        == ModeloFormBindingAddressV1(binding_id="modelo-390.page_1.sujeto-pasivo-registro-de-devolucion-mensual")
    )

    assert flag.label.disclosure is ModeloFormTextDisclosure.LOCALIZED
    assert isinstance(flag.address, ModeloFormBindingAddressV1)
    assert flag.label.text == lookup_translation(
        binding_locale_key("390", str(flag.address.binding_id), "label"), locale="es"
    )
    assert flag.data_type == "text", "the registry declares this input free text, and the form says the same"


def test_every_reachable_revision_shows_only_unpositioned_casillas_among_its_other_boxes_in_number_order(
    operation: PinnedAuthorityOperation,
) -> None:
    """Across the support envelope, a box the design positions or does not print never lands among the other boxes.

    The modelo 131 module inputs sit on the record design's activity record or, where an edition's design has no
    such record, among the figures the form does not print; the modelo 100 support inputs the design has no field
    for are figures the form does not print. Every other box kept apart is one the layout positions nowhere.
    """
    contexts = _reachable_contexts(operation)
    assert contexts, "the support envelope reaches no revision, so this proves nothing"

    misplaced: dict[str, list[str]] = {}
    for (modelo, revision_id), (year, code) in sorted(contexts.items()):
        form, _ = _form(operation, modelo, year, code)
        if form.layout_provenance is ModeloFormLayoutProvenance.INSPECTION_ONLY:
            continue
        layout = operation.form_layout(modelo, revision_id)
        assert layout is not None
        unpositioned = {str(p.casilla_id) for p in layout.placements if p.kind.value == "unplaced"}
        kept = [key[1] for key in (address_key(field.address) for field in form.other_boxes)]
        if set(kept) != unpositioned:
            misplaced[f"{modelo}/{revision_id}"] = sorted(set(kept) ^ unpositioned)
        numbered = [int(box) for box in kept if box.isdigit()]
        assert numbered == sorted(numbered), f"{modelo}/{revision_id}: other boxes out of number order"
        if modelo == "131":
            assert kept == [], f"131/{revision_id}: {kept}"
        if modelo == "100":
            assert set(kept) <= {"AJ"}, f"100/{revision_id}: {kept}"
    assert misplaced == {}


def test_every_reachable_345_revision_heads_its_pages_and_sections_in_words(
    operation: PinnedAuthorityOperation,
) -> None:
    """The Modelo 345 pages and their sections are headed by the record design's names, never by a layout id.

    The AEAT record design ("Modelo 345. Diseños de registro") has a "registro de
    tipo 1: registro del declarante" and a "registro de tipo 2: registro de
    declarados"; a form whose edition cannot be filled in yet still shows both by name.
    """
    contexts = {key: value for key, value in _reachable_contexts(operation).items() if key[0] == "345"}
    assert contexts, "the support envelope reaches no Modelo 345 revision, so this proves nothing"

    technical: list[str] = []
    for (modelo, revision_id), (year, code) in sorted(contexts.items()):
        form, _ = _form(operation, modelo, year, code)
        assert form.pages, f"{modelo}/{revision_id}"
        for page in form.pages:
            headings = [(page.id, page.heading), *((section.id, section.heading) for section in page.sections)]
            technical.extend(
                f"{modelo}/{revision_id}: {part} -> {heading.text}"
                for part, heading in headings
                if heading.disclosure is ModeloFormTextDisclosure.TECHNICAL
            )
    assert not technical, "\n".join(technical)
