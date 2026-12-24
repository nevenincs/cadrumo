"""Real CLI roundtrip for ordinary Modelo 303 evidence authoring through the profile worker."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol
from uuid import UUID

import pytest
from click.testing import Result

from cadrumo.adapters.outbound.fx.tests.recorded_ecb_rates import recorded_ecb_rate_provider
from cadrumo.adapters.persistence.profile.calculation_observations import IvaWalletDecisionRepository
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    bound_test_profile_record,
    open_test_profile_session,
    upsert_test_profile_facts,
)
from cadrumo.application.aggregation.tests.ledger_transaction_support import iva_transaction
from cadrumo.application.invoices.catalogue_creation import build_catalogue_invoice
from cadrumo.application.modelo.metadata_read_operation import MODELO_WORK_METADATA_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.revision_selection_operation import MODELO_WORK_REVISION_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.work_create_operation import MODELO_WORK_CREATE_OPERATION_DEFINITION_ID
from cadrumo.application.user_profile.tests.persona_profile_facts import directa_normal_tax_id
from cadrumo.application.user_profile.tests.profile_values import complete_profile_facts
from cadrumo.core.errors.error_codes import ErrorCategory, get_error_exit_code
from cadrumo.core.iva_deduction_fact import IvaDeductionFactKind
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import operated_revisions
from cadrumo.domain.calculations.registry.tests.published_authority import (
    published_snapshot,
)
from cadrumo.domain.invoices.service import link_transaction
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.iva.schema import InvoiceKind, IvaCategory
from cadrumo.domain.iva_compensation.reconciliation import IvaCompensationReconciliationDecision
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.models import TransactionCatalogue
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact
from cadrumo.entrypoints.cli.tests.modelo_work_scenarios import operator_profile_facts
from cadrumo.entrypoints.cli.tests.ordinary_m303_scenarios import OrdinaryM303SecureEvidence, joint_return_options
from cadrumo.tests.cli_envelope import require_error_document, unwrap_schema_envelope

from .native_api_cli_support import NativeApiCliSession, native_api_cli_session, operation_lifecycle_scope
from .test_runtime_invoice_add import password_profile_session

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
]

# The newest exercise the registry authors a closed Modelo 303 design for: every
# quarter of it has an authored window, so both its first and its terminal quarter
# can be authored here.
_EXERCISE = max(revision.valid_from.year for revision in operated_revisions("303") if revision.valid_to is not None)
_PERIOD = Period.from_year_and_code(_EXERCISE, "1T")
_WALLET_DECIDED_AT = datetime(_EXERCISE, 4, 1, 10, tzinfo=UTC)
# The newest closed-design exercise whose last quarter has already ended: an attestation is
# observed from the day after the period closes, and a future observation is refused.
_ATTESTABLE_EXERCISE = max(
    revision.valid_from.year
    for revision in operated_revisions("303")
    if revision.valid_to is not None and date(revision.valid_from.year + 1, 1, 1) <= datetime.now(UTC).date()
)


class _Seed(Protocol):
    def __call__(self, bucket_id: str, /, *, operation: PinnedAuthorityOperation) -> str | None: ...


def _ordinary_m303_profile_facts(activity_year: int) -> dict[str, str]:
    """Reuse the application readiness baseline with the CLI's activity fact for the exercise."""
    facts = operator_profile_facts(activity_start_date=f"{activity_year}-01-01")
    return facts


_OPERATIONS = frozenset(
    {
        MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
        MODELO_WORK_METADATA_OPERATION_DEFINITION_ID,
        MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
        MODELO_WORK_REVISION_OPERATION_DEFINITION_ID,
    }
)


def _no_sources(_bucket_id: str, /, *, operation: PinnedAuthorityOperation) -> None:
    return None


def _operator_session(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    seed: _Seed = _no_sources,
    *,
    invoke_cli: Callable[..., Result],
    activity_year: int = _EXERCISE,
) -> AbstractContextManager[NativeApiCliSession[str | None]]:
    """Complete the ordinary Modelo 303 operator, seed its sources and serve its native worker."""

    def prepare(profile_id: UUID, root: Path) -> str | None:
        facts = complete_profile_facts(
            authority_operation.profile_schema(),
            tuple(
                UserProfileFact(path=path, value=value)
                for path, value in _ordinary_m303_profile_facts(activity_year).items()
            ),
        )
        populated = upsert_test_profile_facts(profile_id, facts, root=root)
        with bound_test_profile_record(profile_id, root=root) as repository:
            ready = repository.complete_setup(
                profile_id,
                expected_revision=populated.record_revision,
                expected_content_digest=populated.content_digest,
                authority=authority_operation,
            )
        assert ready.setup_state is ProfileSetupState.COMPLETE
        return seed(str(profile_id), operation=authority_operation)

    return native_api_cli_session(
        tmp_path,
        invoke_cli=invoke_cli,
        scope_for_destination=operation_lifecycle_scope(_OPERATIONS),
        prepare_profile=prepare,
    )


def _seed_ledger_and_wallet(
    bucket_id: str, /, *, purchase_deduction_fact_kind: str = "domestic_current", operation: PinnedAuthorityOperation
) -> str:
    """Persist the minimum linked IVA evidence and the canonical zero wallet decision.

    ``purchase_deduction_fact_kind`` exists so one case can declare a deduction
    the purchase cannot bear while every other seeded fact stays identical to the
    passing calculation above it. A separately built fixture would have let the
    two drift, and the assertion is precisely that this one field decides the
    outcome.

    Returns the purchase's ledger id, so a refusal can be attributed to the row
    that caused it rather than to any row.
    """
    with bundled_indexed_authority().operation() as operation:
        purchase_invoice = build_catalogue_invoice(
            bucket_id=bucket_id,
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Proveedor de prueba SL",
            counterparty_tax_id="B00010157",
            counterparty_country="ES",
            invoice_number=f"REC-{_EXERCISE}-1T",
            issued_at=date(_EXERCISE, 2, 15),
            taxable_base=Decimal("50.00"),
            iva_rate=Decimal("21"),
            # An invoice without its IVA category counts under no regime and holds the period.
            iva_category=IvaCategory("domestic_general"),
            currency="EUR",
            rate_provider=recorded_ecb_rate_provider(),
            operation=operation,
        )
    sale = iva_transaction(
        f"ordinary-{_EXERCISE}-sale",
        direction=TransactionDirection.INCOMING,
        amount=Decimal("121.00"),
        taxable_base=Decimal("100.00"),
        iva_amount=Decimal("21.00"),
        booked_date=date(_EXERCISE, 2, 15),
    )
    purchase = iva_transaction(
        f"ordinary-{_EXERCISE}-purchase",
        direction=TransactionDirection.OUTGOING,
        amount=Decimal("60.50"),
        taxable_base=Decimal("50.00"),
        iva_amount=Decimal("10.50"),
        booked_date=date(_EXERCISE, 2, 15),
    ).model_copy(
        update={
            "purchase_invoice_evidence_id": purchase_invoice.invoice_id,
            "invoice_id": purchase_invoice.invoice_id,
            "deduction_fact_kind": IvaDeductionFactKind.from_registry(purchase_deduction_fact_kind),
        }
    )
    invoice_catalogue = link_transaction(
        build_invoice_catalogue((purchase_invoice,)),
        purchase_invoice.invoice_id,
        purchase.transaction_id,
    )
    snapshot_ref = published_snapshot("303", filing_year=_EXERCISE, period="1T").snapshot_ref

    with open_test_profile_session(bucket_id):
        TransactionCatalogueRepository(bucket_id=bucket_id).save(
            TransactionCatalogue.from_transactions((sale, purchase), authority=operation), operation=operation
        )
        InvoiceCatalogueRepository(bucket_id=bucket_id).save(invoice_catalogue, operation=operation)
        with bundled_indexed_authority().operation() as operation:
            IvaWalletDecisionRepository(operation=operation).save_decision(
                IvaCompensationReconciliationDecision(
                    taxpayer_nif=directa_normal_tax_id(),
                    target_year=_EXERCISE,
                    target_period=_PERIOD,
                    target_registry_snapshot_ref=snapshot_ref,
                    source_registry_snapshot_refs=(),
                    selected_authority="aeat_wallet",
                    selected_amount=Decimal("0.00"),
                    wallet_amount=Decimal("0.00"),
                    local_recurrence_amount=None,
                    override_amount=None,
                    divergence="match",
                    blocked=False,
                    stale_wallet=False,
                    reason_identity="first_period_zero_aeat_wallet",
                    wallet_captured_at=_WALLET_DECIDED_AT,
                    decided_at=_WALLET_DECIDED_AT,
                )
            )
    return purchase.transaction_id


def _create_m303_work_unit(session: NativeApiCliSession[str | None], period: str, *, year: int = _EXERCISE) -> str:
    created = session.invoke_password(
        "app", "modelo", "work", "create", "--modelo", "303", "--year", str(year), "--period", period
    )
    assert created.exit_code == 0, f"{created.output}\n{session.runtime_failure_observations!r}"
    work_unit_id = unwrap_schema_envelope(created.output)["work_unit_id"]
    assert isinstance(work_unit_id, str)
    return work_unit_id


def _calculate(session: NativeApiCliSession[str | None], work_unit_id: str, *options: str) -> Result:
    return session.invoke_password("app", "modelo", "work", "calculate", work_unit_id, *options)


def test_work_calculate_persists_ordinary_first_quarter_evidence_from_the_joint_return_answer_alone(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli: Callable[..., Result],
) -> None:
    """1T asks only the joint-return election, so the CLI persists evidence without any attestation."""
    with _operator_session(
        tmp_path, authority_operation, _seed_ledger_and_wallet, invoke_cli=run_cadrumo_cli
    ) as session:
        work_unit_id = _create_m303_work_unit(session, "1T")

        calculated = _calculate(session, work_unit_id, *joint_return_options(joint_return_elected=True))
        assert calculated.exit_code == 0, calculated.output
        revision_id = unwrap_schema_envelope(calculated.output)["calculation_revision_id"]
        assert isinstance(revision_id, str)

        with password_profile_session(session.profile_id, authority_operation):
            persisted = (
                CalculationRevisionCatalogueRepository().load(operation=authority_operation).revisions[revision_id]
            )

    evidence = persisted.filing_instance_evidence
    assert evidence is not None
    assert evidence.m303.period == _PERIOD
    assert evidence.m303.joint_return_elected is True
    assert evidence.m303.annual_volume_nonzero is None
    assert evidence.m303.insolvency is None
    assert evidence.m303.exonerado_390 is None
    assert evidence.m303.regimen_simplificado.scope_decision.is_not_claimed is True
    assert evidence.m303.regimen_simplificado.rows.activities == ()
    assert evidence.m303.regimen_simplificado.calculation_result.activities == ()


def test_work_calculate_refuses_a_purchase_whose_declared_deduction_is_inadmissible(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli: Callable[..., Result],
) -> None:
    """The same 1T calculation, with the purchase declaring a deduction it cannot bear.

    ``domestic_investment`` names a bien de inversión and requires a reciprocal
    register asset identity the row does not carry, so the deduction has no
    authority. The ledger preflight, the earliest owner of that check, refuses with
    its registered refusal before any aggregate is built. It must name the ledger
    row and the typed reason, so the person knows which field to correct, and no
    calculated cuota is reached.
    """

    def seed(bucket_id: str, /, *, operation: PinnedAuthorityOperation) -> str:
        return _seed_ledger_and_wallet(
            bucket_id, purchase_deduction_fact_kind="domestic_investment", operation=operation
        )

    with _operator_session(tmp_path, authority_operation, seed, invoke_cli=run_cadrumo_cli) as session:
        purchase_id = session.prepared
        work_unit_id = _create_m303_work_unit(session, "1T")

        refused = _calculate(session, work_unit_id, *joint_return_options(joint_return_elected=True))

    assert refused.exit_code == get_error_exit_code(ErrorCategory.REFUSED), refused.output
    error = require_error_document(refused.output)["error"]
    assert isinstance(error, dict)
    assert error["code"] == "REFUSED_MODELO_LEDGER_PREFLIGHT_BLOCKED", refused.output
    context = error["context"]
    assert isinstance(context, dict)
    assert context["reason"] == "inadmissible_deduction_classification", refused.output
    # The words name the movement the person knows by date, description and signed
    # amount; its identity is the refusal evidence the open-movement door is bound
    # to, never the rendered context.
    assert context["movement_description"] == f"ledger row ordinary-{_EXERCISE}-purchase"
    assert context["movement_date"] == f"15 feb {_EXERCISE}"
    assert context["movement_amount"] == "\u221260,50\u00a0\u20ac"
    assert "transaction_id" not in context
    (evidence,) = error["action"]["evidence"]
    assert evidence["values"]["transaction_id"] == purchase_id
    assert evidence["values"]["reason_code"] == "inadmissible_deduction_classification"
    assert evidence["values"]["work_unit_id"] == work_unit_id
    assert evidence["values"]["modelo"] == "303"
    assert evidence["values"]["period"] == "1T"
    assert evidence["values"]["year"] == _EXERCISE
    # The door reclassifies the row the refusal names, with that row bound, so
    # it runs as served rather than asking which movement is meant.
    action = error["action"]
    assert action["failed_condition_id"] == "modelo.work.calculate.ledger_preflight.ready"
    assert action["action"]["action_id"] == "operator.ledger.classify.movement"
    assert action["action"]["target_command_key"] == "ledger.classify"
    bound = {item["argument_name"]: item["value"] for item in action["argument_bindings"]}
    assert bound == {"transaction_id": purchase_id}
    assert action["missing_argument_names"] == []


def test_work_calculate_refuses_an_attestation_the_period_does_not_ask(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli: Callable[..., Result],
) -> None:
    """A 1T calculation that supplies attestation identifiers is refused before custody, not silently ignored."""
    with _operator_session(tmp_path, authority_operation, invoke_cli=run_cadrumo_cli) as session:
        work_unit_id = _create_m303_work_unit(session, "1T")

        refused = _calculate(
            session,
            work_unit_id,
            *OrdinaryM303SecureEvidence(attachment_id="a" * 64, sha256="a" * 64).calculate_options(),
        )

    assert refused.exit_code == 2, refused.output
    assert "exonerado_390_attestation_outside_last_period" in refused.output, refused.output


def test_work_calculate_refuses_the_last_quarter_without_an_attestation(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli: Callable[..., Result],
) -> None:
    """4T asks the Modelo 390 exemption, so the joint-return answer alone is refused."""
    with _operator_session(tmp_path, authority_operation, invoke_cli=run_cadrumo_cli) as session:
        work_unit_id = _create_m303_work_unit(session, "4T")

        refused = _calculate(session, work_unit_id, *joint_return_options(joint_return_elected=False))

    assert refused.exit_code == 2, refused.output
    assert "m303_filing_evidence.exonerado_390_attestation_missing" in refused.output, refused.output
    error = require_error_document(refused.output)["error"]
    assert isinstance(error, dict)
    assert error["code"] == "REFUSED_MODELO_M303_FILING_EVIDENCE"
    context = error["context"]
    assert isinstance(context, dict)
    assert context["period"] == "4T"
    assert context["exonerado_390_attestation_present"] == "false"
    assert context["filing_year"] == str(_EXERCISE)
    assert "390" in error["message"] and "attest-m303-exonerado-390" not in error["message"]
    assert "operator.modelo.work.attest_m303_exonerado_390" in refused.output


def test_the_last_quarter_calculates_once_the_refusal_remedy_is_run_as_written(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli: Callable[..., Result],
) -> None:
    """The refusal says to attest and retry; the same calculate then reads the recorded attestation itself."""
    observed_at = datetime(_ATTESTABLE_EXERCISE + 1, 1, 1, 12, tzinfo=UTC).isoformat()
    with _operator_session(
        tmp_path, authority_operation, invoke_cli=run_cadrumo_cli, activity_year=_ATTESTABLE_EXERCISE
    ) as session:
        work_unit_id = _create_m303_work_unit(session, "4T", year=_ATTESTABLE_EXERCISE)
        answers = joint_return_options(joint_return_elected=False)
        refused = _calculate(session, work_unit_id, *answers)
        assert "m303_filing_evidence.exonerado_390_attestation_missing" in refused.output, refused.output

        attested = session.invoke_password(
            *("app", "modelo", "work", "attest-m303-exonerado-390", "--year", str(_ATTESTABLE_EXERCISE)),
            *("--period", "4T", "--observed-at", observed_at),
        )
        assert attested.exit_code == 0, attested.output
        attachment_id = unwrap_schema_envelope(attested.output)["attachment_id"]
        # The fourth quarter also carries the third's VAT balance; state it so the retry has every answer.
        seeded = session.invoke_password(
            *("app", "modelo", "iva-wallet", "seed", "--filing-year", str(_ATTESTABLE_EXERCISE)),
            *("--period", "3T", "--amount", "0", "--confirm"),
        )
        assert seeded.exit_code == 0, seeded.output

        calculated = _calculate(session, work_unit_id, *answers)
        assert calculated.exit_code == 0, f"{calculated.output}\n{session.runtime_failure_observations!r}"
        revision_id = unwrap_schema_envelope(calculated.output)["calculation_revision_id"]
        assert isinstance(revision_id, str)

        with password_profile_session(session.profile_id, authority_operation):
            persisted = (
                CalculationRevisionCatalogueRepository().load(operation=authority_operation).revisions[revision_id]
            )

    evidence = persisted.filing_instance_evidence
    assert evidence is not None
    exonerado_390 = evidence.m303.exonerado_390
    assert exonerado_390 is not None
    assert exonerado_390.applicable is False
    assert exonerado_390.applicability_reference.reference == f"attachment:{attachment_id}:{attachment_id}"


def test_aggregate_of_a_calculated_quarter_names_why_it_is_refused_not_a_profile_access_refusal(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli: Callable[..., Result],
) -> None:
    """The same secret that admits calculate admits aggregate, which then says what it refuses and why."""
    with _operator_session(
        tmp_path, authority_operation, _seed_ledger_and_wallet, invoke_cli=run_cadrumo_cli
    ) as session:
        work_unit_id = _create_m303_work_unit(session, "1T")
        calculated = _calculate(session, work_unit_id, *joint_return_options(joint_return_elected=True))
        assert calculated.exit_code == 0, calculated.output

        aggregated = session.invoke_password(
            "app", "modelo", "aggregate", "--modelo", "303", "--year", str(_EXERCISE), "--period", "1T"
        )

    assert aggregated.exit_code != 0, aggregated.output
    error = json.loads(aggregated.output)["error"]
    # The aggregate command does not serve Modelo 303; its own refusal says so.
    assert error["code"] == "REFUSED_FINANCIAL_AGGREGATION_UNSUPPORTED_MODELO", aggregated.output
    assert error["context"]["modelo"] == "303"
    assert error["context"]["period"] == "1T"
    assert error["context"]["reason"] == "unsupported_modelo"
