"""The correction offer says beforehand what the amendment would refuse, and the refusal names the chosen kind.

A correction always amends the latest declaration AEAT confirmed for the period.
While the period holds none, because no justificante was imported, the amendment
refuses whatever is typed into the correction. The correction context applies
the same test and serves the reason, with the step of adding the justificante,
so a frontend states it in place of the correction; once a confirmed
declaration is held, the offer stands. The refusal itself names the kind of
correction the filer chose.

Real behaviour throughout: an isolated encrypted profile, the bundled authority,
the production import, amendment and correction-context read over the real
repositories.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal
from uuid import UUID

import pytest

from cadrumo.application.modelo.action_errors import AmendmentEvidenceMissingError
from cadrumo.application.modelo.amendment_actions import amend_modelo_revision
from cadrumo.application.modelo.amendment_context_operation import (
    MODELO_WORK_AMENDMENT_CONTEXT_OPERATION_DEFINITION_ID,
    ModeloWorkAmendmentContextExecutor,
    ModeloWorkAmendmentContextProjection,
    ModeloWorkAmendmentContextRequest,
)
from cadrumo.application.modelo.amendment_evidence import AmendmentEvidenceGap
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.tests.operation_host_fakes import RecordingEvents, RecordingOperands, executor_context
from cadrumo.core.errors.error_codes import get_registered_error_code, resolve_error_message
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.core.operations import profile_operation_subject
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.modelos.filing_record import AeatConfirmationState, FilingDeclarationKind, ModeloRecord
from cadrumo.entrypoints.adapter_composition_work_ports import build_amendment_action_ports
from cadrumo.entrypoints.tests.profile_persistence.import_flow_support import (
    IMPORT_INCOME_CASILLA,
    T1,
    T2,
    T3,
    TAX_ID,
    Repos,
    import_external_filing,
    persist_matching_justificante,
    repos,
    seed_work_unit,
)
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_verification_repository_bundle,
)

__all__ = ["repos"]

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_CONFIRMED_MISSING_KEY = "workspace.modelo.correction.evidence_missing.confirmed_declaration_missing"
_ADD_RECEIPT_KEY = "workspace.modelo.filing.add_receipt_pdf"
_LANGUAGES = tuple(OutputLanguage)


def _amend(
    bucket_id: str,
    record_id: str,
    income: str,
    kind: FilingDeclarationKind,
    *,
    operation: PinnedAuthorityOperation,
    clock: datetime,
) -> ModeloRecord:
    return amend_modelo_revision(
        ports=build_amendment_action_ports(bucket_id=bucket_id, operation=operation),
        from_filing_record_id=record_id,
        overrides={IMPORT_INCOME_CASILLA: Decimal(income)},
        amendment_kind=kind,
        reason="revenue correction",
        actor="operator-A",
        clock=clock,
        operation=operation,
    )


def _offer(
    bucket_id: str, record_id: str, language: OutputLanguage, *, operation: PinnedAuthorityOperation
) -> ModeloWorkAmendmentContextProjection:
    definition_id = MODELO_WORK_AMENDMENT_CONTEXT_OPERATION_DEFINITION_ID
    operands = RecordingOperands("result-reference")
    context = executor_context(
        definition_id,
        profile_id=bucket_id,
        operation=operation,
        cancellation=object(),
        events=RecordingEvents(),
        operands=operands,
    )
    request = OperationRequest[ModeloWorkAmendmentContextRequest](
        definition_id=definition_id,
        subject_ref=profile_operation_subject(bucket_id),
        payload=ModeloWorkAmendmentContextRequest(
            profile_id=UUID(bucket_id), filing_record_id=record_id, output_language=language
        ),
    )
    executor = ModeloWorkAmendmentContextExecutor(
        lambda _bucket_id, *, operation, mutation_writer=None: build_test_verification_repository_bundle()
    )
    assert asyncio.run(executor.execute(request, context)) == "result-reference"
    (projection,) = operands.stored
    assert isinstance(projection, ModeloWorkAmendmentContextProjection)
    return projection


def _unconfirmed_pending(repos: Repos, *, operation: PinnedAuthorityOperation) -> tuple[str, str]:
    """A declaration recorded here as presented whose period holds no confirmed declaration: its bucket and record."""
    wu_repo, _cr_repo, fr_repo, _, bv_repo = repos
    work_unit = seed_work_unit(wu_repo, bv_repo, operation=operation)
    persist_matching_justificante("JUSTOFFER0001", work_unit, captured_at=T1)
    imported = import_external_filing(
        repos,
        work_unit,
        casilla_values={IMPORT_INCOME_CASILLA: Decimal("1500")},
        evidence_reference_id="JUSTOFFER0001",
        expected_tax_id=TAX_ID,
        clock=T1,
    )
    pending = _amend(
        work_unit.bucket_id,
        imported.filing_record_id,
        "1600",
        FilingDeclarationKind.COMPLEMENTARIA,
        operation=operation,
        clock=T2,
    )
    catalogue = fr_repo.load(operation=operation)
    unconfirmed = catalogue.records[imported.filing_record_id].model_copy(
        update={
            "origin": catalogue.records[pending.filing_record_id].origin,
            "confirmation": AeatConfirmationState.DESCARTADA,
            "external_evidence": None,
            "aeat_register": None,
        },
    )
    fr_repo.save(
        catalogue.model_copy(update={"records": {**catalogue.records, unconfirmed.filing_record_id: unconfirmed}}),
        operation=operation,
    )
    return str(work_unit.bucket_id), pending.filing_record_id


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_offer_states_the_missing_justificante_the_amendment_refuses_on(
    repos: Repos, *, operation: PinnedAuthorityOperation, language: OutputLanguage
) -> None:
    bucket_id, record_id = _unconfirmed_pending(repos, operation=operation)

    offer = _offer(bucket_id, record_id, language, operation=operation)
    with pytest.raises(AmendmentEvidenceMissingError) as refused:
        _amend(bucket_id, record_id, "1700", FilingDeclarationKind.COMPLEMENTARIA, operation=operation, clock=T3)

    assert get_registered_error_code(refused.value).code == "REFUSED_MODELO_AMENDMENT_EVIDENCE_MISSING"
    assert offer.amendment_evidence_gap is AmendmentEvidenceGap.CONFIRMED_DECLARATION_MISSING
    assert offer.correction is not None
    missing = offer.correction.evidence_missing
    assert missing is not None
    assert missing.gap is AmendmentEvidenceGap.CONFIRMED_DECLARATION_MISSING
    assert missing.words == tr(_CONFIRMED_MISSING_KEY, locale=language.value)
    assert missing.receipt_door_words == tr(_ADD_RECEIPT_KEY, locale=language.value)


def test_the_offer_stands_while_a_confirmed_declaration_is_held(
    repos: Repos, *, operation: PinnedAuthorityOperation
) -> None:
    wu_repo, _cr_repo, _fr_repo, _, bv_repo = repos
    work_unit = seed_work_unit(wu_repo, bv_repo, operation=operation)
    persist_matching_justificante("JUSTOFFER0002", work_unit, captured_at=T1)
    imported = import_external_filing(
        repos,
        work_unit,
        casilla_values={IMPORT_INCOME_CASILLA: Decimal("1500")},
        evidence_reference_id="JUSTOFFER0002",
        expected_tax_id=TAX_ID,
        clock=T1,
    )

    offer = _offer(work_unit.bucket_id, imported.filing_record_id, OutputLanguage.ES, operation=operation)

    assert offer.amendment_evidence_gap is None
    assert offer.correction is not None
    assert offer.correction.evidence_missing is None


@pytest.mark.parametrize(
    ("kind", "named", "other"),
    [
        (FilingDeclarationKind.RECTIFICATIVA, "rectificativa", "complementaria"),
        (FilingDeclarationKind.COMPLEMENTARIA, "complementaria", "rectificativa"),
    ],
)
def test_the_refusal_names_the_kind_of_correction_chosen(
    repos: Repos, *, operation: PinnedAuthorityOperation, kind: FilingDeclarationKind, named: str, other: str
) -> None:
    bucket_id, record_id = _unconfirmed_pending(repos, operation=operation)

    with pytest.raises(AmendmentEvidenceMissingError) as refused:
        _amend(bucket_id, record_id, "1700", kind, operation=operation, clock=T3)

    words = resolve_error_message(refused.value, locale=OutputLanguage.ES.value)
    assert named in words
    assert other not in words
    assert "complementar " not in words
