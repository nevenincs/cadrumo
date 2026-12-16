"""CLI reproduction for the M100 work-retention credit a payer certificate records."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.profile.tests.retencion_soportada_seed import seed_payer_certificate
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    bound_test_profile_record,
    upsert_test_profile_facts,
)
from cadrumo.application.calculations.observations_repository import APP_FILING_SOURCE_KIND
from cadrumo.application.modelo.metadata_read_operation import MODELO_WORK_METADATA_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.work_create_operation import MODELO_WORK_CREATE_OPERATION_DEFINITION_ID
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from cadrumo.application.user_profile.tests.profile_values import complete_profile_facts
from cadrumo.core.retencion_soportada import RetencionSoportadaClase
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.bindings import RegistryModeloObservation
from cadrumo.domain.calculations.registry.tests.authored_editions import newest_authored_edition
from cadrumo.domain.calculations.registry.tests.published_authority import (
    published_snapshot,
)
from cadrumo.domain.calculations.registry.tests.registry_observations import registry_grounded_observations
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact
from cadrumo.tests.cli_envelope import unwrap_schema_envelope

from .native_api_cli_support import native_api_cli_session, operation_lifecycle_scope

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
]

# The newest Modelo 100 edition the registry authors; its prior-year carry reads the
# edition before it.
_REVIEWED_EDITION = newest_authored_edition("100")

_CAPTURED_AT = datetime(2026, 6, 29, 12, 0, tzinfo=UTC)

#: The withholding the synthetic payer's certificate states.
_CERTIFIED_RETENCION = Decimal("4200")


_M100_PROFILE_FACTS = persona_facts_beneath(
    (
        UserProfileFact(path="identity.tax_id", value="12345678Z"),
        UserProfileFact(path="identity.name", value="Ana"),
        UserProfileFact(path="identity.surnames", value="Retenciones"),
        UserProfileFact(path="activities.description", value="economic activity"),
        # Activity and salary: the certificate below credits 0596, and the declared categories prove
        # the capital mobiliario and ganancia patrimonial credits zero. The activity's IAE epigraph is
        # not an urban-rental group, so the rental-activity credit in 0598 is a proven zero too; a
        # later fact replaces the general-regime default categories.
        UserProfileFact(path="taxpayer_type.irpf_income_categories", value="actividad_economica,trabajo"),
        UserProfileFact(path="activities.iae_epigraph", value="844"),
        UserProfileFact(path="censo.activity_start_date", value=date(_REVIEWED_EDITION - 5, 1, 1)),
        UserProfileFact(path="renta_taxpayer.birth_date", value=date(_REVIEWED_EDITION - 45, 3, 15)),
        UserProfileFact(path="renta_taxpayer.sex", value="H"),
        UserProfileFact(path="renta_taxpayer.marital_status", value="1"),
        UserProfileFact(path="renta_taxpayer.marriage_full_year", value=False),
        UserProfileFact(path="renta_taxpayer.marriage_month_start", value=Decimal("0")),
        UserProfileFact(path="renta_taxpayer.marriage_month_end", value=Decimal("0")),
        UserProfileFact(path="renta_filing.declaration_type", value="1"),
        UserProfileFact(path="renta_family.minor_children_in_unit", value=False),
        UserProfileFact(path="renta_family.descendants_eu_eea_deduction", value=False),
        UserProfileFact(path="provenance.source", value="manual_cli"),
    )
)


_OPERATIONS = frozenset(
    {
        MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
        MODELO_WORK_METADATA_OPERATION_DEFINITION_ID,
        MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
    }
)


def _prepare_m100_profile(profile_id: UUID, root: Path, authority_operation: PinnedAuthorityOperation) -> None:
    """Complete the enrolled taxpayer and persist canonical prior-year carry evidence."""
    facts = complete_profile_facts(authority_operation.profile_schema(), _M100_PROFILE_FACTS)
    populated = upsert_test_profile_facts(profile_id, facts, root=root)
    with bound_test_profile_record(profile_id, root=root) as repository:
        ready = repository.complete_setup(
            profile_id,
            expected_revision=populated.record_revision,
            expected_content_digest=populated.content_digest,
            authority=authority_operation,
        )
    assert ready.setup_state is ProfileSetupState.COMPLETE
    _seed_prior_year_zero_carry(profile_id)
    seed_payer_certificate(
        operation=authority_operation,
        taxpayer_tax_id="12345678Z",
        ejercicio=_REVIEWED_EDITION,
        payer_tax_id="B00010082",
        income_class=RetencionSoportadaClase.TRABAJO,
        retencion=_CERTIFIED_RETENCION,
        importe_integro_dinerario=Decimal("32000"),
    )


#: The boxes of the earlier Modelo 100 the current declaration's carries read: the negative general
#: bases still pending (1384, 1387, 1390, 1391) and the negative savings balances of gains and losses
#: (1263, 1266, 1269, 1270) and of capital income (1276, 1279, 1282, 1283). The seeded earlier return
#: shows each as zero, so every carry is settled by that return rather than by a typed value.
_PRIOR_YEAR_CARRY_SOURCE_BOXES = (
    "1384",
    "1387",
    "1390",
    "1391",
    "1263",
    "1266",
    "1269",
    "1270",
    "1276",
    "1279",
    "1282",
    "1283",
)


def _seed_prior_year_zero_carry(profile_id: UUID) -> None:
    repository = CalculationObservationRepository(bucket_id=str(profile_id))
    with bundled_indexed_authority().operation() as operation:
        repository.save(
            repository.prepare_observation_envelope(
                RegistryModeloObservation(
                    modelo="100",
                    filing_year=_REVIEWED_EDITION - 1,
                    period="0A",
                    observations=registry_grounded_observations(
                        modelo="100",
                        filing_year=_REVIEWED_EDITION - 1,
                        period="0A",
                        casilla_values=dict.fromkeys(_PRIOR_YEAR_CARRY_SOURCE_BOXES, Decimal("0")),
                    ),
                ),
                source_kind=APP_FILING_SOURCE_KIND,
                captured_at=_CAPTURED_AT,
                stamped_revision_id=str(
                    published_snapshot("100", filing_year=_REVIEWED_EDITION - 1, period="0A").revision.id
                ),
                operation=operation,
            )
        )


def test_m100_cli_salary_certificate_retenciones_populates_0596(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli,
) -> None:
    """Real CLI reproduction: the payer's recorded certificate credits 0596."""
    with native_api_cli_session(
        tmp_path,
        scope_for_destination=operation_lifecycle_scope(_OPERATIONS),
        prepare_profile=lambda profile_id, root: _prepare_m100_profile(profile_id, root, authority_operation),
        invoke_cli=run_cadrumo_cli,
    ) as session:
        created = session.invoke_password(
            "app",
            "modelo",
            "work",
            "create",
            "--modelo",
            "100",
            "--year",
            str(_REVIEWED_EDITION),
            "--period",
            "0A",
            "--revision",
            str(_REVIEWED_EDITION),
        )
        assert created.exit_code == 0, f"{created.output}\n{session.runtime_failure_observations!r}"
        work_unit_id = unwrap_schema_envelope(created.output)["work_unit_id"]
        assert isinstance(work_unit_id, str) and work_unit_id, created.output
        result = session.invoke_password(
            "app",
            "modelo",
            "work",
            "calculate",
            work_unit_id,
            "--casilla",
            "0102=9600",
            "--relation",
            "renta-modelo-130-pagos-fraccionados=0",
            "--relation",
            "renta-modelo-131-pagos-fraccionados=0",
        )

    assert result.exit_code == 0, result.output
    payload = unwrap_schema_envelope(result.output)
    assert Decimal(payload["casilla_values"]["0596"]) == _CERTIFIED_RETENCION
    assert Decimal(payload["casilla_values"]["0609"]) == _CERTIFIED_RETENCION
