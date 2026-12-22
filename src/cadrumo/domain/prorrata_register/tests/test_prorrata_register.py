"""Unit tests for the cross-period prorrata register domain model and ladder.

Covers the strict :class:`ProrrataRegisterEntry` field-coupling invariants, the
:class:`ProrrataRegister` duplicate-key rejection and lookups, and the pure LIVA
art. 105 precedence-ladder resolver (:func:`resolve_provisional_percentage`),
including its refusal to fabricate a default percentage.

See Also:
    :mod:`~domain.prorrata_register`
        Domain aggregate and resolver under test for the register carry home.
    :class:`~domain.prorrata_register.ProrrataRegisterEntry`
        Strict per-ejercicio row whose provisional, referenced, and settlement
        field groups are coupled by validators.
    :func:`~domain.prorrata_register.resolve_provisional_percentage`
        Pure art. 105 ladder that resolves authorised/inicio provenance before
        the carried prior definitive.
    :class:`~core.ProrrataProvisionalProvenance`
        Closed provenance axis asserted by the resolver and field-coupling
        tests.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pydantic
import pytest

from ....core.modelo import Modelo
from ....core.period import Period
from ....core.prorrata_register import (
    ProrrataActivityRowType,
    ProrrataEspecialTransitionKind,
    ProrrataProvisionalProvenance,
    ProrrataRegisterRegime,
    SectorDiferenciadoLetra,
)
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.errors import RegistryValidationError
from ...calculations.registry.governed_fact_boundary import load_governed_model
from ...calculations.registry.governed_fact_scope import GovernedFactSource
from ...calculations.registry.schema_references import RegistrySnapshotRef
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ...calculations.registry.tests.published_authority import published_snapshot
from ..register import (
    ProrrataActivityRow,
    ProrrataEspecialTransitionEvidence,
    ProrrataOperatorGrossDeclaration,
    ProrrataRegister,
    ProrrataRegisterEntry,
    ProrrataRegisterValidationError,
    SectorDefinition,
    resolve_provisional_percentage,
)

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]


def _m303_snapshot_ref(ejercicio: int) -> RegistrySnapshotRef:
    return published_snapshot(
        Modelo("303").value,
        filing_year=ejercicio,
        period="4T",
    ).snapshot_ref


def _carried_entry(ejercicio: int = _HORIZON - 2, pct: str = "80") -> ProrrataRegisterEntry:
    return ProrrataRegisterEntry(
        ejercicio=ejercicio,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        provisional_percentage=Decimal(pct),
        provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
        source_observation_ref=f"303:{_HORIZON - 3}:4T",
        source_registry_snapshot_refs=(_m303_snapshot_ref(_HORIZON - 3),),
    )


def _authorised_entry(ejercicio: int = _HORIZON - 2, pct: str = "60") -> ProrrataRegisterEntry:
    return ProrrataRegisterEntry(
        ejercicio=ejercicio,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        provisional_percentage=Decimal(pct),
        provisional_provenance=ProrrataProvisionalProvenance.from_registry("aeat_autorizada"),
        authorisation_reference="AEAT-AUTH-2024-0007",
        source_registry_snapshot_refs=(),
    )


def _inicio_entry(ejercicio: int = _HORIZON - 2, pct: str = "50") -> ProrrataRegisterEntry:
    return ProrrataRegisterEntry(
        ejercicio=ejercicio,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        provisional_percentage=Decimal(pct),
        provisional_provenance=ProrrataProvisionalProvenance.from_registry("inicio_actividad"),
        authorisation_reference="INICIO-036-2024",
        source_registry_snapshot_refs=(),
    )


def test_entry_requires_registry_snapshot_refs() -> None:
    """Registry-derived register rows cannot be reconstructed without coordinates."""
    with pytest.raises(pydantic.ValidationError, match="source_registry_snapshot_refs"):
        ProrrataRegisterEntry.model_validate(
            {
                "ejercicio": _HORIZON - 2,
                "regime": ProrrataRegisterRegime.from_registry("general"),
                "especial_transition": None,
                "provisional_percentage": Decimal("80"),
                "provisional_provenance": ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
                "source_observation_ref": f"303:{_HORIZON - 3}:4T",
            },
        )


def test_carried_entry_rejects_explicitly_empty_registry_snapshot_refs(
    operation: GovernedFactSource,
) -> None:
    """A required field cannot be used as an empty compatibility stamp."""
    with pytest.raises(ProrrataRegisterValidationError, match="require source_registry_snapshot_refs"):
        load_governed_model(
            ProrrataRegisterEntry,
            {
                "ejercicio": _HORIZON - 2,
                "regime": ProrrataRegisterRegime.from_registry("general"),
                "especial_transition": None,
                "provisional_percentage": Decimal("80"),
                "provisional_provenance": ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
                "source_observation_ref": f"303:{_HORIZON - 3}:4T",
                "source_registry_snapshot_refs": (),
            },
            authority=operation,
        )


def _activity_row(
    *,
    activity_id: str,
    slot: int,
    ejercicio: int = _HORIZON - 2,
) -> ProrrataActivityRow:
    return ProrrataActivityRow(
        ejercicio=ejercicio,
        activity_id=activity_id,
        slot=slot,
        cnae_code="471",
        operaciones_total=Decimal("1000.00"),
        operaciones_con_derecho=Decimal("800.00"),
        prorrata_type=ProrrataActivityRowType.GENERAL,
        percentage=Decimal("80.00"),
        evidence_reference=f"operator-evidence:{activity_id}",
    )


# --------------------------------------------------------------------------- #
# Precedence ladder                                                           #
# --------------------------------------------------------------------------- #


def test_ladder_authorised_outranks_carried(operation: PinnedAuthorityOperation) -> None:
    """An AEAT-authorised provisional (105.Dos) outranks the carried prior definitive (105.Uno)."""
    resolution = resolve_provisional_percentage(
        (_carried_entry(pct="80"), _authorised_entry(pct="60")), authority=operation
    )
    assert resolution.resolved is True
    assert resolution.percentage == Decimal("60")
    assert resolution.provenance == ProrrataProvisionalProvenance.from_registry("aeat_autorizada")


def test_ladder_inicio_outranks_carried(operation: PinnedAuthorityOperation) -> None:
    """An inicio-de-actividades proposal (105.Tres) outranks the carried prior definitive."""
    resolution = resolve_provisional_percentage(
        (_carried_entry(pct="80"), _inicio_entry(pct="50")), authority=operation
    )
    assert resolution.percentage == Decimal("50")
    assert resolution.provenance == ProrrataProvisionalProvenance.from_registry("inicio_actividad")


def test_ladder_authorised_outranks_inicio(operation: PinnedAuthorityOperation) -> None:
    """The deterministic tie-break: an explicit AEAT authorisation outranks a self-proposed inicio percentage."""
    resolution = resolve_provisional_percentage(
        (_inicio_entry(pct="50"), _authorised_entry(pct="60")), authority=operation
    )
    assert resolution.percentage == Decimal("60")
    assert resolution.provenance == ProrrataProvisionalProvenance.from_registry("aeat_autorizada")


def test_ladder_single_carried_resolves(operation: PinnedAuthorityOperation) -> None:
    """A lone carried entry resolves to its own percentage."""
    resolution = resolve_provisional_percentage((_carried_entry(pct="72"),), authority=operation)
    assert resolution.percentage == Decimal("72")
    assert resolution.provenance == ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva")


def test_ladder_no_candidates_is_unresolved_never_default(operation: PinnedAuthorityOperation) -> None:
    """No candidates resolves to the visible unresolved state, never a fabricated 100%."""
    resolution = resolve_provisional_percentage((), authority=operation)
    assert resolution.resolved is False
    assert resolution.percentage is None
    assert resolution.provenance is None


def test_ladder_ignores_entry_without_percentage(operation: PinnedAuthorityOperation) -> None:
    """An entry that records a regime but no provisional percentage does not contribute a value."""
    regime_only = ProrrataRegisterEntry(
        ejercicio=_HORIZON - 2,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        source_registry_snapshot_refs=(),
    )
    resolution = resolve_provisional_percentage((regime_only,), authority=operation)
    assert resolution.resolved is False
    assert resolution.percentage is None


# --------------------------------------------------------------------------- #
# Entry field-coupling invariants                                             #
# --------------------------------------------------------------------------- #


def test_entry_percentage_requires_provenance() -> None:
    """A provisional percentage without a provenance is rejected."""
    with pytest.raises(pydantic.ValidationError, match="present or absent together"):
        ProrrataRegisterEntry(
            ejercicio=_HORIZON - 2,
            regime=ProrrataRegisterRegime.from_registry("general"),
            especial_transition=None,
            provisional_percentage=Decimal("80"),
            source_registry_snapshot_refs=(),
        )


def test_entry_provenance_requires_percentage() -> None:
    """A provenance without a provisional percentage is rejected."""
    with pytest.raises(pydantic.ValidationError, match="present or absent together"):
        ProrrataRegisterEntry(
            ejercicio=_HORIZON - 2,
            regime=ProrrataRegisterRegime.from_registry("general"),
            especial_transition=None,
            provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
            source_registry_snapshot_refs=(),
        )


def test_entry_authorised_requires_reference(operation: GovernedFactSource) -> None:
    """An aeat_autorizada provenance without an authorisation reference is rejected."""
    with pytest.raises(ProrrataRegisterValidationError, match="requires an authorisation_reference"):
        load_governed_model(
            ProrrataRegisterEntry,
            {
                "ejercicio": _HORIZON - 2,
                "regime": ProrrataRegisterRegime.from_registry("general"),
                "especial_transition": None,
                "provisional_percentage": Decimal("60"),
                "provisional_provenance": ProrrataProvisionalProvenance.from_registry("aeat_autorizada"),
                "source_registry_snapshot_refs": (),
            },
            authority=operation,
        )


def test_entry_carried_forbids_authorisation_reference(operation: GovernedFactSource) -> None:
    """A carried provenance may not carry an authorisation reference."""
    with pytest.raises(ProrrataRegisterValidationError, match="permitted only for an AEAT-authorised"):
        load_governed_model(
            ProrrataRegisterEntry,
            {
                "ejercicio": _HORIZON - 2,
                "regime": ProrrataRegisterRegime.from_registry("general"),
                "especial_transition": None,
                "provisional_percentage": Decimal("80"),
                "provisional_provenance": ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
                "authorisation_reference": "should-not-be-here",
                "source_registry_snapshot_refs": (),
            },
            authority=operation,
        )


def test_entry_partial_settlement_rejected() -> None:
    """A definitive percentage without both volume inputs is rejected."""
    with pytest.raises(pydantic.ValidationError, match="present or absent together"):
        ProrrataRegisterEntry(
            ejercicio=_HORIZON - 2,
            regime=ProrrataRegisterRegime.from_registry("general"),
            especial_transition=None,
            definitive_percentage=Decimal("65"),
            definitive_volume_con_derecho=Decimal("130000.00"),
            source_registry_snapshot_refs=(),
        )


def test_entry_source_observation_only_for_carried(operation: GovernedFactSource) -> None:
    """A source observation reference is permitted only for a carried entry."""
    with pytest.raises(ProrrataRegisterValidationError, match="carried_prior_definitiva"):
        load_governed_model(
            ProrrataRegisterEntry,
            {
                "ejercicio": _HORIZON - 2,
                "regime": ProrrataRegisterRegime.from_registry("general"),
                "especial_transition": None,
                "provisional_percentage": Decimal("60"),
                "provisional_provenance": ProrrataProvisionalProvenance.from_registry("aeat_autorizada"),
                "authorisation_reference": "AEAT-AUTH-2024-0007",
                "source_observation_ref": f"303:{_HORIZON - 3}:4T",
                "source_registry_snapshot_refs": (),
            },
            authority=operation,
        )


def test_interrupted_entry_roundtrips_and_defaults_carry_no_percentages() -> None:
    """An art-105.Cinco interrupted (sin operaciones) entry survives JSON roundtrip with no percentages."""
    entry = ProrrataRegisterEntry(
        ejercicio=_HORIZON - 3,
        regime=ProrrataRegisterRegime.from_registry("ninguna"),
        especial_transition=None,
        interrupted=True,
        source_registry_snapshot_refs=(),
    )
    restored = ProrrataRegisterEntry.model_validate_json(entry.model_dump_json())
    assert restored == entry
    assert restored.interrupted is True
    assert restored.provisional_percentage is None
    assert restored.definitive_percentage is None


def test_interrupted_entry_forbids_percentages_and_volumes() -> None:
    """An interrupted ejercicio had no operations, so it carries no definitive percentage/volumes."""
    with pytest.raises(pydantic.ValidationError, match="interrupted"):
        ProrrataRegisterEntry(
            ejercicio=_HORIZON - 3,
            regime=ProrrataRegisterRegime.from_registry("general"),
            especial_transition=None,
            interrupted=True,
            definitive_percentage=Decimal("50"),
            definitive_volume_con_derecho=Decimal("10000.00"),
            definitive_volume_sin_derecho=Decimal("10000.00"),
            source_registry_snapshot_refs=(),
        )


def test_interrumpida_tres_ultimos_provenance_resolves_in_ladder(operation: PinnedAuthorityOperation) -> None:
    """A resumed ejercicio seeded by the art-105.Cinco three-year rule resolves its provisional percentage."""
    resumed = ProrrataRegisterEntry(
        ejercicio=_HORIZON - 2,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        provisional_percentage=Decimal("70"),
        provisional_provenance=ProrrataProvisionalProvenance.from_registry("interrumpida_tres_ultimos"),
        source_registry_snapshot_refs=(),
    )
    resolution = resolve_provisional_percentage((resumed,), authority=operation)
    assert resolution.percentage == Decimal("70")
    assert resolution.provenance == ProrrataProvisionalProvenance.from_registry("interrumpida_tres_ultimos")


def _settled(ejercicio: int, con: str, sin: str) -> ProrrataRegisterEntry:
    return ProrrataRegisterEntry(
        ejercicio=ejercicio,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        definitive_percentage=Decimal("50"),
        definitive_volume_con_derecho=Decimal(con),
        definitive_volume_sin_derecho=Decimal(sin),
        source_registry_snapshot_refs=(),
    )


def _interrupted(ejercicio: int) -> ProrrataRegisterEntry:
    return ProrrataRegisterEntry(
        ejercicio=ejercicio,
        regime=ProrrataRegisterRegime.from_registry("ninguna"),
        especial_transition=None,
        interrupted=True,
        source_registry_snapshot_refs=(),
    )


def test_entry_unsupported_schema_version_rejected() -> None:
    """An unsupported schema_version is rejected."""
    with pytest.raises(pydantic.ValidationError, match="unsupported ProrrataRegisterEntry"):
        ProrrataRegisterEntry(
            ejercicio=_HORIZON - 2,
            regime=ProrrataRegisterRegime.from_registry("general"),
            especial_transition=None,
            source_registry_snapshot_refs=(),
            schema_version="9",
        )


def test_transition_evidence_is_closed_bounded_and_entry_transition_is_required(
    operation: GovernedFactSource,
) -> None:
    """The register owns a closed, explicit transition fact without aliases."""
    assert ProrrataRegisterEntry.model_fields["especial_transition"].is_required()
    with pytest.raises(pydantic.ValidationError, match="especial_transition"):
        ProrrataRegisterEntry.model_validate(
            {"ejercicio": _HORIZON - 2, "regime": ProrrataRegisterRegime.from_registry("general")},
        )
    with pytest.raises(pydantic.ValidationError, match="evidence_reference"):
        ProrrataEspecialTransitionEvidence.model_validate(
            {"kind": ProrrataEspecialTransitionKind.from_registry("opcion"), "evidence_reference": "   "},
        )
    with pytest.raises((pydantic.ValidationError, RegistryValidationError)):
        load_governed_model(
            ProrrataEspecialTransitionEvidence,
            {"kind": "option", "evidence_reference": "operator-ref"},
            authority=operation,
        )
    with pytest.raises(pydantic.ValidationError):
        ProrrataEspecialTransitionEvidence.model_validate(
            {
                "kind": ProrrataEspecialTransitionKind.from_registry("opcion"),
                "evidence_reference": "operator-ref",
                "sector_id": "not-owned-here",
            },
        )


def test_v1_register_and_entry_documents_are_refused_without_an_upgrade_path() -> None:
    """PRE_RELEASE hard-cuts the durable model format instead of accepting v1."""
    with pytest.raises(pydantic.ValidationError, match="unsupported ProrrataRegisterEntry schema_version '1'"):
        ProrrataRegisterEntry.model_validate(
            {
                "ejercicio": _HORIZON - 2,
                "regime": ProrrataRegisterRegime.from_registry("general"),
                "especial_transition": None,
                "schema_version": "1",
            }
        )
    with pytest.raises(pydantic.ValidationError, match="unsupported ProrrataRegister schema_version '1'"):
        ProrrataRegister.model_validate({"schema_version": "1", "entries": ()})


def test_transition_state_and_prior_year_continuity_are_structural(
    operation: GovernedFactSource,
) -> None:
    """Regime state never substitutes for the legal transition evidence."""
    option = ProrrataEspecialTransitionEvidence(
        kind=ProrrataEspecialTransitionKind.from_registry("opcion"),
        evidence_reference="operator-option-2026",
    )
    revocation = ProrrataEspecialTransitionEvidence(
        kind=ProrrataEspecialTransitionKind.from_registry("revocacion"),
        evidence_reference="operator-revocation-2026",
    )
    with pytest.raises(ProrrataRegisterValidationError, match="option requires current especial"):
        load_governed_model(
            ProrrataRegisterEntry,
            {
                "ejercicio": _HORIZON,
                "regime": ProrrataRegisterRegime.from_registry("general"),
                "especial_transition": option,
                "source_registry_snapshot_refs": (),
            },
            authority=operation,
        )
    with pytest.raises(ProrrataRegisterValidationError, match="revocation requires current general"):
        load_governed_model(
            ProrrataRegisterEntry,
            {
                "ejercicio": _HORIZON,
                "regime": ProrrataRegisterRegime.from_registry("especial"),
                "especial_transition": revocation,
                "source_registry_snapshot_refs": (),
            },
            authority=operation,
        )
    continuing = load_governed_model(
        ProrrataRegisterEntry,
        {
            "ejercicio": _HORIZON - 1,
            "regime": ProrrataRegisterRegime.from_registry("especial"),
            "especial_transition": None,
            "source_registry_snapshot_refs": (),
        },
        authority=operation,
    )
    option_entry = load_governed_model(
        ProrrataRegisterEntry,
        {
            "ejercicio": _HORIZON,
            "regime": ProrrataRegisterRegime.from_registry("especial"),
            "especial_transition": option,
            "source_registry_snapshot_refs": (),
        },
        authority=operation,
    )
    with pytest.raises(ProrrataRegisterValidationError, match="cannot repeat an immediately prior especial"):
        load_governed_model(
            ProrrataRegister,
            {
                "entries": (continuing, option_entry),
            },
            authority=operation,
        )
    revocation_entry = load_governed_model(
        ProrrataRegisterEntry,
        {
            "ejercicio": _HORIZON,
            "regime": ProrrataRegisterRegime.from_registry("general"),
            "especial_transition": revocation,
            "source_registry_snapshot_refs": (),
        },
        authority=operation,
    )
    assert load_governed_model(
        ProrrataRegister,
        {
            "entries": (continuing, revocation_entry),
        },
        authority=operation,
    ).entries[-1] is (revocation_entry)


def test_option_b_entry_constructs_without_ambient_scope_and_validates_with_authority(
    operation: GovernedFactSource,
) -> None:
    """Option B: Pydantic construction reads no ambient registry; explicit authority enforces catalogue rules."""
    with outside_governed_fact_validation():
        entry = ProrrataRegisterEntry(
            ejercicio=_HORIZON,
            regime=ProrrataRegisterRegime.from_registry("especial"),
            especial_transition=None,
            provisional_percentage=Decimal("75"),
            provisional_provenance=ProrrataProvisionalProvenance.from_registry("aeat_autorizada"),
            authorisation_reference="AEAT-AUTH-2026-0001",
            source_registry_snapshot_refs=(),
        )
        register = ProrrataRegister(entries=(entry,))
        assert register.validate_governed_facts(operation) is register
        assert resolve_provisional_percentage((entry,), authority=operation).percentage == Decimal("75")


def test_entry_fully_settled_carried_is_valid() -> None:
    """A fully-populated carried entry (provisional + settled) validates."""
    entry = ProrrataRegisterEntry(
        ejercicio=_HORIZON - 2,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        provisional_percentage=Decimal("80"),
        provisional_provenance=ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva"),
        source_observation_ref=f"303:{_HORIZON - 3}:4T",
        source_registry_snapshot_refs=(_m303_snapshot_ref(_HORIZON - 3),),
        definitive_percentage=Decimal("77"),
        definitive_volume_con_derecho=Decimal("154000.00"),
        definitive_volume_sin_derecho=Decimal("46000.00"),
    )
    assert entry.definitive_percentage == Decimal("77")


# --------------------------------------------------------------------------- #
# Register aggregate                                                          #
# --------------------------------------------------------------------------- #


def test_register_rejects_duplicate_key() -> None:
    """Two entries for the same (ejercicio, sector) are rejected."""
    with pytest.raises(pydantic.ValidationError, match="duplicate"):
        ProrrataRegister(entries=(_carried_entry(_HORIZON - 2), _authorised_entry(_HORIZON - 2)))


def test_register_distinct_sectors_coexist() -> None:
    """Two entries for the same ejercicio but different sectors coexist."""
    a = ProrrataRegisterEntry(
        ejercicio=_HORIZON - 2,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        sector_id="comercio",
        source_registry_snapshot_refs=(),
    )
    b = ProrrataRegisterEntry(
        ejercicio=_HORIZON - 2,
        regime=ProrrataRegisterRegime.from_registry("especial"),
        especial_transition=None,
        sector_id="alquiler",
        source_registry_snapshot_refs=(),
    )
    register = ProrrataRegister(entries=(a, b))
    assert len(register.entries_for_ejercicio(_HORIZON - 2)) == 2


def test_activity_rows_keep_stable_identity_and_fixed_slots_unique() -> None:
    """A year rejects duplicate activity identities and duplicate official slots."""
    first = _activity_row(activity_id="retail", slot=1)
    with pytest.raises(pydantic.ValidationError, match="activity_id"):
        ProrrataRegister(activity_rows=(first, first.model_copy(update={"slot": 2})))
    with pytest.raises(pydantic.ValidationError, match="slot"):
        ProrrataRegister(activity_rows=(first, _activity_row(activity_id="leasing", slot=1)))


def test_activity_rows_are_ordered_and_complete_only_when_prorrata_applies(operation: PinnedAuthorityOperation) -> None:
    """An active prorrata year refuses the partial five-row substrate; none does not."""
    active = ProrrataRegisterEntry(
        ejercicio=_HORIZON - 2,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        source_registry_snapshot_refs=(),
    )
    partial = ProrrataRegister(entries=(active,), activity_rows=(_activity_row(activity_id="retail", slot=3),))
    assert partial.requires_activity_rows_for(_HORIZON - 2, authority=operation) is True
    assert partial.activity_rows_complete_for(_HORIZON - 2, authority=operation) is False
    complete = partial.model_copy(
        update={
            "activity_rows": tuple(
                _activity_row(activity_id=f"activity-{slot}", slot=slot) for slot in (5, 2, 4, 1, 3)
            ),
        },
    )
    assert tuple(row.slot for row in complete.activity_rows_for_ejercicio(_HORIZON - 2)) == (1, 2, 3, 4, 5)
    assert complete.activity_rows_complete_for(_HORIZON - 2, authority=operation) is True
    inactive = ProrrataRegister(
        entries=(
            ProrrataRegisterEntry(
                ejercicio=_HORIZON - 2,
                regime=ProrrataRegisterRegime.from_registry("ninguna"),
                especial_transition=None,
                source_registry_snapshot_refs=(),
            ),
        ),
    )
    assert inactive.requires_activity_rows_for(_HORIZON - 2, authority=operation) is False
    assert inactive.activity_rows_complete_for(_HORIZON - 2, authority=operation) is True


def test_activity_row_rejects_right_bearing_operations_above_total() -> None:
    """A canonical row cannot claim more deductible operations than total operations."""
    with pytest.raises(pydantic.ValidationError, match="must not exceed"):
        ProrrataActivityRow(
            ejercicio=_HORIZON - 2,
            activity_id="retail",
            slot=1,
            cnae_code="471",
            operaciones_total=Decimal("100.00"),
            operaciones_con_derecho=Decimal("100.01"),
            prorrata_type=ProrrataActivityRowType.GENERAL,
            percentage=Decimal("80.00"),
            evidence_reference="operator-evidence:retail",
        )


def test_register_entry_for_returns_matching_key() -> None:
    """entry_for resolves the (ejercicio, sector) key, and None when absent."""
    entry = _carried_entry(_HORIZON - 2)
    register = ProrrataRegister(entries=(entry,))
    found = register.entry_for(_HORIZON - 2)
    assert found is not None
    assert found == entry
    assert register.entry_for(_HORIZON - 3) is None
    assert register.entry_for(_HORIZON - 2, sector_id="comercio") is None


def test_register_resolve_provisional_delegates_to_ladder(operation: PinnedAuthorityOperation) -> None:
    """resolve_provisional returns the entry's percentage, and unresolved when absent."""
    register = ProrrataRegister(entries=(_carried_entry(_HORIZON - 2, pct="80"),))
    resolved = register.resolve_provisional(_HORIZON - 2, authority=operation)
    assert resolved.percentage == Decimal("80")
    assert register.resolve_provisional(_HORIZON - 3, authority=operation).resolved is False


def _general_entry(*, sector_id: str | None = None) -> ProrrataRegisterEntry:
    """A 2026 general-regime declaration for the common scope or one named sector."""
    return ProrrataRegisterEntry(
        ejercicio=_HORIZON,
        sector_id=sector_id,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        source_registry_snapshot_refs=(),
    )


def _sector(sector_id: str, letra: SectorDiferenciadoLetra, *codes: str) -> SectorDefinition:
    return SectorDefinition(sector_id=sector_id, letra=letra, member_activity_codes=codes)


def test_register_without_sector_definitions_is_whole_entity() -> None:
    """Fail-closed: an empty sector partition is a whole-entity register."""
    register = ProrrataRegister(entries=(_carried_entry(_HORIZON - 2),))
    assert register.is_sectorized is False
    assert register.sector_ids() == ()
    assert register.sector_definition_for("comercio") is None


def test_register_sector_definitions_declare_partition() -> None:
    """A declared sector partition is queryable by sector_id and carries its art. 9.1.c letra."""
    comercio = _sector("comercio", SectorDiferenciadoLetra.from_registry("a"), "4711", "4719")
    arrendamiento = _sector("arrendamiento", SectorDiferenciadoLetra.from_registry("a"), "6820")
    register = ProrrataRegister(
        entries=(_carried_entry(_HORIZON - 2),),
        sector_definitions=(comercio, arrendamiento),
    )
    assert register.is_sectorized is True
    assert register.sector_ids() == ("comercio", "arrendamiento")
    assert register.sector_definition_for("arrendamiento") is arrendamiento
    arrendamiento_definition = register.sector_definition_for("arrendamiento")
    assert arrendamiento_definition is not None
    assert arrendamiento_definition.letra == SectorDiferenciadoLetra.from_registry("a")
    assert register.sector_definition_for("unknown") is None


def test_sectorized_current_entry_coverage_requires_common_and_every_declared_sector() -> None:
    """The common scope remains a required current-year declaration beside each sector."""
    sector_definitions = (
        _sector("retail", SectorDiferenciadoLetra.from_registry("a"), "4711"),
        _sector("leasing", SectorDiferenciadoLetra.from_registry("a"), "6491"),
    )
    register = ProrrataRegister(
        entries=(
            _general_entry(),
            _general_entry(sector_id="retail"),
            _general_entry(sector_id="leasing"),
        ),
        sector_definitions=sector_definitions,
    )

    assert register.has_complete_current_entry_coverage(_HORIZON) is True


def test_sectorized_current_entry_coverage_refuses_missing_common_or_declared_scope() -> None:
    """An omitted common row or declared sector is never interpreted as a negative declaration."""
    sector_definitions = (
        _sector("retail", SectorDiferenciadoLetra.from_registry("a"), "4711"),
        _sector("leasing", SectorDiferenciadoLetra.from_registry("a"), "6491"),
    )
    missing_common = ProrrataRegister(
        entries=(
            _general_entry(sector_id="retail"),
            _general_entry(sector_id="leasing"),
        ),
        sector_definitions=sector_definitions,
    )
    missing_declared_sector = ProrrataRegister(
        entries=(
            _general_entry(),
            _general_entry(sector_id="retail"),
        ),
        sector_definitions=sector_definitions,
    )

    assert missing_common.has_complete_current_entry_coverage(_HORIZON) is False
    assert missing_declared_sector.has_complete_current_entry_coverage(_HORIZON) is False


def test_sectorized_current_entry_coverage_refuses_an_extra_scope() -> None:
    """An undeclared extra sector cannot be smuggled into a complete filing declaration."""
    register = ProrrataRegister(
        entries=(
            _general_entry(),
            _general_entry(sector_id="retail"),
            _general_entry(sector_id="leasing"),
            _general_entry(sector_id="unclassified"),
        ),
        sector_definitions=(
            _sector("retail", SectorDiferenciadoLetra.from_registry("a"), "4711"),
            _sector("leasing", SectorDiferenciadoLetra.from_registry("a"), "6491"),
        ),
    )

    assert register.has_complete_current_entry_coverage(_HORIZON) is False


def test_register_rejects_duplicate_sector_definition() -> None:
    """Two sector definitions for the same sector_id are rejected."""
    with pytest.raises(pydantic.ValidationError, match="duplicate sector_id"):
        ProrrataRegister(
            sector_definitions=(
                _sector("comercio", SectorDiferenciadoLetra.from_registry("a"), "4711"),
                _sector("comercio", SectorDiferenciadoLetra.from_registry("b"), "0111"),
            ),
        )


def test_sector_definition_requires_member_codes() -> None:
    """A sector definition must group at least one activity code (min_length=1)."""
    with pytest.raises(pydantic.ValidationError):
        SectorDefinition(
            sector_id="comercio", letra=SectorDiferenciadoLetra.from_registry("a"), member_activity_codes=()
        )


def test_sector_definition_rejects_blank_member_code() -> None:
    """A blank member activity code is refused — every grouped code is a real token."""
    with pytest.raises(pydantic.ValidationError, match="blank code"):
        SectorDefinition(
            sector_id="comercio",
            letra=SectorDiferenciadoLetra.from_registry("a"),
            member_activity_codes=("4711", "   "),
        )


def test_sector_definition_letra_hydrates_from_stored_token() -> None:
    """The art. 9.1.c letra hydrates from its stored StrEnum token across a JSON cycle."""
    original = _sector("arrendamiento-financiero", SectorDiferenciadoLetra.from_registry("c"), "6491")
    restored = SectorDefinition.model_validate_json(original.model_dump_json())
    assert restored == original
    assert restored.letra == SectorDiferenciadoLetra.from_registry("c")


def _gross(
    period: str = "1T",
    *,
    sector_id: str | None = None,
    gross_cuota: str = "400.00",
    evidence_reference: str = "operator-evidence:303-1T",
) -> ProrrataOperatorGrossDeclaration:
    return ProrrataOperatorGrossDeclaration(
        ejercicio=_HORIZON - 2,
        period=Period.from_year_and_code(_HORIZON - 2, period),
        sector_id=sector_id,
        gross_cuota=Decimal(gross_cuota),
        evidence_reference=evidence_reference,
        declared_at=datetime(_HORIZON - 2, 11, 4, 9, 30, tzinfo=UTC),
    )


def test_gross_declaration_refuses_a_negative_cuota() -> None:
    with pytest.raises(pydantic.ValidationError, match="greater than or equal to 0"):
        _gross(gross_cuota="-0.01")


def test_gross_declaration_refuses_sub_cent_precision() -> None:
    with pytest.raises(pydantic.ValidationError, match="decimal places"):
        _gross(gross_cuota="400.005")


@pytest.mark.parametrize("evidence", ["", "   "])
def test_gross_declaration_refuses_empty_evidence(evidence: str) -> None:
    with pytest.raises(pydantic.ValidationError):
        _gross(evidence_reference=evidence)


def test_gross_declaration_refuses_a_period_of_another_year() -> None:
    with pytest.raises(pydantic.ValidationError, match="must belong to its ejercicio"):
        ProrrataOperatorGrossDeclaration(
            ejercicio=_HORIZON - 2,
            period=Period.from_year_and_code(_HORIZON - 1, "1T"),
            gross_cuota=Decimal("1.00"),
            evidence_reference="operator-evidence",
            declared_at=datetime(_HORIZON - 2, 11, 4, tzinfo=UTC),
        )


def test_gross_declaration_refuses_a_naive_declaration_instant() -> None:
    with pytest.raises(pydantic.ValidationError, match="timezone-aware"):
        ProrrataOperatorGrossDeclaration(
            ejercicio=_HORIZON - 2,
            period=Period.from_year_and_code(_HORIZON - 2, "1T"),
            gross_cuota=Decimal("1.00"),
            evidence_reference="operator-evidence",
            declared_at=datetime.fromisoformat(f"{_HORIZON - 2}-11-04T00:00:00"),
        )


def test_register_refuses_duplicate_gross_declarations_for_one_period_and_sector() -> None:
    with pytest.raises(pydantic.ValidationError, match="duplicate"):
        ProrrataRegister(gross_declarations=(_gross(), _gross(gross_cuota="10.00")))


def test_register_refuses_a_gross_declaration_for_an_undeclared_sector() -> None:
    with pytest.raises(pydantic.ValidationError, match="undeclared differentiated sectors"):
        ProrrataRegister(gross_declarations=(_gross(sector_id="arrendamiento"),))


def test_register_looks_gross_declarations_up_by_period_and_sector() -> None:
    sector = SectorDefinition(
        sector_id="arrendamiento",
        letra=SectorDiferenciadoLetra.from_registry("a"),
        member_activity_codes=("6820",),
    )
    whole = _gross("2T")
    sectored = _gross("2T", sector_id="arrendamiento", gross_cuota="12.34")
    register = ProrrataRegister(sector_definitions=(sector,), gross_declarations=(whole, sectored, _gross("1T")))

    assert register.gross_declaration_for(Period.from_year_and_code(_HORIZON - 2, "2T"), sector_id=None) == whole
    assert (
        register.gross_declaration_for(Period.from_year_and_code(_HORIZON - 2, "2T"), sector_id="arrendamiento")
        == sectored
    )
    assert register.gross_declaration_for(Period.from_year_and_code(_HORIZON - 2, "3T"), sector_id=None) is None
    assert register.gross_declarations_for_period(Period.from_year_and_code(_HORIZON - 2, "2T")) == (whole, sectored)
