"""CLI reproduction: a Modelo 130 later quarter whose earlier quarter was filed outside the application.

The pagos fraccionados of the earlier quarters are deducted (RIRPF art. 110.3.c),
so box 05 carries what the earlier Modelo 130 returns of the ejercicio paid. The
person's word on what was actually filed decides that carry:

* with no earlier return in the profile, ``attest-prior-value --yes`` records
  the stated figures and the quarter calculates on them; unconfirmed, the JSON
  says why nothing was recorded;
* with the earlier quarter recorded here as presented with other figures, the
  statement is refused under its own catalogue code naming that return, and its
  door records the return the AEAT holds on that declaration's filing chain;
  the later quarter then carries the filed figures.

Box 13 reduces the instalment by the previous year's net income from economic
activities (RIRPF art. 110.3.c; Modelo 130 instructions, casilla 13), which the
Modelo 100 of that year states. The reduction applies only when that income was
at most 12.000 euros, so with it unstated the reduction is left out: box 13 is
zero, boxes 14, 17 and 19 are worked out on that safe side, and one note says
the reduction was not applied and opens the statement of the income. Once
stated, box 13 carries its reduction.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    bound_test_profile_record,
    upsert_test_profile_facts,
)
from cadrumo.application.modelo.filing_record_import_contracts import (
    MODELO_FILING_RECORD_IMPORT_OPERATION_DEFINITION_ID,
)
from cadrumo.application.modelo.metadata_read_operation import MODELO_WORK_METADATA_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.operation_shared import (
    MODELO_EDIT_APPLY_OPERATION_DEFINITION_ID,
    MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
)
from cadrumo.application.modelo.work_create_operation import MODELO_WORK_CREATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.workbench_operations import (
    MODELO_EDIT_PREFLIGHT_OPERATION_DEFINITION_ID,
    MODELO_WORK_FORM_OPERATION_DEFINITION_ID,
)
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_fact_strings
from cadrumo.application.user_profile.tests.profile_values import complete_profile_facts
from cadrumo.core.time.clock import today_madrid
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.published_authority import (
    published_selected_revision_id,
    published_supported_filing_years,
)
from cadrumo.domain.modelos.calculation_revision import CalculationRevisionCatalogue, CalculationRevisionState
from cadrumo.domain.modelos.filing_record import (
    AeatConfirmationState,
    FilingDeclarationKind,
    FilingOrigin,
    ModeloRecord,
    ModeloRecordCatalogue,
    derive_filing_record_id,
)
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact
from cadrumo.entrypoints.tests import modelo_operation_test_support
from cadrumo.tests.cli_envelope import unwrap_schema_envelope

from .native_api_cli_support import native_api_cli_session, operation_lifecycle_scope

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
]

_PRIOR_PAYMENTS = "modelo-130-pagos-fraccionados-anteriores"
_PRIOR_NEGATIVES = "modelo-130-resultados-negativos-anteriores"
_STATED_PAYMENTS = Decimal("412.50")
_FILED_PAYMENTS = Decimal("300.00")
_ATTEST_COMMAND = "modelo.work.attest_prior_value"
_PRIOR_YEAR_INCOME = "irpf.previous_year_economic_activity_net_income"
_STATED_INCOME = Decimal("8000.00")

_OPERATIONS = frozenset(
    {
        MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
        MODELO_WORK_METADATA_OPERATION_DEFINITION_ID,
        MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
        MODELO_WORK_FORM_OPERATION_DEFINITION_ID,
        MODELO_EDIT_PREFLIGHT_OPERATION_DEFINITION_ID,
        MODELO_EDIT_APPLY_OPERATION_DEFINITION_ID,
        MODELO_FILING_RECORD_IMPORT_OPERATION_DEFINITION_ID,
    }
)


def _filing_year() -> int:
    """The latest supported filing year that has begun, read from the registry envelope."""
    supported = published_supported_filing_years()
    assert supported is not None
    return max(year for year in supported.years if year <= today_madrid().year)


def _prepare_profile(profile_id: UUID, root: Path, authority_operation: PinnedAuthorityOperation) -> None:
    """Complete the canonical natural-person taxpayer, who holds no Modelo 130 of the ejercicio here."""
    facts = complete_profile_facts(
        authority_operation.profile_schema(),
        tuple(UserProfileFact(path=path, value=value) for path, value in persona_fact_strings().items()),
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


def _present_first_quarter_locally(profile_id: UUID, authority_operation: PinnedAuthorityOperation) -> tuple[str, int]:
    """A first quarter calculated here and recorded as presented here, AEAT confirmation pending."""
    revision_id, _ = modelo_operation_test_support.seeded_modelo_verification_report(
        profile_id, operation=authority_operation
    )
    calculations = CalculationRevisionCatalogueRepository()
    catalogue = calculations.load(operation=authority_operation)
    revision = catalogue.get(revision_id)
    assert revision is not None
    filed_at = datetime.now(UTC)
    actor = "synthetic-local-filing"
    calculations.save(
        CalculationRevisionCatalogue(
            revisions={
                **catalogue.revisions,
                revision_id: revision.model_copy(
                    update={"state": CalculationRevisionState.PRESENTADO, "filed_at": filed_at, "filed_by": actor}
                ),
            }
        ),
        operation=authority_operation,
    )
    unit_id = revision.work_unit_id
    unit = WorkUnitCatalogueRepository().load().get(unit_id)
    assert unit is not None
    filing_id = derive_filing_record_id(work_unit_id=unit_id, calculation_revision_id=revision_id, filed_by=actor)
    records = ModeloRecordCatalogueRepository()
    current = records.load(operation=authority_operation)
    records.save(
        ModeloRecordCatalogue(
            records={
                **current.records,
                filing_id: ModeloRecord(
                    filing_record_id=filing_id,
                    work_unit_id=unit_id,
                    calculation_revision_id=revision_id,
                    bucket_id=str(profile_id),
                    modelo=unit.modelo,
                    filing_year=unit.filing_year,
                    period=unit.period,
                    filed_at=filed_at,
                    filed_by=actor,
                    origin=FilingOrigin.LOCAL,
                    confirmation=AeatConfirmationState.PENDIENTE,
                    declaration_kind=FilingDeclarationKind.ORIGINAL,
                ),
            }
        ),
        operation=authority_operation,
    )
    return unit_id, unit.filing_year


def _create(session: Any, filing_year: int, period: str) -> str:
    created = session.invoke_password(
        "app", "modelo", "work", "create",
        "--modelo", "130", "--year", str(filing_year), "--period", period,
        "--revision", published_selected_revision_id("130", filing_year=filing_year, period=period),
    )  # fmt: skip
    assert created.exit_code == 0, f"{created.output}\n{session.runtime_failure_observations!r}"
    work_unit_id = unwrap_schema_envelope(created.output)["work_unit_id"]
    assert isinstance(work_unit_id, str) and work_unit_id, created.output
    return work_unit_id


def _attest(session: Any, work_unit_id: str, binding_id: str, value: Decimal, *confirm: str) -> Any:
    return session.invoke_password(
        "app", "modelo", "work", "attest-prior-value", work_unit_id, binding_id, str(value), *confirm
    )


def _calculate(session: Any, work_unit_id: str) -> str:
    """The declaration's calculation output, recalculated from the figures it holds."""
    calculated = session.invoke_password("app", "modelo", "work", "calculate", work_unit_id)
    assert calculated.exit_code == 0, f"{calculated.output}\n{session.runtime_failure_observations!r}"
    output = calculated.output
    assert isinstance(output, str)
    return output


def _box_05(session: Any, work_unit_id: str) -> Decimal:
    """Box 05 of the declaration's calculation, recalculated from the figures it holds."""
    return Decimal(unwrap_schema_envelope(_calculate(session, work_unit_id))["casilla_values"]["05"])


def test_m130_cli_second_quarter_leaves_out_the_reduction_of_an_unstated_prior_income_and_applies_it_once_stated(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli,
) -> None:
    filing_year = _filing_year()
    with native_api_cli_session(
        tmp_path,
        scope_for_destination=operation_lifecycle_scope(_OPERATIONS),
        prepare_profile=lambda profile_id, root: _prepare_profile(profile_id, root, authority_operation),
        invoke_cli=run_cadrumo_cli,
    ) as session:
        work_unit_id = _create(session, filing_year, "2T")
        unconfirmed = _attest(session, work_unit_id, _PRIOR_PAYMENTS, _STATED_PAYMENTS)
        recorded = [
            _attest(session, work_unit_id, _PRIOR_PAYMENTS, _STATED_PAYMENTS, "--yes"),
            _attest(session, work_unit_id, _PRIOR_NEGATIVES, Decimal("0"), "--yes"),
        ]
        income_unstated = _calculate(session, work_unit_id)
        stated_income = _attest(session, work_unit_id, _PRIOR_YEAR_INCOME, _STATED_INCOME, "--yes")
        income_stated = _calculate(session, work_unit_id)

    assert unconfirmed.exit_code == 0, unconfirmed.output
    envelope = json.loads(unconfirmed.output)
    assert unwrap_schema_envelope(unconfirmed.output)["applied"] is False
    (notice,) = [item for item in envelope["notices"] if item["code"] == f"{_ATTEST_COMMAND}.confirmation_required"]
    assert notice["severity"] == "warning"
    assert "--yes" in notice["message"]
    for result in recorded:
        assert result.exit_code == 0, result.output
        assert unwrap_schema_envelope(result.output)["applied"] is True
    unstated = unwrap_schema_envelope(income_unstated)
    assert Decimal(unstated["casilla_values"]["05"]) == _STATED_PAYMENTS
    assert Decimal(unstated["casilla_values"]["13"]) == Decimal("0")
    assert {"14", "17", "19"} <= set(unstated["casilla_values"]), unstated["casilla_values"]
    assert not {row["casilla_id"] for row in unstated["unresolved_casillas"]} & {"13", "14", "15", "17", "19"}
    doors = [
        notice
        for notice in json.loads(income_unstated)["notices"]
        if notice.get("action") is not None
        and notice["action"]["action"]["action_id"] == "operator.modelo.work.attest_prior_value"
    ]
    assert len(doors) == 1, income_unstated
    assert doors[0]["severity"] != "error"
    assert "no se ha aplicado" in doors[0]["message"]
    assert "rendimiento neto de actividades económicas" in doors[0]["message"]
    bound = {item["argument_name"]: item for item in doors[0]["action"]["argument_bindings"]}
    assert bound["binding_id"]["value"] == _PRIOR_YEAR_INCOME
    assert bound["work_unit_id"]["value"] == work_unit_id
    assert bound["value"]["status"] == "missing"
    assert stated_income.exit_code == 0, stated_income.output
    stated = unwrap_schema_envelope(income_stated)
    # RIRPF art. 110.3.c: 100 euros a quarter where the prior year's net activity income was at most 9.000 euros.
    assert Decimal(stated["casilla_values"]["13"]) == Decimal("100")
    assert not {row["casilla_id"] for row in stated["unresolved_casillas"]} & {"13", "14", "17", "19"}


def test_m130_cli_statement_over_a_locally_presented_quarter_names_it_and_its_filed_figures_are_recorded(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli,
) -> None:
    def prepare(profile_id: UUID, _root: Path) -> tuple[str, int]:
        return _present_first_quarter_locally(profile_id, authority_operation)

    with native_api_cli_session(
        tmp_path,
        scope_for_destination=operation_lifecycle_scope(_OPERATIONS),
        prepare_profile=prepare,
        invoke_cli=run_cadrumo_cli,
    ) as session:
        first_quarter_id, filing_year = session.prepared
        work_unit_id = _create(session, filing_year, "2T")
        refused = _attest(session, work_unit_id, _PRIOR_PAYMENTS, _STATED_PAYMENTS, "--yes")
        imported = session.invoke_credential_reference(
            "app", "modelo", "filing-record", "import", first_quarter_id,
            "--evidence-kind", "aeat_csv_register",
            "--secrets-stdin",
            stdin=json.dumps({
                "evidence_reference_id": f"SYNTHETICCSV130{filing_year}1T",
                "casilla_values": f"07={_FILED_PAYMENTS}\n19={_FILED_PAYMENTS}",
            }),
        )  # fmt: skip
        assert imported.exit_code == 0, f"{imported.output}\n{session.runtime_failure_observations!r}"
        box_05 = _box_05(session, work_unit_id)

    assert refused.exit_code != 0, refused.output
    error = json.loads(refused.output)["error"]
    assert error["code"] == "REFUSED_MODELO_EDIT_PRIOR_VALUE_SOURCE_HELD", refused.output
    assert error["context"]["source"] == f"130 1T {filing_year}"
    assert error["action"]["action"]["action_id"] == "operator.modelo.filing_record.import", refused.output
    assert box_05 == _FILED_PAYMENTS


def test_m130_cli_statement_over_an_unfiled_first_quarter_draft_is_recorded_and_carried(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli,
) -> None:
    """A first quarter only calculated here is no return: the figures filed elsewhere are stated over it."""
    filing_year = _filing_year()
    with native_api_cli_session(
        tmp_path,
        scope_for_destination=operation_lifecycle_scope(_OPERATIONS),
        prepare_profile=lambda profile_id, root: _prepare_profile(profile_id, root, authority_operation),
        invoke_cli=run_cadrumo_cli,
    ) as session:
        first_quarter_id = _create(session, filing_year, "1T")
        first_quarter = unwrap_schema_envelope(_calculate(session, first_quarter_id))
        work_unit_id = _create(session, filing_year, "2T")
        recorded = [
            _attest(session, work_unit_id, _PRIOR_PAYMENTS, _FILED_PAYMENTS, "--yes"),
            _attest(session, work_unit_id, _PRIOR_NEGATIVES, Decimal("0"), "--yes"),
        ]
        box_05 = _box_05(session, work_unit_id)

    assert first_quarter["state"] == "borrador", first_quarter
    for result in recorded:
        assert result.exit_code == 0, result.output
        assert unwrap_schema_envelope(result.output)["applied"] is True, result.output
    assert box_05 == _FILED_PAYMENTS
