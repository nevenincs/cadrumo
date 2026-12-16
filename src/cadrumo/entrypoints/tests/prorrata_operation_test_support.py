"""Canonical encrypted-profile fixtures for prorrata operation conformance."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from ...adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from ...adapters.persistence.profile.tests.modelo_303_filed_disposition import modelo_303_filed_disposition
from ...application.calculations.observations_repository import CalculationObservationRepositoryProtocol
from ...application.operations.public_scalar import PublicDecimal
from ...application.prorrata_register.operation_requests import (
    PRORRATA_DECLARE_GROSS_OPERATION_DEFINITION_ID,
    PRORRATA_DECLARE_SECTOR_OPERATION_DEFINITION_ID,
    PRORRATA_ELECT_ESPECIAL_OPERATION_DEFINITION_ID,
    PRORRATA_ELECT_GENERAL_OPERATION_DEFINITION_ID,
    PRORRATA_LIST_OPERATION_DEFINITION_ID,
    PRORRATA_REMOVE_GROSS_OPERATION_DEFINITION_ID,
    PRORRATA_REVOKE_ESPECIAL_OPERATION_DEFINITION_ID,
    PRORRATA_SEED_OPERATION_DEFINITION_ID,
    PRORRATA_SEED_SECTOR_OPERATION_DEFINITION_ID,
    PRORRATA_SETTLE_SECTOR_OPERATION_DEFINITION_ID,
    ProrrataDeclareGrossRequest,
    ProrrataDeclareSectorRequest,
    ProrrataElectEspecialRequest,
    ProrrataElectGeneralRequest,
    ProrrataListRequest,
    ProrrataRemoveGrossRequest,
    ProrrataRevokeEspecialRequest,
    ProrrataSeedRequest,
    ProrrataSeedSectorRequest,
    ProrrataSettleSectorRequest,
)
from ...application.prorrata_register.ports import ProrrataRegisterRepositoryFactory
from ...application.prorrata_register.projection_contracts import (
    ProrrataEntryProjection,
    ProrrataFindingProjection,
    ProrrataGrossDeclarationProjection,
    ProrrataListedEntryProjection,
    ProrrataListProjection,
    ProrrataMutationProjection,
    ProrrataSectorDefinitionProjection,
    ProrrataSeedSourceProjection,
)
from ...application.prorrata_register.sector_lifecycle import (
    seed_sector_carried_definitive_from_register,
    settle_sector_definitive,
)
from ...application.prorrata_register.seed import (
    ProrrataPriorDefinitivaSeed,
    ProrrataSeedFinding,
    cross_check_prorrata_entry_against_observations,
    evaluate_carried_prior_definitiva_seed_from_observations,
)
from ...application.prorrata_register.service import ProrrataRegisterService
from ...application.prorrata_register.tests.provisional_override import record_aeat_autorizada
from ...core.casilla_id import CasillaId, validated_casilla_id
from ...core.modelo import Modelo
from ...core.operations import OperationEffect
from ...core.period import Period
from ...core.prorrata_register import (
    ProrrataProvisionalProvenance,
    ProrrataRegisterRegime,
)
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource, validating_governed_facts
from ...domain.calculations.registry.prorrata_register_catalogue import (
    carried_prior_definitiva_prorrata_provenance,
    especial_prorrata_register_regime,
    general_prorrata_register_regime,
    opcion_prorrata_transition,
    prorrata_sector_letters,
    revocacion_prorrata_transition,
)
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ...domain.calculations.registry.tests.provisional_catalogue import aeat_autorizada_prorrata_provenance
from ...domain.calculations.registry.tests.registry_observations import registry_grounded_modelo_observation
from ...domain.prorrata_register.register import (
    ProrrataEspecialTransitionEvidence,
    ProrrataOperatorGrossDeclaration,
    ProrrataRegister,
    ProrrataRegisterEntry,
    SectorDefinition,
)

_CAPTURED_AT = datetime(2026, 1, 10, 10, 0, tzinfo=UTC)
_GROSS_DECLARED_AT = datetime(2026, 4, 25, 9, 0, tzinfo=UTC)
_SOURCE_KIND = "aeat_sede_justificante"
_SEED_TARGET_YEAR = 2026
_SEED_PRIOR_YEAR = _SEED_TARGET_YEAR - 1
_SEED_SETTLEMENT_PERIOD = "4T"
_SEED_PERCENTAGE = Decimal("87.25")
_PRORRATA_PERCENTAGE_ID: CasillaId = validated_casilla_id(
    "iva.prorrata-porcentaje",
    surface="registered prorrata operation conformance seed",
)
_OPERATION_IDS: dict[
    str,
    tuple[
        Literal[
            "list",
            "declare_sector",
            "elect_especial",
            "elect_general",
            "revoke_especial",
            "seed",
            "seed_sector",
            "settle_sector",
            "declare_gross",
            "remove_gross",
        ],
        str,
    ],
] = {
    PRORRATA_LIST_OPERATION_DEFINITION_ID: ("list", "ledger.prorrata.list"),
    PRORRATA_DECLARE_SECTOR_OPERATION_DEFINITION_ID: ("declare_sector", "ledger.prorrata.declare_sector"),
    PRORRATA_ELECT_ESPECIAL_OPERATION_DEFINITION_ID: ("elect_especial", "ledger.prorrata.elect_especial"),
    PRORRATA_ELECT_GENERAL_OPERATION_DEFINITION_ID: ("elect_general", "ledger.prorrata.elect_general"),
    PRORRATA_REVOKE_ESPECIAL_OPERATION_DEFINITION_ID: ("revoke_especial", "ledger.prorrata.revoke_especial"),
    PRORRATA_SEED_OPERATION_DEFINITION_ID: ("seed", "ledger.prorrata.seed"),
    PRORRATA_SEED_SECTOR_OPERATION_DEFINITION_ID: ("seed_sector", "ledger.prorrata.seed_sector"),
    PRORRATA_SETTLE_SECTOR_OPERATION_DEFINITION_ID: ("settle_sector", "ledger.prorrata.settle_sector"),
    PRORRATA_DECLARE_GROSS_OPERATION_DEFINITION_ID: ("declare_gross", "ledger.prorrata.declare_gross"),
    PRORRATA_REMOVE_GROSS_OPERATION_DEFINITION_ID: ("remove_gross", "ledger.prorrata.remove_gross"),
}
_GROSS_OPERATION_IDS = frozenset({"declare_gross", "remove_gross"})


@dataclass(frozen=True, slots=True)
class ProrrataOperationConformanceCase:
    """One typed request and its canonical projection and encrypted post-state."""

    definition_id: str
    operation_id: str
    request: BaseModel
    expected_effect: OperationEffect
    expected_count: int
    expected_register: ProrrataRegister
    expected_projection: ProrrataListProjection | ProrrataMutationProjection
    expected_entry: ProrrataRegisterEntry | None = None
    expected_sector_definition: SectorDefinition | None = None
    expected_seed: ProrrataPriorDefinitivaSeed | None = None
    expected_declared_after: datetime | None = None

    def declared_at(self, instant: datetime) -> ProrrataOperationConformanceCase:
        """Bind the instant the executor stamped on the declaration it wrote.

        ``expected_declared_after`` marks a case whose declaration the executor
        stamps with its own clock. Every other field of the expected register
        and projection stays exactly as prepared; only ``declared_at`` takes the
        observed value.
        """
        projection = self.expected_projection
        if not isinstance(projection, ProrrataMutationProjection) or projection.gross_declaration is None:
            raise AssertionError("only a gross-declaration case carries an executor-stamped instant")
        stamped = projection.gross_declaration.model_copy(update={"declared_at": instant})
        register = self.expected_register.with_gross_declarations(
            tuple(
                row.model_copy(update={"declared_at": instant})
                if (row.period.registry_token, row.sector_id) == (stamped.period, stamped.sector_id)
                else row
                for row in self.expected_register.gross_declarations
            )
        )
        return replace(
            self,
            expected_register=register,
            expected_projection=projection.model_copy(update={"gross_declaration": stamped}),
            expected_declared_after=None,
        )


@dataclass(frozen=True, slots=True)
class ProrrataWholeSeedRefusalCase:
    """A source-backed pre-existing register state and its whole-seed refusal facts."""

    request: ProrrataSeedRequest
    expected_register: ProrrataRegister
    expected_reason: Literal["regulated_override_standing", "seed_existing_blocked"]
    expected_provenance: str | None
    expected_findings: tuple[ProrrataFindingProjection, ...]


def _service(
    profile_id: UUID,
    *,
    repository_factory: ProrrataRegisterRepositoryFactory,
    operation: PinnedAuthorityOperation,
) -> ProrrataRegisterService:
    return ProrrataRegisterService(
        repository=repository_factory(bucket_id=str(profile_id)),
        operation=operation,
    )


def _snapshot(operation: PinnedAuthorityOperation, year: int) -> RegistrySnapshotRef:
    return operation.snapshot(Modelo("303").value, filing_year=year, period="4T").snapshot_ref


def _sector_definition(sector_id: str = "sector-conformance", *, authority: GovernedFactSource) -> SectorDefinition:
    letters = prorrata_sector_letters(authority=authority)
    if not letters:
        raise AssertionError("published prorrata authority has no differentiated-sector letter")
    return SectorDefinition(
        sector_id=sector_id,
        letra=letters[0],
        member_activity_codes=("4711", "4719"),
    )


def _entry(
    *,
    year: int,
    regime: ProrrataRegisterRegime,
    provenance: ProrrataProvisionalProvenance,
    percentage: Decimal,
    authorisation_reference: str | None = None,
    sector_id: str | None = None,
    transition: ProrrataEspecialTransitionEvidence | None = None,
    source_observation_ref: str | None = None,
    source_registry_snapshot_refs: tuple[RegistrySnapshotRef, ...] = (),
) -> ProrrataRegisterEntry:
    return ProrrataRegisterEntry(
        ejercicio=year,
        regime=regime,
        especial_transition=transition,
        sector_id=sector_id,
        provisional_percentage=percentage,
        provisional_provenance=provenance,
        authorisation_reference=authorisation_reference,
        source_observation_ref=source_observation_ref,
        source_registry_snapshot_refs=source_registry_snapshot_refs,
    )


def _register_with_entry(register: ProrrataRegister, entry: ProrrataRegisterEntry) -> ProrrataRegister:
    key = (entry.ejercicio, entry.sector_id)
    retained = tuple(row for row in register.entries if (row.ejercicio, row.sector_id) != key)
    return ProrrataRegister(
        entries=(*retained, entry),
        sector_definitions=register.sector_definitions,
        activity_rows=register.activity_rows,
    )


def _register_with_sector(register: ProrrataRegister, definition: SectorDefinition) -> ProrrataRegister:
    retained = tuple(row for row in register.sector_definitions if row.sector_id != definition.sector_id)
    return ProrrataRegister(
        entries=register.entries,
        sector_definitions=(*retained, definition),
        activity_rows=register.activity_rows,
    )


def _listed_entry(entry: ProrrataRegisterEntry) -> ProrrataListedEntryProjection:
    settled = entry.definitive_percentage is not None
    held = settled or entry.provisional_percentage is not None
    named = held and not entry.interrupted and entry.regime.value in {"general", "especial"}
    kind = "definitiva" if settled else "provisional"
    sector = f":{entry.sector_id}" if entry.sector_id is not None else ""
    return ProrrataListedEntryProjection(
        **dict(ProrrataEntryProjection.from_entry(entry)),
        reference_id=f"prorrata:{entry.ejercicio}:{kind}:{entry.regime.value}{sector}" if named else None,
        reference_kind=kind if named else None,
    )


def _list_projection(profile_id: UUID, register: ProrrataRegister) -> ProrrataListProjection:
    return ProrrataListProjection(
        profile_id=profile_id,
        entries=tuple(_listed_entry(entry) for entry in register.entries),
        sectors=tuple(
            ProrrataSectorDefinitionProjection.from_definition(definition) for definition in register.sector_definitions
        ),
        gross_declarations=tuple(
            ProrrataGrossDeclarationProjection.from_declaration(declaration)
            for declaration in register.gross_declarations
        ),
        count=len(register.entries),
    )


def _mutation_projection(
    *,
    definition_id: str,
    profile_id: UUID,
    register: ProrrataRegister,
    entry: ProrrataRegisterEntry | None = None,
    sector_definition: SectorDefinition | None = None,
    seed: ProrrataPriorDefinitivaSeed | None = None,
    findings: tuple[ProrrataSeedFinding, ...] = (),
    prior_ejercicio: int | None = None,
    gross_declaration: ProrrataOperatorGrossDeclaration | None = None,
) -> ProrrataMutationProjection:
    operation_id = _OPERATION_IDS[definition_id][0]
    if operation_id == "declare_sector":
        count = len(register.sector_definitions)
    elif operation_id in _GROSS_OPERATION_IDS:
        count = len(register.gross_declarations)
    else:
        count = len(register.entries)
    return ProrrataMutationProjection(
        operation_id=operation_id,
        profile_id=profile_id,
        outcome="success",
        entry=ProrrataEntryProjection.from_entry(entry) if entry is not None else None,
        sector_definition=(
            ProrrataSectorDefinitionProjection.from_definition(sector_definition)
            if sector_definition is not None
            else None
        ),
        seed_source=ProrrataSeedSourceProjection.from_seed(seed) if seed is not None else None,
        findings=tuple(ProrrataFindingProjection.from_finding(finding) for finding in findings),
        prior_ejercicio=prior_ejercicio,
        gross_declaration=(
            ProrrataGrossDeclarationProjection.from_declaration(gross_declaration)
            if gross_declaration is not None
            else None
        ),
        count=count,
    )


def _save_prior_settlement_observation(
    profile_id: UUID,
    *,
    observation_repository: CalculationObservationRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> None:
    stamped_revision_id = str(_snapshot(operation, _SEED_PRIOR_YEAR).revision_id)
    values, headers = modelo_303_filed_disposition(
        {_PRORRATA_PERCENTAGE_ID: _SEED_PERCENTAGE},
        source_locator="registered-prorrata-conformance:prior-settlement",
    )
    observation = registry_grounded_modelo_observation(
        modelo=Modelo("303").value,
        filing_year=_SEED_PRIOR_YEAR,
        period=_SEED_SETTLEMENT_PERIOD,
        casilla_values=values,
    )
    if not isinstance(observation_repository, CalculationObservationRepository):
        raise TypeError("prorrata seed conformance requires the encrypted calculation-observation adapter")
    observation_repository.save(
        observation_repository.prepare_observation_envelope(
            observation,
            source_kind=_SOURCE_KIND,
            captured_at=_CAPTURED_AT,
            source_headers=headers,
            stamped_revision_id=stamped_revision_id,
            operation=operation,
        )
    )


def _prepare_case(
    definition_id: str,
    profile_id: UUID,
    *,
    repository_factory: ProrrataRegisterRepositoryFactory,
    operation: PinnedAuthorityOperation,
    observation_repository: CalculationObservationRepositoryProtocol | None,
) -> ProrrataOperationConformanceCase:
    operation_id, _ = _OPERATION_IDS[definition_id]
    service = _service(profile_id, repository_factory=repository_factory, operation=operation)
    request: BaseModel
    expected_entry: ProrrataRegisterEntry | None = None
    expected_sector: SectorDefinition | None = None
    expected_seed: ProrrataPriorDefinitivaSeed | None = None
    findings = ()
    prior_ejercicio = None
    expected_gross: ProrrataOperatorGrossDeclaration | None = None
    declared_after: datetime | None = None

    if definition_id == PRORRATA_LIST_OPERATION_DEFINITION_ID:
        sector = _sector_definition(authority=operation)
        entry = _entry(
            year=2025,
            regime=general_prorrata_register_regime(authority=operation),
            provenance=carried_prior_definitiva_prorrata_provenance(authority=operation),
            percentage=Decimal("76.50"),
            source_observation_ref="303:2024:4T",
            source_registry_snapshot_refs=(_snapshot(operation, 2024),),
        )
        service.declare_sector(sector)
        service.declare(entry)
        register = service.list_all()
        request = ProrrataListRequest(profile_id=profile_id)
        projection: ProrrataListProjection | ProrrataMutationProjection = _list_projection(profile_id, register)
        expected_count = len(register.entries)
        return ProrrataOperationConformanceCase(
            definition_id=definition_id,
            operation_id=operation_id,
            request=request,
            expected_effect=OperationEffect.NONE,
            expected_count=expected_count,
            expected_register=register,
            expected_projection=projection,
        )

    register = service.list_all()
    if definition_id == PRORRATA_DECLARE_SECTOR_OPERATION_DEFINITION_ID:
        expected_sector = _sector_definition(authority=operation)
        register = _register_with_sector(register, expected_sector)
        request = ProrrataDeclareSectorRequest(
            profile_id=profile_id,
            sector_id=expected_sector.sector_id,
            letra=expected_sector.letra.value,
            member_activity_codes=expected_sector.member_activity_codes,
        )
    elif definition_id == PRORRATA_ELECT_ESPECIAL_OPERATION_DEFINITION_ID:
        expected_entry = _entry(
            year=2026,
            regime=especial_prorrata_register_regime(authority=operation),
            provenance=aeat_autorizada_prorrata_provenance(authority=operation),
            percentage=Decimal("64.25"),
            authorisation_reference="AEAT-PRORRATA-CONFORMANCE-2026",
            transition=ProrrataEspecialTransitionEvidence(
                kind=opcion_prorrata_transition(authority=operation),
                evidence_reference="option-evidence-conformance-2026",
            ),
        )
        request = ProrrataElectEspecialRequest(
            profile_id=profile_id,
            ejercicio=2026,
            percentage=PublicDecimal(decimal="64.25"),
            provenance=aeat_autorizada_prorrata_provenance(authority=operation).value,
            reference="AEAT-PRORRATA-CONFORMANCE-2026",
            evidence_reference="option-evidence-conformance-2026",
        )
        register = _register_with_entry(register, expected_entry)
    elif definition_id == PRORRATA_ELECT_GENERAL_OPERATION_DEFINITION_ID:
        expected_entry = _entry(
            year=2026,
            regime=general_prorrata_register_regime(authority=operation),
            provenance=aeat_autorizada_prorrata_provenance(authority=operation),
            percentage=Decimal("63.75"),
            authorisation_reference="AEAT-PRORRATA-CONFORMANCE-GENERAL-2026",
        )
        request = ProrrataElectGeneralRequest(
            profile_id=profile_id,
            ejercicio=2026,
            percentage=PublicDecimal(decimal="63.75"),
            provenance=aeat_autorizada_prorrata_provenance(authority=operation).value,
            reference="AEAT-PRORRATA-CONFORMANCE-GENERAL-2026",
        )
        register = _register_with_entry(register, expected_entry)
    elif definition_id == PRORRATA_REVOKE_ESPECIAL_OPERATION_DEFINITION_ID:
        previous = _entry(
            year=2025,
            regime=especial_prorrata_register_regime(authority=operation),
            provenance=aeat_autorizada_prorrata_provenance(authority=operation),
            percentage=Decimal("60"),
            authorisation_reference="AEAT-PRORRATA-CONFORMANCE-SPECIAL-2025",
            transition=ProrrataEspecialTransitionEvidence(
                kind=opcion_prorrata_transition(authority=operation),
                evidence_reference="option-evidence-conformance-2025",
            ),
        )
        service.declare_especial_transition(previous)
        register = service.list_all()
        expected_entry = _entry(
            year=2026,
            regime=general_prorrata_register_regime(authority=operation),
            provenance=aeat_autorizada_prorrata_provenance(authority=operation),
            percentage=Decimal("60"),
            authorisation_reference="AEAT-PRORRATA-CONFORMANCE-REVOKE-2026",
            transition=ProrrataEspecialTransitionEvidence(
                kind=revocacion_prorrata_transition(authority=operation),
                evidence_reference="revocation-evidence-conformance-2026",
            ),
        )
        request = ProrrataRevokeEspecialRequest(
            profile_id=profile_id,
            ejercicio=2026,
            percentage=PublicDecimal(decimal="60"),
            provenance=aeat_autorizada_prorrata_provenance(authority=operation).value,
            reference="AEAT-PRORRATA-CONFORMANCE-REVOKE-2026",
            evidence_reference="revocation-evidence-conformance-2026",
        )
        register = _register_with_entry(register, expected_entry)
    elif definition_id == PRORRATA_SEED_OPERATION_DEFINITION_ID:
        observations = observation_repository or CalculationObservationRepository(bucket_id=str(profile_id))
        _save_prior_settlement_observation(
            profile_id,
            observation_repository=observations,
            operation=operation,
        )
        evaluation = evaluate_carried_prior_definitiva_seed_from_observations(
            ejercicio=_SEED_TARGET_YEAR,
            observations=tuple(observations.iter_modelo(Modelo("303").value)),
            operation=operation,
        )
        if evaluation.seed is None or evaluation.blocked:
            raise AssertionError("canonical conformance observation did not produce a whole-entity seed")
        expected_seed = evaluation.seed
        expected_entry = expected_seed.entry
        findings = evaluation.findings
        register = _register_with_entry(register, expected_entry)
        request = ProrrataSeedRequest(
            profile_id=profile_id,
            ejercicio=_SEED_TARGET_YEAR,
        )
    elif definition_id == PRORRATA_SEED_SECTOR_OPERATION_DEFINITION_ID:
        sector = _sector_definition(authority=operation)
        service.declare_sector(sector)
        prior = _entry(
            year=2025,
            regime=general_prorrata_register_regime(authority=operation),
            provenance=aeat_autorizada_prorrata_provenance(authority=operation),
            percentage=Decimal("61"),
            authorisation_reference="AEAT-PRORRATA-SECTOR-2025",
            sector_id=sector.sector_id,
        )
        service.declare(prior)
        service.settle_sector(
            2025,
            sector.sector_id,
            con_derecho_volume=Decimal("125.00"),
            sin_derecho_volume=Decimal("75.00"),
            producing_snapshot_ref=_snapshot(operation, 2025),
        )
        register = service.list_all()
        expected_entry = seed_sector_carried_definitive_from_register(
            register, ejercicio=_SEED_TARGET_YEAR, sector_id=sector.sector_id, authority=operation
        )
        if expected_entry is None:
            raise AssertionError("canonical sector settlement did not produce a prior definitive")
        prior_ejercicio = _SEED_PRIOR_YEAR
        register = _register_with_entry(register, expected_entry)
        request = ProrrataSeedSectorRequest(
            profile_id=profile_id,
            ejercicio=_SEED_TARGET_YEAR,
            sector_id=sector.sector_id,
        )
    elif definition_id == PRORRATA_SETTLE_SECTOR_OPERATION_DEFINITION_ID:
        sector = _sector_definition(authority=operation)
        service.declare_sector(sector)
        provisional = _entry(
            year=_SEED_TARGET_YEAR,
            regime=general_prorrata_register_regime(authority=operation),
            provenance=aeat_autorizada_prorrata_provenance(authority=operation),
            percentage=Decimal("59.75"),
            authorisation_reference="AEAT-PRORRATA-SETTLE-2026",
            sector_id=sector.sector_id,
        )
        service.declare(provisional)
        con_derecho = Decimal("135.50")
        sin_derecho = Decimal("64.50")
        producing_snapshot = _snapshot(operation, _SEED_TARGET_YEAR)
        expected_entry = settle_sector_definitive(
            provisional,
            con_derecho_volume=con_derecho,
            sin_derecho_volume=sin_derecho,
            producing_snapshot_ref=producing_snapshot,
            authority=operation,
        )
        register = _register_with_entry(service.list_all(), expected_entry)
        request = ProrrataSettleSectorRequest(
            profile_id=profile_id,
            ejercicio=_SEED_TARGET_YEAR,
            sector_id=sector.sector_id,
            con_derecho_volume=PublicDecimal(decimal=str(con_derecho)),
            sin_derecho_volume=PublicDecimal(decimal=str(sin_derecho)),
        )
    elif definition_id == PRORRATA_DECLARE_GROSS_OPERATION_DEFINITION_ID:
        declared_after = datetime.now(UTC)
        expected_gross = ProrrataOperatorGrossDeclaration(
            ejercicio=_SEED_TARGET_YEAR,
            period=Period.from_year_and_code(_SEED_TARGET_YEAR, "1T"),
            gross_cuota=Decimal("400.00"),
            evidence_reference="operator-evidence:303-conformance-1T",
            declared_at=declared_after,
        )
        register = register.with_gross_declarations((expected_gross,))
        request = ProrrataDeclareGrossRequest(
            profile_id=profile_id,
            ejercicio=_SEED_TARGET_YEAR,
            period="1T",
            sector_id=None,
            gross_cuota=PublicDecimal(decimal="400.00"),
            evidence_reference="operator-evidence:303-conformance-1T",
        )
    elif definition_id == PRORRATA_REMOVE_GROSS_OPERATION_DEFINITION_ID:
        expected_gross = ProrrataOperatorGrossDeclaration(
            ejercicio=_SEED_TARGET_YEAR,
            period=Period.from_year_and_code(_SEED_TARGET_YEAR, "2T"),
            gross_cuota=Decimal("420.00"),
            evidence_reference="operator-evidence:303-conformance-2T",
            declared_at=_GROSS_DECLARED_AT,
        )
        retained = ProrrataOperatorGrossDeclaration(
            ejercicio=_SEED_TARGET_YEAR,
            period=Period.from_year_and_code(_SEED_TARGET_YEAR, "1T"),
            gross_cuota=Decimal("400.00"),
            evidence_reference="operator-evidence:303-conformance-1T",
            declared_at=_GROSS_DECLARED_AT,
        )
        seeded = (retained, expected_gross)
        service.rewrite_gross_declarations(lambda _current: seeded)
        register = service.list_all().with_gross_declarations((retained,))
        request = ProrrataRemoveGrossRequest(
            profile_id=profile_id,
            ejercicio=_SEED_TARGET_YEAR,
            period="2T",
            sector_id=None,
        )
    else:
        raise ValueError(f"unsupported prorrata operation definition: {definition_id}")

    if definition_id == PRORRATA_DECLARE_SECTOR_OPERATION_DEFINITION_ID:
        expected_count = len(register.sector_definitions)
    elif operation_id in _GROSS_OPERATION_IDS:
        expected_count = len(register.gross_declarations)
    else:
        expected_count = len(register.entries)
    projection = _mutation_projection(
        definition_id=definition_id,
        profile_id=profile_id,
        register=register,
        entry=expected_entry,
        sector_definition=expected_sector,
        seed=expected_seed,
        findings=findings,
        prior_ejercicio=prior_ejercicio,
        gross_declaration=expected_gross,
    )
    return ProrrataOperationConformanceCase(
        definition_id=definition_id,
        operation_id=operation_id,
        request=request,
        expected_effect=OperationEffect.UPDATED,
        expected_count=expected_count,
        expected_register=register,
        expected_projection=projection,
        expected_entry=expected_entry,
        expected_sector_definition=expected_sector,
        expected_seed=expected_seed,
        expected_declared_after=declared_after,
    )


def prepare_prorrata_operation_conformance_case(
    definition_id: str,
    profile_id: UUID,
    *,
    repository_factory: ProrrataRegisterRepositoryFactory,
    operation: PinnedAuthorityOperation,
    observation_repository: CalculationObservationRepositoryProtocol | None = None,
) -> ProrrataOperationConformanceCase:
    """Prepare canonical requests, real prerequisites, and expected projections."""
    if definition_id not in _OPERATION_IDS:
        raise ValueError(f"unsupported prorrata operation definition: {definition_id}")
    with validating_governed_facts(operation):
        return _prepare_case(
            definition_id,
            profile_id,
            repository_factory=repository_factory,
            operation=operation,
            observation_repository=observation_repository,
        )


def prepare_prorrata_whole_seed_refusal_case(
    profile_id: UUID,
    *,
    repository_factory: ProrrataRegisterRepositoryFactory,
    operation: PinnedAuthorityOperation,
    observation_repository: CalculationObservationRepositoryProtocol | None = None,
    refusal_reason: Literal["regulated_override_standing", "seed_existing_blocked"],
    contradicted_entry_settled: bool = True,
) -> ProrrataWholeSeedRefusalCase:
    """Persist source and target facts that drive one exact whole-seed refusal.

    The contradicted carried entry refuses a re-seed only once its year is
    settled; ``contradicted_entry_settled=False`` stores the same contradiction
    on an unsettled year, which a re-seed replaces instead.
    """
    observations = observation_repository or CalculationObservationRepository(bucket_id=str(profile_id))
    with validating_governed_facts(operation):
        _save_prior_settlement_observation(
            profile_id,
            observation_repository=observations,
            operation=operation,
        )
        service = _service(profile_id, repository_factory=repository_factory, operation=operation)
        expected_provenance: str | None = None
        if refusal_reason == "regulated_override_standing":
            register = record_aeat_autorizada(
                service,
                ejercicio=_SEED_TARGET_YEAR,
                provisional_percentage=Decimal("55.00"),
                authorisation_reference="AEAT-PRORRATA-STANDING-2026",
                authority=operation,
            )
            standing = register.entry_for(_SEED_TARGET_YEAR)
            if standing is None or standing.provisional_provenance is None:
                raise AssertionError("canonical AEAT override fixture did not persist its provenance")
            expected_provenance = standing.provisional_provenance.value
            expected_findings = cross_check_prorrata_entry_against_observations(
                standing,
                observations=tuple(observations.iter_modelo(Modelo("303").value)),
                operation=operation,
            )
        else:
            evaluation = evaluate_carried_prior_definitiva_seed_from_observations(
                ejercicio=_SEED_TARGET_YEAR,
                observations=tuple(observations.iter_modelo(Modelo("303").value)),
                operation=operation,
            )
            if evaluation.seed is None or evaluation.blocked:
                raise AssertionError("canonical conformance observation did not produce a whole-entity seed")
            settlement = (
                {
                    "definitive_percentage": Decimal("42"),
                    "definitive_volume_con_derecho": Decimal("4200.00"),
                    "definitive_volume_sin_derecho": Decimal("5800.00"),
                }
                if contradicted_entry_settled
                else {}
            )
            contradictory = evaluation.seed.entry.model_copy(
                update={"provisional_percentage": Decimal("42.00"), **settlement}
            )
            register = service.declare(contradictory)
            expected_findings = cross_check_prorrata_entry_against_observations(
                contradictory,
                observations=tuple(observations.iter_modelo(Modelo("303").value)),
                operation=operation,
            )
            if not any(finding.blocking for finding in expected_findings):
                raise AssertionError("carried contradiction fixture did not produce a blocking finding")
        return ProrrataWholeSeedRefusalCase(
            request=ProrrataSeedRequest(profile_id=profile_id, ejercicio=_SEED_TARGET_YEAR),
            expected_register=register,
            expected_reason=refusal_reason,
            expected_provenance=expected_provenance,
            expected_findings=tuple(ProrrataFindingProjection.from_finding(item) for item in expected_findings),
        )


def read_prorrata_operation_conformance_register(
    profile_id: UUID,
    *,
    repository_factory: ProrrataRegisterRepositoryFactory,
    operation: PinnedAuthorityOperation,
) -> ProrrataRegister:
    """Read the complete post-state from the exact encrypted profile repository."""
    with validating_governed_facts(operation):
        return _service(profile_id, repository_factory=repository_factory, operation=operation).list_all()


__all__ = [
    "ProrrataOperationConformanceCase",
    "ProrrataWholeSeedRefusalCase",
    "prepare_prorrata_operation_conformance_case",
    "prepare_prorrata_whole_seed_refusal_case",
    "read_prorrata_operation_conformance_register",
]
