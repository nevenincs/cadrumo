"""CLI modelo verification report rendering tests."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef

if TYPE_CHECKING:
    from ....domain.modelos.verification_report import VerificationReport

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_VERIFICATION_FINDING_CASILLA: CasillaId = validated_casilla_id(
    "0100",
    surface="_VERIFICATION_FINDING_CASILLA",
)
_TEST_FINDING_LEGAL_REFS = ("ley-58-2003:art-119",)
_REGISTRY_SNAPSHOT_REF = RegistrySnapshotRef(
    modelo="303",
    revision_id="2026-y-siguientes",
    modelo_year=2026,
    period="1T",
)


def _render_in_every_locale(locale_key: str, message_facts: dict[str, str | int]) -> dict[str, str]:
    """Render one blocking finding through each supported catalogue and check what every rendering must lack."""
    from ....core.config import override_settings
    from ....domain.modelos.verification_report import (
        ModeloVerificationFinding,
        ModeloVerificationFindingKind,
        ModeloVerificationFindingSeverity,
    )
    from ..modelo_rendering import verification_finding_messages

    finding = ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        message_locale_key=locale_key,
        message_facts=message_facts,
        legal_refs=_TEST_FINDING_LEGAL_REFS,
    )
    rendered: dict[str, str] = {}
    for locale in ("en", "es", "ca", "hu"):
        with override_settings(cadrumo_output_language=locale), bundled_indexed_authority().operation() as operation:
            (rendered[locale],) = verification_finding_messages(
                (finding,),
                modelo=_REGISTRY_SNAPSHOT_REF.modelo,
                registry_revision_id=_REGISTRY_SNAPSHOT_REF.revision_id,
                operation=operation,
            )

    assert len(set(rendered.values())) == len(rendered)
    for message in rendered.values():
        assert locale_key not in message
        assert "%{" not in message
    return rendered


def test_verification_finding_message_resolves_from_each_supported_locale_catalogue() -> None:
    """The CLI boundary renders typed facts through the selected locale catalogue."""
    locale_key = "application.modelo.findings.cross_casilla_invariant_violated"
    predicate_id = "test-predicate"
    rendered = _render_in_every_locale(locale_key, {"predicate_id": predicate_id})

    for message in rendered.values():
        assert predicate_id not in message, "an internal predicate id reached the filer's sentence"


def test_iva_selected_scope_evidence_finding_resolves_from_each_supported_locale_catalogue() -> None:
    """The CLI renders selected-scope IVA blocking evidence in every locale."""
    locale_key = "application.modelo.findings.iva_selected_scope_evidence_failure"
    source_ref_count = 2
    unidentified_source_count = 1
    source_ref_ids = "transaction:synthetic-a|transaction:synthetic-b"
    rendered = _render_in_every_locale(
        locale_key,
        {
            "source_ref_count": source_ref_count,
            "unidentified_source_count": unidentified_source_count,
            "source_ref_ids": source_ref_ids,
        },
    )

    for message in rendered.values():
        assert str(source_ref_count) in message
        assert str(unidentified_source_count) in message
        assert source_ref_ids not in message, "raw source references reached the filer's sentence"


def test_iva_compensation_annual_source_evidence_finding_resolves_from_each_supported_locale_catalogue() -> None:
    """The CLI renders blocked annual Modelo 390 source evidence in every locale."""
    locale_key = "application.modelo.findings.iva_compensation_annual_source_evidence_failure"
    source_issue_count = 7
    rendered = _render_in_every_locale(locale_key, {"source_issue_count": source_issue_count})

    for message in rendered.values():
        assert str(source_issue_count) in message


def test_verification_report_lines_preserve_persisted_findings_without_recovery_reconstruction() -> None:
    """Report history renders factual findings and never invents a recovery command."""
    from datetime import UTC, datetime

    from ....domain.modelos.verification_report import (
        ModeloVerificationFinding,
        ModeloVerificationFindingKind,
        ModeloVerificationFindingSeverity,
        VerificationCompletenessStatus,
        VerificationReport,
        derive_verification_report_id,
    )
    from ..modelo_rendering import verification_report_lines, verification_report_payload
    from ..modelo_results import VerificationReportListResult, VerificationReportShowResult

    run_at = datetime(2026, 5, 27, 10, 0, 0, tzinfo=UTC)
    calc_id = "a" * 64
    findings = (
        ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            message_locale_key="application.modelo.findings.cross_casilla_invariant_violated",
            message_facts={"predicate_id": "test-predicate"},
            legal_refs=_TEST_FINDING_LEGAL_REFS,
        ),
    )
    report_id = derive_verification_report_id(
        calculation_revision_id=calc_id,
        completeness_status=VerificationCompletenessStatus.BLOCKED,
        findings=findings,
        verified_by="test-actor",
    )
    report = VerificationReport(
        verification_report_id=report_id,
        calculation_revision_id=calc_id,
        registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
        completeness_status=VerificationCompletenessStatus.BLOCKED,
        findings=findings,
        run_at=run_at,
        verified_by="test-actor",
        granted_verificado_completo=False,
    )

    with bundled_indexed_authority().operation() as operation:
        lines = verification_report_lines(report, operation=operation)

    finding_line = next(line for line in lines if line.startswith("finding\t"))
    assert finding_line.endswith("\tnull")
    assert not any("next_action" in line for line in lines)
    assert not any("aeat app " in line for line in lines)

    # Persisted reports go through the same production finding projection as
    # report ``view`` and ``list``. Historical facts cannot reconstruct a live
    # recovery action, so the typed payload and its JSON wire shape must retain
    # an explicit null.
    with bundled_indexed_authority().operation() as operation:
        payload = verification_report_payload(report, operation=operation)
    assert payload.findings[0].action is None
    view = VerificationReportShowResult.model_validate(payload.model_dump(mode="python")).model_dump(mode="json")
    listing = VerificationReportListResult(report_count=1, reports=[payload]).model_dump(mode="json")
    assert view["findings"][0]["action"] is None
    assert listing["reports"][0]["findings"][0]["action"] is None


def test_verification_report_payload_resolves_the_exact_registry_recovery_verdict() -> None:
    """A live verification exposes only the typed action paired by the application."""
    from datetime import UTC, datetime

    from ....application.modelo.verification_preconditions import (
        VerificationFindingPreconditionProjection,
        build_verification_precondition_failure,
    )
    from ....core.operator_action_enums import ActionEvidenceProvenance
    from ....domain.modelos.verification_report import (
        ModeloVerificationFinding,
        ModeloVerificationFindingKind,
        ModeloVerificationFindingSeverity,
        VerificationCompletenessStatus,
        VerificationReport,
        derive_verification_report_id,
    )
    from ..action_rendering import resolved_precondition_action_json_cell
    from ..common import resolve_cli_precondition_action
    from ..modelo_rendering import (
        verification_report_lines,
        verification_report_payload,
    )

    calculation_revision_id = "e" * 64
    findings = (
        ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            message_locale_key="application.modelo.findings.cross_casilla_invariant_violated",
            message_facts={"predicate_id": "test-predicate"},
            legal_refs=_TEST_FINDING_LEGAL_REFS,
        ),
    )
    report = VerificationReport(
        verification_report_id=derive_verification_report_id(
            calculation_revision_id=calculation_revision_id,
            completeness_status=VerificationCompletenessStatus.BLOCKED,
            findings=findings,
            verified_by="test-actor",
        ),
        calculation_revision_id=calculation_revision_id,
        registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
        completeness_status=VerificationCompletenessStatus.BLOCKED,
        findings=findings,
        run_at=datetime(2026, 5, 27, 10, 0, 0, tzinfo=UTC),
        verified_by="test-actor",
        granted_verificado_completo=False,
    )

    precondition_failure = build_verification_precondition_failure(
        calculation_revision_id=calculation_revision_id,
        work_unit_id="w" * 64,
        condition_id="modelo.work.verify.registry_snapshot.available",
        scenario_id="modelo.work.verify.registry_snapshot.unavailable",
        evidence_id="modelo.work.verify.registry_snapshot",
        evidence_values={"modelo": "999"},
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
    )
    projection = VerificationFindingPreconditionProjection(
        finding=findings[0],
        precondition_failure=precondition_failure,
    )
    with bundled_indexed_authority().operation() as operation:
        payload = verification_report_payload(report, finding_preconditions=(projection,), operation=operation)
    expected_action = resolve_cli_precondition_action(precondition_failure.verdict)
    assert payload.findings[0].action == expected_action
    assert expected_action.action is None

    with bundled_indexed_authority().operation() as operation:
        lines = verification_report_lines(report, finding_actions=(expected_action,), operation=operation)
    finding_line = next(line for line in lines if line.startswith("finding\t"))
    assert finding_line.rsplit("\t", 1)[-1] == resolved_precondition_action_json_cell(expected_action)
    assert '"failed_condition_id"' in finding_line
    assert '"action_id"' not in finding_line
    assert "aeat app " not in finding_line


def test_verification_report_lines_omits_recovery_when_granted() -> None:
    """A granted verification report has neither findings nor a recovery field."""
    from datetime import UTC, datetime

    from ....domain.modelos.verification_report import (
        VerificationCompletenessStatus,
        VerificationReport,
        derive_verification_report_id,
    )
    from ..modelo_rendering import verification_report_lines

    run_at = datetime(2026, 5, 27, 10, 0, 0, tzinfo=UTC)
    calc_id = "b" * 64
    report_id = derive_verification_report_id(
        calculation_revision_id=calc_id,
        completeness_status=VerificationCompletenessStatus.COMPLETE,
        findings=(),
        verified_by="test-actor",
    )
    report = VerificationReport(
        verification_report_id=report_id,
        calculation_revision_id=calc_id,
        registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
        completeness_status=VerificationCompletenessStatus.COMPLETE,
        run_at=run_at,
        verified_by="test-actor",
        granted_verificado_completo=True,
    )

    with bundled_indexed_authority().operation() as operation:
        lines = verification_report_lines(report, operation=operation)

    assert not any("next_action" in line for line in lines)


def test_verification_report_view_exposes_finding_legal_and_source_refs() -> None:
    """`verification-report view` surfaces each finding's legal_refs and source_refs.

    The verification-reports how-to promises every finding carries "the legal
    references behind the rule". This locks both transports the ``view`` command
    renders: the text ``finding_legal_refs`` / ``finding_source_refs`` lines and
    the typed JSON ``VerificationReportShowResult.findings[*].legal_refs`` /
    ``source_refs``. The grounding is pulled from the persisted finding, never
    invented.
    """
    from datetime import UTC, datetime

    from ....domain.modelos.verification_report import (
        ModeloVerificationFinding,
        ModeloVerificationFindingKind,
        ModeloVerificationFindingSeverity,
        VerificationCompletenessStatus,
        VerificationReport,
        derive_verification_report_id,
    )
    from ..modelo_rendering import (
        verification_report_lines,
        verification_report_payload,
    )
    from ..modelo_results import VerificationReportShowResult

    run_at = datetime(2026, 5, 27, 10, 0, 0, tzinfo=UTC)
    calc_id = "c" * 64
    legal = ("ley-37-1992:art-88", "rd-1624-1992:art-71")
    sources = ("aeat-modelo-303-instructions",)
    findings = (
        ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            casilla_id=_VERIFICATION_FINDING_CASILLA,
            message_locale_key="application.modelo.findings.missing_required_casilla",
            message_facts={"casilla_id": str(_VERIFICATION_FINDING_CASILLA)},
            legal_refs=legal,
            source_refs=sources,
        ),
    )
    report_id = derive_verification_report_id(
        calculation_revision_id=calc_id,
        completeness_status=VerificationCompletenessStatus.BLOCKED,
        findings=findings,
        verified_by="test-actor",
    )
    report = VerificationReport(
        verification_report_id=report_id,
        calculation_revision_id=calc_id,
        registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
        completeness_status=VerificationCompletenessStatus.BLOCKED,
        findings=findings,
        run_at=run_at,
        verified_by="test-actor",
        granted_verificado_completo=False,
    )

    # Text transport: the line iterator the view command emits in text mode.
    with bundled_indexed_authority().operation() as operation:
        lines = verification_report_lines(report, operation=operation)
    legal_lines = [line for line in lines if line.startswith("finding_legal_refs\t")]
    source_lines = [line for line in lines if line.startswith("finding_source_refs\t")]
    assert len(legal_lines) == 1
    assert all(ref in legal_lines[0] for ref in legal)
    assert len(source_lines) == 1
    assert sources[0] in source_lines[0]

    # JSON transport: the exact typed payload the view command validates and
    # surfaces on the envelope's ``result``.
    with bundled_indexed_authority().operation() as operation:
        payload = verification_report_payload(report, operation=operation)
    result = VerificationReportShowResult.model_validate(payload.model_dump(mode="python"))
    dumped = result.model_dump(mode="json")
    finding = dumped["findings"][0]
    assert finding["legal_refs"] == list(legal)
    assert finding["source_refs"] == list(sources)


def test_verification_report_view_lists_missing_required_casillas() -> None:
    """`verification-report view` lists each missing required casilla id, not just a count.

    The verification-reports how-to ("The report says incomplete") promises the
    report lists which required casillas are still missing. This locks the text
    transport's per-id ``missing_casilla_id`` lines and the typed JSON
    ``missing_required_casilla_ids`` list against the bare ``count`` so the page's
    "lists which ones" claim cannot silently regress to a count-only view.
    """
    from datetime import UTC, datetime

    from ....domain.modelos.verification_report import (
        VerificationCompletenessStatus,
        VerificationReport,
        derive_verification_report_id,
    )
    from ..modelo_rendering import (
        verification_report_lines,
        verification_report_payload,
    )
    from ..modelo_results import VerificationReportShowResult

    run_at = datetime(2026, 5, 27, 10, 0, 0, tzinfo=UTC)
    calc_id = "d" * 64
    report_id = derive_verification_report_id(
        calculation_revision_id=calc_id,
        completeness_status=VerificationCompletenessStatus.INCOMPLETE,
        findings=(),
        verified_by="test-actor",
    )
    missing = ("00501", "00552")
    report = VerificationReport(
        verification_report_id=report_id,
        calculation_revision_id=calc_id,
        registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
        completeness_status=VerificationCompletenessStatus.INCOMPLETE,
        missing_required_casilla_ids=missing,
        run_at=run_at,
        verified_by="test-actor",
        granted_verificado_completo=False,
    )

    # Text transport: one ``missing_casilla_id`` line per id, alongside the count.
    with bundled_indexed_authority().operation() as operation:
        lines = verification_report_lines(report, operation=operation)
    missing_lines = [line for line in lines if line.startswith("missing_casilla_id\t")]
    assert {line.split("\t", 1)[1] for line in missing_lines} == set(missing)
    assert f"missing_required_casilla_id_count\t{len(missing)}" in lines

    # JSON transport: the typed payload carries the full list, not just the count.
    with bundled_indexed_authority().operation() as operation:
        payload = verification_report_payload(report, operation=operation)
    result = VerificationReportShowResult.model_validate(payload.model_dump(mode="python"))
    dumped = result.model_dump(mode="json")
    assert dumped["missing_required_casilla_ids"] == list(missing)

    with pytest.raises(ValidationError) as raised:
        VerificationReportShowResult.model_validate(
            {
                **dumped,
                "resolved_casillas": [],
                "missing_required_casillas": list(missing),
            },
        )
    message = str(raised.value)
    assert "resolved_casillas" in message
    assert "missing_required_casillas" in message


def _blocked_report() -> VerificationReport:
    """Build one real, fully-validated canonical report to project."""
    from datetime import UTC, datetime

    from ....domain.modelos.verification_report import (
        ModeloVerificationFinding,
        ModeloVerificationFindingKind,
        ModeloVerificationFindingSeverity,
        VerificationCompletenessStatus,
        VerificationReport,
        derive_verification_report_id,
    )

    calculation_revision_id = "a" * 64
    findings = (
        ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            message_locale_key="application.modelo.findings.cross_casilla_invariant_violated",
            message_facts={"predicate_id": "test-predicate"},
            legal_refs=_TEST_FINDING_LEGAL_REFS,
        ),
    )
    return VerificationReport(
        verification_report_id=derive_verification_report_id(
            calculation_revision_id=calculation_revision_id,
            completeness_status=VerificationCompletenessStatus.BLOCKED,
            findings=findings,
            verified_by="test-actor",
        ),
        calculation_revision_id=calculation_revision_id,
        registry_snapshot_ref=_REGISTRY_SNAPSHOT_REF,
        completeness_status=VerificationCompletenessStatus.BLOCKED,
        findings=findings,
        run_at=datetime(2026, 5, 27, 10, 0, 0, tzinfo=UTC),
        verified_by="test-actor",
        granted_verificado_completo=False,
    )


def test_the_projected_completeness_status_is_the_canonical_enum_not_a_free_string() -> None:
    """The projection carries the closed value the report holds, not a lookalike.

    A bare string admits ``"complete"`` misspelled, translated, or invented,
    and the one field an operator reads to decide whether a revision earned
    verificado-completo is the last place a lookalike should pass.
    """
    from ....domain.modelos.verification_report import VerificationCompletenessStatus
    from ..modelo_rendering import verification_report_payload

    with bundled_indexed_authority().operation() as operation:
        payload = verification_report_payload(_blocked_report(), operation=operation)

    assert payload.completeness_status is VerificationCompletenessStatus.BLOCKED


def test_a_completeness_status_outside_the_closed_set_is_refused() -> None:
    """Anti-vacuity: the narrowing rejects a value the bare string accepted."""
    from ..modelo_rendering import verification_report_payload
    from ..modelo_results import (
        VerificationReportPayload,
        VerificationReportShowResult,
        WorkVerifyResult,
    )

    with bundled_indexed_authority().operation() as operation:
        fields = verification_report_payload(_blocked_report(), operation=operation).model_dump(mode="python")

    for schema in (VerificationReportPayload, VerificationReportShowResult, WorkVerifyResult):
        with pytest.raises(ValidationError):
            schema.model_validate({**fields, "completeness_status": "verificado_completo"})


def test_narrowing_the_status_left_the_json_wire_form_untouched() -> None:
    """The published value is still the enum's own token, byte for byte.

    A projection may tighten what it accepts; it may not quietly restate what
    it emits, because a machine consumer is reading the emitted token.
    """
    from ..modelo_rendering import verification_report_payload

    with bundled_indexed_authority().operation() as operation:
        wire = verification_report_payload(_blocked_report(), operation=operation).model_dump(mode="json")

    assert wire["completeness_status"] == "blocked"
    assert wire["run_at"] == "2026-05-27T10:00:00+00:00"


@pytest.mark.parametrize("locale", ["en", "es", "ca", "hu"])
def test_reconciliation_public_report_roundtrip_renders_cli_findings(locale):
    from ....application.modelo.verification_projection import ModeloVerificationReportSnapshot
    from ....core.config import override_settings
    from ....domain.modelos.verification_report import derive_verification_report_id
    from ...tests.reconciliation_finding_fixtures import reconciliation_findings
    from ..modelo_rendering import verification_report_lines

    original = _blocked_report()
    findings = reconciliation_findings()
    report = original.model_copy(
        update={
            "findings": findings,
            "verification_report_id": derive_verification_report_id(
                calculation_revision_id=original.calculation_revision_id,
                completeness_status=original.completeness_status,
                findings=findings,
                verified_by=original.verified_by,
            ),
        }
    )
    wire = ModeloVerificationReportSnapshot.from_report(report).model_dump_json()
    restored = ModeloVerificationReportSnapshot.model_validate_json(wire).to_report()
    assert restored.findings == findings
    with override_settings(cadrumo_output_language=locale), bundled_indexed_authority().operation() as operation:
        lines = verification_report_lines(restored, operation=operation)
    messages = [line for line in lines if line.startswith("finding\t")]
    assert len(messages) == 3
    assert all("warning" in line for line in messages)
    assert all("application.modelo" not in line and "%{" not in line for line in messages)
    assert "349" in messages[2] and "303" in messages[2]
    assert "2" in messages[2] and "1" in messages[2]
    # Amounts carry the language's marks, never their canonical spelling.
    assert "600025" in re.sub(r"\D", "", messages[0]) and "725050" in re.sub(r"\D", "", messages[0])
    assert "1000025" in re.sub(r"\D", "", messages[1]) and "800050" in re.sub(r"\D", "", messages[1])
    assert "6000.25" not in messages[0] and "10000.25" not in messages[1]
    assert any(line.startswith("finding_source_refs\t") and "test-reconciliation-evidence" in line for line in lines)


#: The carry of the compensation pending from earlier periods, which a 303 takes from the previous quarter.
_STATED_CARRY = "modelo-303-compensacion-pendiente-anteriores"


@pytest.mark.parametrize("locale", ["en", "es", "ca", "hu"])
@pytest.mark.parametrize(
    "stated_facts",
    [{"stated_binding": _STATED_CARRY}, {}],
    ids=["current-facts", "facts-stored-before-the-sentence-named-the-box"],
)
def test_the_cli_says_a_stated_carry_in_words_with_its_printed_box(
    locale: str, stated_facts: dict[str, str | int]
) -> None:
    """The text lines, the payload and the notices all name the printed box, never an id, token or placeholder."""
    from ....application.modelo.printed_boxes import revision_box_words
    from ....core.config import override_settings
    from ....domain.calculations.registry.authority import bundled_indexed_authority
    from ....domain.modelos.verification_report import (
        ModeloVerificationFinding,
        ModeloVerificationFindingKind,
        ModeloVerificationFindingSeverity,
    )
    from ..modelo_rendering import verification_report_lines, verification_report_notices, verification_report_payload

    with bundled_indexed_authority().operation() as operation:
        box = revision_box_words(operation, _REGISTRY_SNAPSHOT_REF.modelo, _REGISTRY_SNAPSHOT_REF.revision_id)[
            _STATED_CARRY
        ]
    finding = ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.ADVISORY,
        severity=ModeloVerificationFindingSeverity.WARNING,
        message_locale_key="application.modelo.findings.cross_period_dependency_operator_attested",
        message_facts={
            "source_modelo": "303",
            "source_filing_year": _REGISTRY_SNAPSHOT_REF.modelo_year,
            "source_period": "1T",
            "binding_id": _STATED_CARRY,
            "value": "1250.5",
            "target_modelo": "303",
            "target_filing_year": _REGISTRY_SNAPSHOT_REF.modelo_year,
            "target_period": "2T",
            **stated_facts,
        },
        legal_refs=("ley-37-1992:art-99",),
        disclosed_limitation=True,
    )
    original = _blocked_report()
    report = original.model_copy(update={"findings": (finding,)})

    with override_settings(cadrumo_output_language=locale):
        with bundled_indexed_authority().operation() as operation:
            (line,) = [
                line
                for line in verification_report_lines(report, operation=operation)
                if line.startswith("finding	")
            ]
        with bundled_indexed_authority().operation() as operation:
            (payload_finding,) = verification_report_payload(report, operation=operation).findings
        with bundled_indexed_authority().operation() as operation:
            (notice,) = verification_report_notices(report, operation=operation)

    message = line.split("	")[4]
    assert payload_finding.message == message == notice.message
    assert f"[{box}]" in message
    for token in (_STATED_CARRY, "1T", "2T", "1250.5", "%{", "[%", "application.modelo"):
        assert token not in message, (token, message)
    # The stable tokens stay machine-readable on the JSON notice context.
    assert notice.context is not None
    assert notice.context["binding_id"] == _STATED_CARRY
    assert notice.context["source_period"] == "1T"
