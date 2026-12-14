"""Production composition helpers for submission preflight tests."""

from __future__ import annotations

from datetime import UTC, datetime
from functools import cache

from pydantic import SecretStr

from cadrumo.adapters.persistence.storage.certificate_secret_backend import build_certificate_secret_backend
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports

from ......application.auth.providers import AuthProvider, select_provider
from ......application.modelo.workflow_gate import build_revision_deadline_window_checker
from ......core.auth_provider import AuthProviderKind
from ......core.config import Settings
from ......core.period import Period
from ......domain.calculations.registry.authority import PinnedAuthorityOperation
from ......domain.calculations.registry.schema_references import RegistrySnapshotRef
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope, open_ended_revision
from ......domain.contribuyente.entity_type import EntityType
from ......domain.contribuyente.renta_codes import FiscalResidency
from ......domain.deadlines.engine import DeadlineEngine
from ......domain.deadlines.models import (
    IrpfEstimationRegime,
    IrpfIncomeCategory,
    IVARegime,
    ModeloEnrollment,
    TaxpayerProfile,
)
from ......domain.filing.schema import ModeloDraft, ModeloValidationFinding, registry_schema_version
from ......domain.submission.models import ModeloDraftStatus
from ......domain.submission.protocols import DeadlineWindowChecker

_FILING_YEAR = filing_year_envelope().horizon
_REVISION_ID = open_ended_revision("130").id
_DRAFT_TIME = datetime(_FILING_YEAR, 4, 10, 12, 0, tzinfo=UTC)


_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()


def modelo_draft(
    *,
    status: ModeloDraftStatus = ModeloDraftStatus.APROBADO,
    findings: tuple[ModeloValidationFinding, ...] = (),
) -> ModeloDraft:
    """Build a real filing-domain draft at a stable registry coordinate."""
    return ModeloDraft(
        draft_id="submission-preflight-draft",
        modelo="130",
        period=Period.from_year_and_code(_FILING_YEAR, "1T"),
        profile_tax_id="X0001500M",
        subject_tax_id="X0001500M",
        snapshot_ref=RegistrySnapshotRef(
            modelo="130",
            revision_id=_REVISION_ID,
            modelo_year=_FILING_YEAR,
            period="1T",
        ),
        status=status,
        values=(),
        findings=findings,
        created_at=_DRAFT_TIME,
        updated_at=_DRAFT_TIME,
        schema_version=registry_schema_version(modelo="130", revision_id=_REVISION_ID),
    )


@cache
def deadline_checker(operation: PinnedAuthorityOperation) -> DeadlineWindowChecker:
    """Return the production registry-backed filing-window adapter."""
    profile = TaxpayerProfile(
        tax_id="X0001500M",
        # An autónomo en estimación directa: without these facts no
        # Modelo 130 obligation exists to be checked.
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_normal"),
        iva_regime=IVARegime("GENERAL"),
        has_employees=False,
        pays_professionals_with_retencion=False,
        art109_activity_income_withholding_ge_70pct=False,
        pays_rent_with_retencion=False,
        does_intracomunitario=False,
        bienes_extranjero_above_threshold=False,
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
        enrollment=ModeloEnrollment(large_company=False),
    )
    return build_revision_deadline_window_checker(profile=profile, engine=DeadlineEngine(authority=operation))


def clave_movil_provider(*, identity: str | None, operation: PinnedAuthorityOperation) -> AuthProvider:
    """Select the real Cl@ve Móvil provider for a configured or empty identity."""
    settings = Settings(
        cadrumo_auth_provider=AuthProviderKind.CLAVE_MOVIL,
        cadrumo_clave_movil_dni_nie=SecretStr(identity or ""),
    )
    return select_provider(
        AuthProviderKind.CLAVE_MOVIL,
        settings=settings,
        operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        certificate_secret_backend_factory=build_certificate_secret_backend,
        operation=operation,
    )
