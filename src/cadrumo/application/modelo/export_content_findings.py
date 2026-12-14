"""Verification findings for a return the export would refuse, for its filer or its content.

Every export first admits the filer's identity, by the same rule this module
asks, so a profile that does not name the filer blocks verification with the
facts it lacks. Which boxes a return lacks is decided only by rendering it and asking the export's
own required-content check, because the answer depends on the finished document:
zero-only branches are pruned by then and a choice in the schema has been taken. The
refusal is read rather than recomputed, so verification cannot grant what the export
refuses, and a layout of another format reaches no finding here;
:class:`RegistrySnapshot`, the pinned registry snapshot;
:class:`CalculationRevision`, the saved calculation revision;
:class:`TaxpayerProfile`, the taxpayer profile.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto

from ...core.export_layout_format import ExportLayoutFormat
from ...core.operator_action_enums import ActionEvidenceProvenance
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.export_shared_owner import canonical_export_layout
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.schema import RegistrySnapshot
from ...domain.calculations.registry.schema_exports import ExportLayoutDefinition
from ...domain.deadlines.models import TaxpayerProfile
from ...domain.filing.errors import ModeloDraftError
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.errors import ModeloError
from ...domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
)
from ...domain.modelos.work_unit import WorkUnit
from ..filing.export import refuse_xml_export_content
from ..filing.export_xml_value_limits import is_xml_required_content_refusal, is_xml_value_refusal, refused_xml_boxes
from ..filing.runtime import build_runtime_schema_provider
from .export_preparation import build_revision_export_draft, compose_export_dictionary_values
from .finding_message_text import PROFILE_FIELD_SEPARATOR
from .preconditions import ModeloPreconditionFailure
from .profile_derived_facts import DESCENDANT_GROUP_PATH, DESCENDANT_MINIMUM_NOT_COMPUTED_REASON
from .profile_export_binding import resolve_export_identity, resolve_export_identity_missing_paths
from .verification_preconditions import build_verification_precondition_failure

EXPORT_IDENTITY_MISSING_KEY = "application.modelo.findings.export_identity_missing"
"""The finding that the profile does not identify the filer the export prints."""
HOUSEHOLD_UNSTATED_KEY = "application.modelo.findings.household_unstated"
"""The finding that the profile never stated the household whose minimum the return's result is built on."""
_UNSTATED_HOUSEHOLD_GROUPS: dict[str, str] = {DESCENDANT_MINIMUM_NOT_COMPUTED_REASON: DESCENDANT_GROUP_PATH}
"""Each calculation note of a minimum left unworked for an unstated household, and the profile group it waits on."""


class _RefusalKind(StrEnum):
    """Why the export would refuse the return."""

    REQUIRED_CONTENT_MISSING = auto()
    VALUE_REFUSED = auto()
    NOT_RENDERED = auto()


@dataclass(frozen=True, slots=True)
class _Refusal:
    """What the export would refuse: boxes when it names them, none when no file can be built."""

    kind: _RefusalKind
    boxes: tuple[str, ...] = ()


def _not_rendered() -> _Refusal:
    return _Refusal(kind=_RefusalKind.NOT_RENDERED)


def _refused_boxes(
    *,
    work_unit: WorkUnit,
    target: CalculationRevision,
    profile: TaxpayerProfile,
    operation: PinnedAuthorityOperation,
) -> _Refusal | None:
    """Return what the export would refuse, or ``None`` when it would pass."""
    provider = build_runtime_schema_provider(
        filing_year=work_unit.filing_year,
        period=work_unit.period,
        modelos=(work_unit.modelo,),
        operation=operation,
    )
    try:
        draft = build_revision_export_draft(
            work_unit=work_unit,
            revision=target,
            workflow_profile=profile,
            period=work_unit.period,
            schema_provider=provider,
            operation=operation,
        )
        identity = resolve_export_identity(bucket_id=work_unit.bucket_id, operation=operation)
        if identity is None:
            return _not_rendered()
        refuse_xml_export_content(
            draft,
            dictionary_values=compose_export_dictionary_values(
                draft=draft,
                taxpayer_identity=identity[1],
                bucket_id=work_unit.bucket_id,
                operation=operation,
                profile_export_bindings=provider.get_subview(str(work_unit.modelo)).profile_export_bindings,
            ),
            schema_provider=provider,
            authority=operation,
        )
    except (ModeloDraftError, ModeloError) as refused:
        if is_xml_required_content_refusal(refused):
            return _Refusal(kind=_RefusalKind.REQUIRED_CONTENT_MISSING, boxes=refused_xml_boxes(refused))
        if is_xml_value_refusal(refused):
            return _Refusal(kind=_RefusalKind.VALUE_REFUSED, boxes=refused_xml_boxes(refused))
        # Any other cause may quote a private value, so only the fact of it travels.
        return _not_rendered()
    return None


def append_export_content_findings(
    *,
    work_unit: WorkUnit,
    target: CalculationRevision,
    snapshot: RegistrySnapshot,
    profile: TaxpayerProfile,
    operation: PinnedAuthorityOperation,
    findings: list[ModeloVerificationFinding],
    failures_by_finding_id: dict[int, ModeloPreconditionFailure],
) -> None:
    """Block on the filer's unstated identity, then once per box the export of an XML return would refuse.

    A return with no export layout has no file whose refusal to anticipate.

    ``target`` is the :class:`CalculationRevision`, the saved calculation revision.

    ``snapshot`` is the :class:`RegistrySnapshot`, the pinned registry snapshot.

    ``profile`` is the :class:`TaxpayerProfile`, the taxpayer profile.
    """
    layout = canonical_export_layout(snapshot.revision.export_layouts)
    if layout is None:
        return
    identified = _append_export_identity_finding(
        work_unit=work_unit,
        target=target,
        layout=layout,
        operation=operation,
        findings=findings,
        failures_by_finding_id=failures_by_finding_id,
    )
    # The export refuses an unidentified filer before it renders anything, so
    # no content of the file is judged until the profile names the filer.
    if not identified:
        return
    # A minimum left unworked keeps every box above it unworked, so the file cannot be
    # rebuilt: the household facts it waits on are named instead of a render failure.
    if _append_unstated_household_finding(
        target=target, layout=layout, findings=findings, failures_by_finding_id=failures_by_finding_id
    ):
        return
    if layout.format is not ExportLayoutFormat.XML_DICTIONARY:
        return
    with validating_governed_facts(operation):
        refused = _refused_boxes(work_unit=work_unit, target=target, profile=profile, operation=operation)
    if refused is None:
        return
    declared_casillas = {casilla.id for casilla in snapshot.revision.casillas}

    def record(finding: ModeloVerificationFinding, *, refusal: str, box: str | None) -> None:
        findings.append(finding)
        failures_by_finding_id[id(finding)] = build_verification_precondition_failure(
            calculation_revision_id=target.calculation_revision_id,
            work_unit_id=target.work_unit_id,
            condition_id="modelo.work.verify.xml_return_content.accepted",
            scenario_id="modelo.work.verify.xml_return_content.refused",
            evidence_id="modelo.work.verify.xml_return_content",
            evidence_values={"refusal": refusal, **({} if box is None else {"box": box})},
            provenance=ActionEvidenceProvenance.DOMAIN_EVALUATION,
        )

    if refused.kind is _RefusalKind.NOT_RENDERED:
        record(
            ModeloVerificationFinding(
                kind=ModeloVerificationFindingKind.BLOCKING_RULE,
                severity=ModeloVerificationFindingSeverity.BLOCKING,
                casilla_id=None,
                message_locale_key="application.modelo.findings.xml_return_not_rendered",
                message_facts={},
                legal_refs=tuple(layout.legal_refs),
                source_refs=tuple(layout.source_refs),
            ),
            refusal="xml_return_not_rendered",
            box=None,
        )
        return
    for box in refused.boxes:
        record(
            ModeloVerificationFinding(
                kind=ModeloVerificationFindingKind.BLOCKING_RULE,
                severity=ModeloVerificationFindingSeverity.BLOCKING,
                casilla_id=box if box in declared_casillas else None,
                message_locale_key=(
                    "application.modelo.findings.xml_required_content_missing"
                    if refused.kind is _RefusalKind.REQUIRED_CONTENT_MISSING
                    else "application.modelo.findings.xml_value_refused"
                ),
                message_facts={"box": box},
                legal_refs=tuple(layout.legal_refs),
                source_refs=tuple(layout.source_refs),
            ),
            refusal=(
                "xml_required_content_missing"
                if refused.kind is _RefusalKind.REQUIRED_CONTENT_MISSING
                else "xml_value_refused"
            ),
            box=box,
        )


def _append_export_identity_finding(
    *,
    work_unit: WorkUnit,
    target: CalculationRevision,
    layout: ExportLayoutDefinition,
    operation: PinnedAuthorityOperation,
    findings: list[ModeloVerificationFinding],
    failures_by_finding_id: dict[int, ModeloPreconditionFailure],
) -> bool:
    """Block, naming each fact, when the profile does not identify the filer the export prints.

    Returns whether the profile identifies the filer. The layout's own design
    grounds the finding: it is what prints the identification the export
    refuses to leave blank.
    """
    missing = resolve_export_identity_missing_paths(bucket_id=work_unit.bucket_id, operation=operation)
    if not missing:
        return True
    finding = ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        casilla_id=None,
        message_locale_key=EXPORT_IDENTITY_MISSING_KEY,
        message_facts={"modelo": str(work_unit.modelo), "profile_fields": PROFILE_FIELD_SEPARATOR.join(missing)},
        legal_refs=tuple(layout.legal_refs),
        source_refs=tuple(layout.source_refs),
    )
    findings.append(finding)
    failures_by_finding_id[id(finding)] = build_verification_precondition_failure(
        calculation_revision_id=target.calculation_revision_id,
        work_unit_id=target.work_unit_id,
        condition_id="modelo.work.verify.export_identity.declared",
        scenario_id="modelo.work.verify.export_identity.missing",
        evidence_id="modelo.work.verify.export_identity",
        evidence_values={"missing_fields": PROFILE_FIELD_SEPARATOR.join(missing)},
        provenance=ActionEvidenceProvenance.PERSISTED_STATE,
    )
    return False


def _append_unstated_household_finding(
    *,
    target: CalculationRevision,
    layout: ExportLayoutDefinition,
    findings: list[ModeloVerificationFinding],
    failures_by_finding_id: dict[int, ModeloPreconditionFailure],
) -> bool:
    """Block, naming the household groups, when the calculation left a minimum unworked for an unstated household.

    Returns whether it blocked. The profile states the household or that there is
    nobody in it (LIRPF art. 58); until it does, the minimum and every box worked
    out from it stay unworked, so no return can be rendered from the calculation.
    """
    groups = tuple(
        dict.fromkeys(
            _UNSTATED_HOUSEHOLD_GROUPS[issue.reason]
            for issue in target.source_issues
            if issue.reason in _UNSTATED_HOUSEHOLD_GROUPS
        )
    )
    if not groups:
        return False
    fields = PROFILE_FIELD_SEPARATOR.join(groups)
    finding = ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        casilla_id=None,
        message_locale_key=HOUSEHOLD_UNSTATED_KEY,
        message_facts={"profile_fields": fields},
        legal_refs=("ley-35-2006:art-58", *layout.legal_refs),
        source_refs=tuple(layout.source_refs),
    )
    findings.append(finding)
    failures_by_finding_id[id(finding)] = build_verification_precondition_failure(
        calculation_revision_id=target.calculation_revision_id,
        work_unit_id=target.work_unit_id,
        condition_id="modelo.work.verify.household.stated",
        scenario_id="modelo.work.verify.household.unstated",
        evidence_id="modelo.work.verify.household",
        evidence_values={"missing_fields": fields},
        provenance=ActionEvidenceProvenance.PERSISTED_STATE,
    )
    return True


__all__ = ["EXPORT_IDENTITY_MISSING_KEY", "HOUSEHOLD_UNSTATED_KEY", "append_export_content_findings"]
