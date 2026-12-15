"""Build inspection-only and result projections for a Modelo work form."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .work_form_context import WorkFormContext

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Final

from ...core.casilla_id import CasillaId
from ...domain.calculations.registry.schema import RegistrySnapshot
from ...domain.calculations.registry.schema_form_layouts import FormPageCondition
from .calculation_report import CalculationReportRowRole
from .caller_context import caller_context_of
from .work_form_counts import count_work_form_fields
from .work_form_credits import withholding_credits, withholding_credits_heading
from .work_form_declaration_facts import (
    ModeloFormAeatData,
    ModeloFormFiling,
    ModeloFormResult,
    year_projection,
)
from .work_form_facts import (
    ModeloFormFieldFacts,
    ModeloFormFieldFactsLike,
    ModeloFormPageFacts,
    ModeloWorkFormSummary,
)
from .work_form_field_projection import casilla_facts, casilla_label, project_casilla_field
from .work_form_field_state import casilla_field_role
from .work_form_field_vocabulary import (
    ModeloFormCasillaAddressV1,
    ModeloFormEditability,
)
from .work_form_localization import localized_heading
from .work_form_models import (
    ModeloFormField,
    ModeloFormFieldBlock,
    ModeloFormInspectionReason,
    ModeloFormLayoutProvenance,
    ModeloFormPage,
    ModeloFormSection,
    ModeloWorkForm,
    revised_field,
)
from .work_form_outline import form_outline
from .work_form_result import settlement_result

_INSPECTION_PAGE_ID: Final[str] = "inspection"

_INSPECTION_HEADING_LOCALE_KEY: Final[str] = "application.modelo.work_form.inspection_heading"


def result_casilla_ids(context: WorkFormContext) -> tuple[CasillaId, ...]:
    """Return the review's casillas declared as settlement results, in review order."""
    return tuple(
        row.casilla_id for row in context.review.casillas if casilla_field_role(row) is CalculationReportRowRole.RESULT
    )


def project_settlement_result(
    context: WorkFormContext, fields: Iterable[ModeloFormFieldFactsLike]
) -> ModeloFormResult | None:
    """The settlement box, printed where the form shows it."""
    result = settlement_result(
        str(context.review.modelo),
        context.snapshot.revision,
        context.rows,
        context.review.period,
        redeme=context.redeme,
        authority=context.authority,
    )
    if result is None:
        return None
    box = next(
        (
            field.box
            for field in fields
            if isinstance(field.address, ModeloFormCasillaAddressV1) and field.address.casilla_id == result.casilla_id
        ),
        None,
    )
    return result.model_copy(update={"box": box})


def project_aeat_data(context: WorkFormContext, imported_at: datetime | None) -> ModeloFormAeatData | None:
    """The AEAT tax data the current calculation replays, when it replays any."""
    revision = context.revision
    snapshot_id = None if revision is None else caller_context_of(revision).borrador_snapshot_id
    if revision is None or snapshot_id is None:
        return None
    return ModeloFormAeatData(
        snapshot_id=snapshot_id, imported_at=imported_at, binding_ids=tuple(revision.bindings_sourced_from_borrador)
    )


def project_filing_summary(context: WorkFormContext) -> ModeloFormFiling | None:
    """The recorded filing, when the current calculation is recorded as filed."""
    if not context.filed:
        return None
    return ModeloFormFiling(recorded_at=None if context.revision is None else context.revision.filed_at)


def inspection_facts(context: WorkFormContext) -> tuple[ModeloFormPageFacts, ...]:
    """Classify every casilla of the revision on one page, in official box order, when no usable layout exists."""
    keyed: list[tuple[tuple[int, int, str], ModeloFormFieldFacts]] = []
    for casilla_id in context.rows:
        facts = casilla_facts(casilla_id, context, None)
        label = casilla_label(context.casillas[casilla_id], context).text
        keyed.append((_box_order(facts.box, label), facts))
    fields = tuple(facts for _, facts in sorted(keyed, key=lambda item: item[0]))
    return (
        ModeloFormPageFacts(
            id=_INSPECTION_PAGE_ID,
            applies=True,
            counts=count_work_form_fields(fields, filed=context.filed),
            fields=fields,
        ),
    )


def _box_order(box: str | None, label: str) -> tuple[int, int, str]:
    return (0, int(box), label) if box is not None else (1, 0, label)


def inspection_presenter(context: WorkFormContext) -> Callable[[ModeloFormFieldFacts], ModeloFormField]:
    """Present a classified casilla read-only, as a form with no usable layout shows every box."""

    def present(facts: ModeloFormFieldFacts) -> ModeloFormField:
        return revised_field(
            project_casilla_field(facts, context, None),
            editability=ModeloFormEditability.INFORMATIONAL,
            not_writable_reason=None,
        )

    return present


def build_inspection_only_form(
    summary: ModeloWorkFormSummary,
    context: WorkFormContext,
    snapshot: RegistrySnapshot,
    reason: ModeloFormInspectionReason,
    *,
    aeat_data_imported_at: datetime | None,
) -> ModeloWorkForm:
    """Show every casilla read-only in official box order when no usable layout exists.

    The boxes, their order and every filing fact are the summary's
    (:func:`inspection_facts`); this adds each box's words and the one page.

    Parameter types: ``snapshot`` (:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`).
    """
    present = inspection_presenter(context)
    (page_facts,) = summary.pages
    fields = [present(facts) for facts in page_facts.fields]
    blocks = tuple(ModeloFormFieldBlock(id=f"field-{index}", field=field) for index, field in enumerate(fields))
    heading = localized_heading(_INSPECTION_HEADING_LOCALE_KEY, None, _INSPECTION_PAGE_ID, context.language)
    section = ModeloFormSection(
        id=f"{_INSPECTION_PAGE_ID}.all",
        heading=heading,
        official_heading=None,
        blocks=blocks,
        counts=page_facts.counts,
        applies=True,
    )
    page = ModeloFormPage(
        id=_INSPECTION_PAGE_ID,
        heading=heading,
        official_ref=None,
        condition=FormPageCondition.ALWAYS,
        applies=True,
        sections=(section,),
        counts=page_facts.counts,
    )
    review = context.review
    return ModeloWorkForm(
        modelo=summary.modelo,
        filing_year=summary.filing_year,
        period=summary.period,
        registry_revision_id=summary.registry_revision_id,
        year_projection=year_projection(
            snapshot, modelo=str(review.modelo), period=review.period.registry_token, language=context.language
        ),
        work_unit_id=summary.work_unit_id,
        calculation_revision_id=summary.calculation_revision_id,
        language=summary.language,
        layout_provenance=ModeloFormLayoutProvenance.INSPECTION_ONLY,
        inspection_reason=reason,
        pages=(page,),
        outline=form_outline((), (page,), context.language, filed=context.filed),
        result_addresses=summary.result_addresses,
        withholding_credits=withholding_credits(tuple(fields), snapshot.revision),
        withholding_credits_heading=withholding_credits_heading(tuple(fields), context.language),
        counts=summary.counts,
        progress=review.progress,
        operator_entries_known=context.entered is not None,
        edit_admitted=False,
        verification=summary.verification,
        issues=summary.issues,
        calculation_notes=summary.calculation_notes,
        calculation_notes_held=summary.calculation_notes_held,
        result=summary.result,
        deadline=summary.deadline,
        aeat_data=project_aeat_data(context, aeat_data_imported_at),
        verification_out_of_date=summary.verification_out_of_date,
        calculation_sources_arrived=summary.calculation_sources_arrived,
        filing=summary.filing,
        last_export=summary.last_export,
        edit_closure=summary.edit_closure,
    )
