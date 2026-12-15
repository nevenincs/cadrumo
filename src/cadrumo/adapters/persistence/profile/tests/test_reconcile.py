"""Real-behavior tests for ``modelo_reconcile``."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from cadrumo.adapters.inbound.justificante.parser import parse_justificante
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.active_profile_isolated_backend_fixture import (
    active_profile_isolated_backend_fixture,
)
from cadrumo.application.modelo.action_errors import WorkUnitNotFoundError
from cadrumo.application.modelo.reconciliation import (
    ModeloReconciliationCommand,
    ReconciliationCalculationMissingError,
    ReconciliationEvidenceInvalidError,
    prepare_modelo_reconcile,
)
from cadrumo.application.modelo.reconciliation_comparison import ReconciliationDeclaracionSourceUnsupportedError
from cadrumo.application.workflow.persistence import workflow_state_repository
from cadrumo.core.period import Period
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.modelos.codes import ModeloCode
from cadrumo.domain.modelos.repository import upsert_work_unit
from cadrumo.domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from cadrumo.tests.inventory import FIXTURES_DIR
from cadrumo.tests.pdf_fixtures import text_pdf_bytes

from .....application.modelo.reconciliation_evidence_kind import ModeloReconciliationEvidenceKind
from .....application.modelo.reconciliation_records import ModeloReconciliationVerdict
from .reconciliation_persist_support import (
    modelo_reconcile,
    persist_receipt_matching_revision,
    persist_work_unit,
    reconcile_parsed_justificante,
)

isolated_backend = active_profile_isolated_backend_fixture(profile_overrides={"identity.tax_id": "00000000T"})

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]


MODELO_130_FIXTURE = FIXTURES_DIR / "justificantes" / "modelo_130_2026Q1.pdf"
# Modelo 111 declares the casilla its receipt total reconciles against.
MODELO_111_FIXTURE = FIXTURES_DIR / "justificantes" / "modelo_111_2026Q1.pdf"
MODELO_202_DECLARACION_FIXTURE = FIXTURES_DIR / "justificantes" / "202" / "2025-1P.pdf"
_WORK_UNIT_TIMESTAMP = datetime(2026, 5, 28, 13, 25, 0, tzinfo=UTC)


def _receipt_year(*, authority: PinnedAuthorityOperation) -> int:
    """The filing year printed on the 130 receipt fixture, read rather than restated."""
    return int(parse_justificante(MODELO_130_FIXTURE, authority=authority).period.filing_year)


def _seed_work_unit(*, modelo: str, filing_year: int, period: str, revision_id: str = "r" + "0" * 63) -> str:
    state = workflow_state_repository().load()
    bucket_id = state.active_profile_bucket_id()
    assert bucket_id is not None
    return persist_work_unit(
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        revision_id=revision_id,
        timestamp=_WORK_UNIT_TIMESTAMP,
    )


def _seed_calculated_work_unit(receipt_path: Path, *, authority: PinnedAuthorityOperation) -> str:
    """Seed the receipt's work unit with a saved calculation its printed total compares equal with."""
    receipt = parse_justificante(receipt_path, authority=authority)
    filing_year = int(receipt.period.filing_year)
    period = receipt.period.registry_token
    # A saved calculation must sit on the law-selected revision, or reading it back is refused as diverged.
    with bundled_indexed_authority().operation() as operation:
        revision_id = str(operation.revision_for_context(receipt.modelo, filing_year=filing_year, period=period).id)
        work_unit_id = _seed_work_unit(
            modelo=receipt.modelo, filing_year=filing_year, period=period, revision_id=revision_id
        )
        persist_receipt_matching_revision(
            _stored_work_unit(work_unit_id), receipt, operation=operation, clock=_WORK_UNIT_TIMESTAMP
        )
    return work_unit_id


def _stored_work_unit(work_unit_id: str) -> WorkUnit:
    work_unit = WorkUnitCatalogueRepository().load().get(work_unit_id)
    assert work_unit is not None
    return work_unit


def test_modelo_reconcile_matches_when_modelo_and_year_align(operation: PinnedAuthorityOperation) -> None:
    """A work unit with the receipt's modelo, year and period, whose saved total equals the printed one, MATCHES."""

    work_unit_id = _seed_calculated_work_unit(MODELO_111_FIXTURE, authority=operation)

    report = modelo_reconcile(
        ModeloReconciliationCommand(
            work_unit_id=work_unit_id,
            source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
            source_path=MODELO_111_FIXTURE,
        ),
        operation=operation,
    )

    assert report.verdict is ModeloReconciliationVerdict.MATCHES
    assert report.diffs == ()
    assert report.work_unit_id == work_unit_id


def test_a_matching_receipt_without_a_saved_calculation_is_refused_with_the_calculate_door(
    operation: PinnedAuthorityOperation,
) -> None:
    """With nothing calculated, a reconcile would only confirm the receipt names this unit.

    The closed verdict set has no identity-only member, so ``matches`` would be a false
    reassurance: the reconcile is refused, names the missing calculation and opens the
    calculation of that work unit. Nothing is recorded.
    """
    work_unit_id = _seed_work_unit(modelo="130", filing_year=_receipt_year(authority=operation), period="1T")
    events_before = set(BucketEventHistoryRepository().load().events)

    with pytest.raises(ReconciliationCalculationMissingError) as refusal:
        modelo_reconcile(
            ModeloReconciliationCommand(
                work_unit_id=work_unit_id,
                source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
                source_path=MODELO_130_FIXTURE,
            ),
            operation=operation,
        )

    error = refusal.value
    assert error.translated_message == "application.modelo.errors.reconcile_no_saved_calculation"
    verdict = error.terminal_precondition_verdict
    assert verdict is not None
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.modelo.work.calculate"
    assert set(BucketEventHistoryRepository().load().events) == events_before


def test_modelo_reconcile_mismatches_when_modelo_differs(operation: PinnedAuthorityOperation) -> None:
    """A modelo=303 work unit reconciled against the modelo_130
    fixture produces a MISMATCHES verdict with the modelo diff."""

    work_unit_id = _seed_work_unit(modelo="303", filing_year=2026, period="1T")

    report = modelo_reconcile(
        ModeloReconciliationCommand(
            work_unit_id=work_unit_id,
            source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
            source_path=MODELO_130_FIXTURE,
        ),
        operation=operation,
    )

    assert report.verdict is ModeloReconciliationVerdict.MISMATCHES
    modelo_diffs = [diff for diff in report.diffs if diff.field_name == "modelo"]
    assert modelo_diffs
    assert modelo_diffs[0].work_unit_value == "303"
    assert modelo_diffs[0].evidence_value == "130"


def test_modelo_reconcile_mismatches_when_period_differs(operation: PinnedAuthorityOperation) -> None:
    work_unit_id = _seed_work_unit(modelo="130", filing_year=2026, period="2T")

    report = modelo_reconcile(
        ModeloReconciliationCommand(
            work_unit_id=work_unit_id,
            source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
            source_path=MODELO_130_FIXTURE,
        ),
        operation=operation,
    )

    receipt_period = parse_justificante(MODELO_130_FIXTURE, authority=operation).period
    assert report.verdict is ModeloReconciliationVerdict.MISMATCHES
    period_diffs = [diff for diff in report.diffs if diff.field_name == "period"]
    assert len(period_diffs) == 1
    assert period_diffs[0].work_unit_value == str(Period.from_year_and_code(receipt_period.filing_year, "2T"))
    assert period_diffs[0].evidence_value == str(receipt_period)
    assert not [diff for diff in report.diffs if diff.field_name == "ejercicio"]


def test_modelo_reconcile_names_both_years_when_only_the_year_differs(operation: PinnedAuthorityOperation) -> None:
    """A year-only difference is one ejercicio diff, and the period diff shows the two years apart."""
    receipt_period = parse_justificante(MODELO_130_FIXTURE, authority=operation).period
    earlier = Period.from_year_and_code(receipt_period.filing_year - 1, receipt_period.code)
    work_unit_id = _seed_work_unit(modelo="130", filing_year=earlier.filing_year, period=earlier.registry_token)

    report = modelo_reconcile(
        ModeloReconciliationCommand(
            work_unit_id=work_unit_id,
            source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
            source_path=MODELO_130_FIXTURE,
        ),
        operation=operation,
    )

    assert report.verdict is ModeloReconciliationVerdict.MISMATCHES
    ejercicio_diffs = [diff for diff in report.diffs if diff.field_name == "ejercicio"]
    assert len(ejercicio_diffs) == 1
    assert ejercicio_diffs[0].work_unit_value == str(earlier.filing_year)
    assert ejercicio_diffs[0].evidence_value == str(receipt_period.filing_year)
    period_diffs = [diff for diff in report.diffs if diff.field_name == "period"]
    assert len(period_diffs) == 1
    assert period_diffs[0].work_unit_value == str(earlier)
    assert period_diffs[0].evidence_value == str(receipt_period)
    assert period_diffs[0].work_unit_value != period_diffs[0].evidence_value


def test_modelo_reconcile_mismatches_when_profile_tax_id_differs(operation: PinnedAuthorityOperation) -> None:
    work_unit_id = _seed_work_unit(modelo="130", filing_year=2026, period="1T")
    parsed = parse_justificante(MODELO_130_FIXTURE, authority=operation)

    report = reconcile_parsed_justificante(
        work_unit=_stored_work_unit(work_unit_id),
        source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
        source_ref=str(MODELO_130_FIXTURE),
        actor="operator",
        justificante=parsed.model_copy(update={"tax_id": "12345678Z"}),
        operation=operation,
    )

    assert report.verdict is ModeloReconciliationVerdict.MISMATCHES
    tax_id_diffs = [diff for diff in report.diffs if diff.field_name == "tax_id"]
    assert tax_id_diffs
    assert tax_id_diffs[0].work_unit_value == "00000000T"
    assert tax_id_diffs[0].evidence_value == "12345678Z"


def test_modelo_reconcile_emits_modelo_reconciled_event(operation: PinnedAuthorityOperation) -> None:
    """A successful reconcile appends a typed MODELO_RECONCILED event
    to the bucket-event-history catalogue. The payload records the
    verdict so downstream auditors can replay the reconciliation
    timeline without re-parsing the evidence."""

    work_unit_id = _seed_calculated_work_unit(MODELO_111_FIXTURE, authority=operation)

    modelo_reconcile(
        ModeloReconciliationCommand(
            work_unit_id=work_unit_id,
            source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
            source_path=MODELO_111_FIXTURE,
        ),
        operation=operation,
    )

    catalogue = BucketEventHistoryRepository().load()
    matching = [
        event
        for event in catalogue.events.values()
        if event.event_type is BucketEventType.MODELO_RECONCILED and event.object_id == work_unit_id
    ]
    assert matching, [event.event_type for event in catalogue.events.values()]
    assert matching[-1].payload["verdict"] == ModeloReconciliationVerdict.MATCHES.value
    assert matching[-1].payload["source_kind"] == "justificante"


def test_reconcile_preparation_leaves_the_atomic_write_for_the_commit_boundary(
    operation: PinnedAuthorityOperation,
) -> None:
    work_unit_id = _seed_calculated_work_unit(MODELO_111_FIXTURE, authority=operation)
    command = ModeloReconciliationCommand(
        work_unit_id=work_unit_id,
        source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
        source_path=MODELO_111_FIXTURE,
    )

    prepared = prepare_modelo_reconcile(command, operation=operation)
    assert prepared.report.work_unit_id == work_unit_id
    assert prepared.event.event_id not in BucketEventHistoryRepository().load().events

    assert prepared.persist() == prepared.report
    assert prepared.event.event_id in BucketEventHistoryRepository().load().events


def test_reconcile_records_its_event_for_an_evidence_path_longer_than_the_payload_cap(
    operation: PinnedAuthorityOperation,
) -> None:
    """An over-long evidence reference must not prevent recording the reconciliation.

    ``source_ref`` reaches the ``MODELO_RECONCILED`` payload from
    ``str(command.source_path)`` — an operator-supplied filesystem path with no
    length bound of its own — while a payload value is capped at 500
    characters. A deep directory or a long filename therefore made the
    reconciliation unrecordable, failing the whole verb on the length of a
    diagnostic breadcrumb.

    The reference is bounded at construction instead. It must stay within the
    cap, remain visibly marked as shortened so it cannot be misread as the
    complete path, and keep the informative tail (the filename) rather than the
    directory prefix.
    """
    work_unit_id = _seed_calculated_work_unit(MODELO_111_FIXTURE, authority=operation)
    parsed = parse_justificante(MODELO_111_FIXTURE, authority=operation)
    long_directory = "/deeply/nested/" + "evidence-archive/" * 40
    over_long_ref = f"{long_directory}{MODELO_111_FIXTURE.name}"

    # Premise guard: the reference must genuinely exceed the cap, or this test
    # proves nothing about the overflow it exists to cover.
    assert len(over_long_ref) > 500

    report = reconcile_parsed_justificante(
        work_unit=_stored_work_unit(work_unit_id),
        source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
        source_ref=over_long_ref,
        actor="operator",
        justificante=parsed,
        operation=operation,
    )

    assert report.verdict is ModeloReconciliationVerdict.MATCHES
    catalogue = BucketEventHistoryRepository().load()
    matching = [
        event
        for event in catalogue.events.values()
        if event.event_type is BucketEventType.MODELO_RECONCILED and event.object_id == work_unit_id
    ]
    assert matching, [event.event_type for event in catalogue.events.values()]
    recorded = matching[-1].payload["source_path"]
    assert len(recorded) <= 500
    assert recorded.startswith("...")
    assert recorded.endswith(MODELO_111_FIXTURE.name)
    # Every slot must fit, not only the one under test.
    assert all(len(value) <= 500 for value in matching[-1].payload.values())


def test_modelo_reconcile_refuses_declaration_source_for_unenrolled_modelo(
    operation: PinnedAuthorityOperation,
) -> None:
    """Casilla-level declaración reconcile is enrolled one modelo at a time.

    A modelo not enrolled under
    :data:`cadrumo.application.modelo.reconciliation.DECLARATION_RECONCILE_ROLE` (200 here) refuses
    cleanly with a typed error rather than silently degrading to a header-only
    compare."""

    work_unit_id = _seed_work_unit(modelo="200", filing_year=2026, period="0A")

    with pytest.raises(ReconciliationDeclaracionSourceUnsupportedError) as excinfo:
        modelo_reconcile(
            ModeloReconciliationCommand(
                work_unit_id=work_unit_id,
                source_kind=ModeloReconciliationEvidenceKind.DECLARATION,
                source_path=MODELO_130_FIXTURE,
            ),
            operation=operation,
        )
    assert excinfo.value.translated_message == "application.modelo.errors.reconcile_declaration_unsupported"


def test_modelo_reconcile_refuses_modelo_202_declaration_before_parsing(
    operation: PinnedAuthorityOperation,
) -> None:
    """D5 keeps M202 declaration reconciliation unenrolled despite its live profile.

    The real M202 synthetic declaration fixture and matching work-unit identity
    reach the public ``modelo_reconcile`` boundary.  The typed refusal must
    occur before parsing; adding M202 to the enrolment set changes this
    observable result and fails the test.
    """
    assert MODELO_202_DECLARACION_FIXTURE.is_file()
    work_unit_id = _seed_work_unit(modelo="202", filing_year=2025, period="1P")

    with pytest.raises(ReconciliationDeclaracionSourceUnsupportedError) as excinfo:
        modelo_reconcile(
            ModeloReconciliationCommand(
                work_unit_id=work_unit_id,
                source_kind=ModeloReconciliationEvidenceKind.DECLARATION,
                source_path=MODELO_202_DECLARACION_FIXTURE,
            ),
            operation=operation,
        )

    assert excinfo.value.translated_message == "application.modelo.errors.reconcile_declaration_unsupported"


def test_modelo_reconcile_refuses_unknown_work_unit(operation: PinnedAuthorityOperation) -> None:
    """An addressed work unit that is not in the active bucket's
    catalogue surfaces as ``WorkUnitNotFoundError``."""

    with pytest.raises(WorkUnitNotFoundError):
        modelo_reconcile(
            ModeloReconciliationCommand(
                work_unit_id="0" * 64,
                source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
                source_path=MODELO_130_FIXTURE,
            ),
            operation=operation,
        )


def test_modelo_reconcile_translates_cross_bucket_address_to_absence(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """The captured active catalogue never reveals a foreign work-unit identity."""

    foreign_bucket_id = "other-bucket-7" * 4
    revision_id = "r" + "1" * 63
    foreign_period = Period.from_year_and_code(2026, "1T")
    foreign_unit_id = derive_work_unit_id(
        bucket_id=foreign_bucket_id,
        modelo="130",
        filing_year=2026,
        period=foreign_period,
        revision_id=revision_id,
    )
    foreign_unit = WorkUnit(
        work_unit_id=foreign_unit_id,
        bucket_id=foreign_bucket_id,
        modelo=ModeloCode("130"),
        filing_year=2026,
        period=foreign_period,
        revision_id=revision_id,
        name="foreign-130",
        created_at=_WORK_UNIT_TIMESTAMP,
        updated_at=_WORK_UNIT_TIMESTAMP,
    )
    repo = WorkUnitCatalogueRepository()
    repo.save(upsert_work_unit(repo.load(), foreign_unit))

    with pytest.raises(WorkUnitNotFoundError):
        modelo_reconcile(
            ModeloReconciliationCommand(
                work_unit_id=foreign_unit_id,
                source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
                source_path=MODELO_130_FIXTURE,
            ),
            operation=operation,
        )


def test_modelo_reconcile_refuses_malformed_evidence(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """A path that is not a valid AEAT justificante surfaces as
    ``ReconciliationEvidenceInvalidError``. Locks the contract from
    the complementaria-external-filing-path contract amendment."""

    work_unit_id = _seed_work_unit(modelo="130", filing_year=2026, period="1T")
    not_a_justificante = tmp_path / "garbage.pdf"
    not_a_justificante.write_bytes(b"%PDF-1.4\n%not a real justificante\n")

    with pytest.raises(ReconciliationEvidenceInvalidError):
        modelo_reconcile(
            ModeloReconciliationCommand(
                work_unit_id=work_unit_id,
                source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
                source_path=not_a_justificante,
            ),
            operation=operation,
        )


def test_modelo_reconcile_malformed_evidence_refusal_is_clean_and_instructive(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """A malformed PDF surfaces a clean, instructive typed refusal.

    The operator-facing message must carry the documented ``evidence_invalid``
    "is this the right document?" guidance and a recovery suggestion, and must
    NOT leak the parser-internal exception class (``PdfminerException``), the
    ``pdfplumber`` backend name, or the ``<input-pdf>`` redaction placeholder.
    Regression for audit reconcile m11 / docs-hardening m16: before the fix the
    refusal echoed the raw parser message verbatim.
    """
    from cadrumo.core.errors.error_codes import build_error_envelope, resolve_error_message

    work_unit_id = _seed_work_unit(modelo="130", filing_year=2026, period="1T")
    not_a_justificante = tmp_path / "garbage.pdf"
    not_a_justificante.write_bytes(b"%PDF-1.4\nnot a real pdf body at all\n")

    with pytest.raises(ReconciliationEvidenceInvalidError) as caught:
        modelo_reconcile(
            ModeloReconciliationCommand(
                work_unit_id=work_unit_id,
                source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
                source_path=not_a_justificante,
            ),
            operation=operation,
        )

    error = caught.value
    message = resolve_error_message(error)
    for leak in ("PdfminerException", "pdfplumber", "<input-pdf>", "Traceback"):
        assert leak not in message, f"parser-internal token leaked into refusal: {leak!r}"
    # The documented "wrong document" guidance is surfaced (es locale default).
    assert "justificante" in message.lower()
    assert "documento" in message.lower()
    # The refusal names the kind it read the file as and the other kind --kind accepts.
    assert "--kind declaration" in message
    assert error.context is not None
    assert error.context["source_kind"] == "justificante"
    # Ground truth, asserted rather than assumed: default suggestions were retired as
    # the remediation authority and ``REFUSED_RECONCILIATION_EVIDENCE_INVALID`` has not
    # yet been migrated to a catalogue action identity, so no recovery step is offered
    # today. The message-quality assertions above are unaffected -- they are what keeps
    # the parser internals off the operator surface. This code's conversion is the
    # application part-one step, behind the registry migration contract.
    assert build_error_envelope(error).action is None
    # The raw cause is preserved for diagnostics off the operator surface.
    assert error.__cause__ is not None


def test_a_readable_pdf_that_is_not_a_receipt_names_the_fields_not_found(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """A text PDF without receipt fields is refused naming the kind it was read as and what was missing."""
    work_unit_id = _seed_work_unit(modelo="130", filing_year=_receipt_year(authority=operation), period="1T")
    declaration = tmp_path / "declaracion.pdf"
    declaration.write_bytes(text_pdf_bytes(("Modelo 303", "Autoliquidacion complementaria")))

    with pytest.raises(ReconciliationEvidenceInvalidError) as caught:
        modelo_reconcile(
            ModeloReconciliationCommand(
                work_unit_id=work_unit_id,
                source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
                source_path=declaration,
            ),
            operation=operation,
        )

    error = caught.value
    assert error.context is not None
    assert error.context["unreadable_fields"] == "csv"
    facts = [evidence.values for evidence in error.terminal_precondition_verdict.evidence]
    assert facts == [{"usable": False, "source_kind": "justificante", "unreadable_fields": "csv"}]
