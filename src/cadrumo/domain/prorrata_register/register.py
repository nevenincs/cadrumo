"""Per-ejercicio cross-period IVA prorrata register (LIVA arts. 102-106).

The provisional-to-definitive IVA prorrata lifecycle is inherently cross-year:
under prorrata general only the deduction percentage of soportado is deductible
in each liquidation period (art. 104.Uno); the percentage provisionally
applicable each year is the prior year's definitive (art. 105.Uno), with the
regulated alternatives of an AEAT-authorised provisional (art. 105.Dos) and the
inicio-de-actividades proposed percentage (art. 105.Tres via art. 111.Dos); the
last liquidation of the year computes the definitive prorrata from the year's
actual operations and regularises the provisional deductions (art. 105.Cuatro).

This module is the CARRY HOME for that lifecycle: a durable per-ejercicio
:class:`ProrrataRegister`, one :class:`ProrrataRegisterEntry` per
``(ejercicio, sector)`` carrying the regime, the provisional percentage in force
with its regulated :class:`~core.prorrata_register.ProrrataProvisionalProvenance`, and — once
settled — the definitive percentage with the annual volume inputs it derived
from. The pure precedence-ladder resolver
(:func:`resolve_provisional_percentage`) selects the in-force provisional
percentage among candidate provenances (authorised/inicio outranking the carried
prior definitive) and returns a visible unresolved state rather than any
fabricated default — no percentage is ever assumed.

This is a taxpayer-fact store, sibling to :mod:`domain.bienes_inversion`: it
holds the per-ejercicio percentages and their provenance, never the regulatory
constants. The prorrata compute substrate (:mod:`domain.iva`:
``compute_prorrata_definitiva_anual``, ``compute_regularizacion_prorrata_particionada``)
is consumed at settlement, not re-implemented here, and this module reads no
secure-object store — the seed, in-year apportionment, and settlement write-back
live in the application layer.

See Also:
    :mod:`adapters.persistence.profile.prorrata_register`
        FINANCIAL secure-object repository that stores the register singleton.
    :mod:`domain.iva`
        Legal prorrata substrate that computes the definitive percentage from
        annual volumes and the art. 105.Cuatro regularisation cuota.
    :mod:`domain.bienes_inversion`
        Sibling per-taxpayer-fact register whose shape this mirrors.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import Final, Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.decimal.constants import HUNDRED
from ...core.errors.hierarchy import CadrumoError, pydantic_validation_boundary
from ...core.filing_year import FilingYear
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period, PeriodKind
from ...core.prorrata_register import (
    ProrrataActivityRowType,
    ProrrataEspecialTransitionKind,
    ProrrataProvisionalProvenance,
    ProrrataRegisterRegime,
    SectorDiferenciadoLetra,
)
from ...domain.calculations.registry.form_codes import (
    exceeds_form_bound_for,
    require_form_width_for,
    resolve_form_codes,
)
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    load_governed_model_json,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ..calculations.registry.prorrata_register_catalogue import (
    carried_prior_definitiva_prorrata_provenance,
    especial_prorrata_register_regime,
    general_prorrata_register_regime,
    ninguna_prorrata_register_regime,
    opcion_prorrata_transition,
    prorrata_provenance_precedence,
    prorrata_referenced_provenances,
    require_prorrata_provenance,
    require_prorrata_register_regime,
    require_prorrata_transition,
    require_sector_diferenciado_letra,
    revocacion_prorrata_transition,
)
from ..calculations.registry.schema_references import RegistrySnapshotRef


class ProrrataRegisterError(CadrumoError):
    """Raised when a prorrata-register record is structurally invalid."""


class ProrrataRegisterValidationError(ProrrataRegisterError):
    """Raised when a prorrata-register model fails Pydantic validation."""


PRORRATA_REGISTER_SCHEMA_VERSION = "3"
"""Forward-compatible schema version stamped onto every record in this module."""

_READABLE_LEGACY_SCHEMA_VERSIONS: Final[frozenset[str]] = frozenset({"2"})
"""Stored schema versions this build reads forward without rewriting their facts.

Schema 3 only adds the optional operator gross-base collection to the register;
every schema-2 entry, sector and activity row means exactly what it meant, so a
schema-2 record is read with its version stamp moved forward and nothing else
touched. Schema 1 predates the regime and sector axes and stays unreadable.
"""

_OPERATOR_GROSS_PERIOD_KINDS: Final[frozenset[PeriodKind]] = frozenset({PeriodKind.QUARTERLY, PeriodKind.MONTHLY})


def _read_schema_version_forward(value: str, *, record: str) -> str:
    """Return the current schema version for a current or readable legacy stamp.

    Raises:
        ProrrataRegisterValidationError: When ``value`` is neither the current
            version nor a legacy version this build reads forward.
    """
    if value == PRORRATA_REGISTER_SCHEMA_VERSION or value in _READABLE_LEGACY_SCHEMA_VERSIONS:
        return PRORRATA_REGISTER_SCHEMA_VERSION
    raise ProrrataRegisterValidationError(f"unsupported {record} schema_version {value!r}")


# The ejercicio range is enforced by the FilingYear annotation on every entry,
# whose bounds live in core.filing_year. Two local constants restated those
# bounds here and nothing read them, so the range they described was never the
# one applied. The domain note they carried is worth keeping: IVA prorrata
# (LIVA arts. 102-106) predates the lower bound, but a pre-2000 ejercicio can
# never be a modelled filing year.


def _referenced_provenances(*, authority: GovernedFactSource) -> frozenset[ProrrataProvisionalProvenance]:
    """Resolve the registry-declared document-backed provenance partition."""
    return prorrata_referenced_provenances(authority=authority)


def _provenance_precedence(*, authority: GovernedFactSource) -> tuple[ProrrataProvisionalProvenance, ...]:
    """Resolve the registry-declared art. 105 precedence ladder."""
    return prorrata_provenance_precedence(authority=authority)


class ProrrataEspecialTransitionEvidence(BaseModel):
    """Evidence for one Modelo 303 prorrata-especial transition.

    The voluntary special-prorrata choice and its revocation are filing facts,
    not inferred descriptions of a register regime.  A single discriminated
    transition keeps their mutual exclusion structural while its reference
    retains the operator evidence that supports the filing projection.

    The enclosing :class:`ProrrataRegisterEntry` owns the ejercicio and sector,
    so this child deliberately carries only the closed legal transition and its
    durable operator-held reference.
    """

    model_config = STRICT_FROZEN_CONFIG

    kind: ProrrataEspecialTransitionKind
    evidence_reference: str = Field(min_length=1, max_length=256)

    @field_validator("evidence_reference")
    @classmethod
    @pydantic_validation_boundary
    def _evidence_reference_is_not_blank(cls, value: str) -> str:
        """Refuse whitespace-only evidence before it reaches encrypted storage."""
        if not value.strip():
            raise ProrrataRegisterValidationError("prorrata especial transition evidence_reference must not be blank")
        return value

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate the transition kind against ``authority``."""
        selected = require_explicit_authority(
            authority, subject="ProrrataEspecialTransitionEvidence.validate_governed_facts"
        )
        normalized = require_prorrata_transition(self.kind, authority=selected)
        if normalized != self.kind:
            return self.model_copy(update={"kind": normalized})
        return self


class SectorDefinition(BaseModel):
    """One operator-declared differentiated sector (LIVA arts. 9.1.c / 101).

    Strict, frozen, no extra fields. The art. 9.1.c partition of a taxpayer's
    activities into differentiated sectors is a legal judgment the ledger cannot
    infer (which CNAE groups are run, whether their prorrata percentages diverge
    by more than 50 percentage points, whether a special-regime activity is
    present), so it is operator-declared: each sector carries a stable
    ``sector_id`` (the key the register entries and the ledger rows reference),
    the member activity codes it groups, and the :class:`~core.prorrata_register.SectorDiferenciadoLetra`
    that makes it differentiated. Fail-closed: a register with no sector
    definitions is a whole-entity register (``sector_id = None`` throughout), the
    landed cross-period behaviour, never a silently inferred partition.

    Attributes:
        sector_id: Stable identifier the register entries and ledger rows
            reference. Must match the ``sector_id`` on the per-sector
            :class:`ProrrataRegisterEntry` rows.
        letra: The :class:`~core.prorrata_register.SectorDiferenciadoLetra` (art. 9.1.c letra
            a'/b'/c'/d') on which this sector is differentiated.
        member_activity_codes: The CNAE / IAE-epígrafe activity codes grouped
            into this sector. Non-empty: a declared sector groups at least one
            activity. Recorded for provenance and operator audit; the per-sector
            routing keys on ``sector_id``, never on these codes.
    """

    model_config = STRICT_FROZEN_CONFIG

    sector_id: str = Field(min_length=1, max_length=64)
    letra: SectorDiferenciadoLetra
    member_activity_codes: tuple[str, ...] = Field(min_length=1)

    @field_validator("member_activity_codes")
    @classmethod
    @pydantic_validation_boundary
    def _member_codes_non_empty_tokens(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject a blank member activity code — every grouped code is a real token."""
        for code in value:
            if not code.strip():
                raise ProrrataRegisterValidationError("member_activity_codes must not contain a blank code")
        return value

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate the sector letter against ``authority``."""
        selected = require_explicit_authority(authority, subject="SectorDefinition.validate_governed_facts")
        normalized = require_sector_diferenciado_letra(self.letra, authority=selected)
        if normalized != self.letra:
            return self.model_copy(update={"letra": normalized})
        return self


def _activity_slots(*, authority: GovernedFactSource | None = None) -> int:
    selected = require_governed_fact_authority(authority, subject="m303.prorrata.activity_slots")
    return int(resolve_form_codes("form-row-codes", authority=selected).code("m303.prorrata.activity_slots"))


class ProrrataActivityRow(BaseModel):
    """One canonical Modelo 303 per-activity prorrata filing row.

    The five official DP30305 rows are taxpayer facts, not copies of the
    register's global percentage or five families of numbered scalar inputs.
    ``activity_id`` gives a durable operator identity while ``slot`` records
    the reviewed fixed-row projection (1 through 5).  The registry owns the
    revision-specific boxes and byte geometry; this child owns only the typed
    row facts and their evidence reference.
    """

    model_config = STRICT_FROZEN_CONFIG

    ejercicio: FilingYear
    activity_id: str = Field(min_length=1, max_length=128)
    slot: int = Field(ge=1)
    cnae_code: str = Field(min_length=1, max_length=16, pattern=r"^\d+$")
    operaciones_total: Decimal = Field(ge=Decimal("0"))
    operaciones_con_derecho: Decimal = Field(ge=Decimal("0"))
    prorrata_type: ProrrataActivityRowType
    percentage: Decimal = Field(ge=Decimal("0"), le=HUNDRED)
    evidence_reference: str = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _deductible_operations_do_not_exceed_total(self) -> ProrrataActivityRow:
        """Reject a row whose declared right-bearing volume exceeds its total."""
        if self.operaciones_con_derecho > self.operaciones_total:
            raise ProrrataRegisterValidationError(
                "operaciones_con_derecho must not exceed operaciones_total for an activity row",
            )
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate slot bounds and CNAE width against ``authority``."""
        selected = require_explicit_authority(authority, subject="ProrrataActivityRow.validate_governed_facts")
        if exceeds_form_bound_for(self.slot, "m303.prorrata.activity_slots", authority=selected):
            raise ProrrataRegisterValidationError(f"activity row slot {self.slot} is past the form's declared rows")
        require_form_width_for(self.cnae_code, "m303.prorrata.cnae_digits", authority=selected)
        return self


class ProrrataRegisterEntry(BaseModel):
    """One ``(ejercicio, sector)`` entry in the cross-period prorrata register.

    Strict, frozen, no extra fields. Carries the regime in force, the provisional
    percentage with its regulated provenance (and, for the referenced
    provenances, its authorisation/proposal reference), and — populated only at
    settlement — the definitive percentage with the annual volume inputs it
    derived from. The provisional, referenced, and settlement field groups each
    travel together (present or absent as a unit), enforced by
    :meth:`_validate_field_coupling`.

    Attributes:
        ejercicio: Filing year the entry covers.
        regime: :class:`~core.prorrata_register.ProrrataRegisterRegime` in force for the ejercicio.
        especial_transition: The :class:`ProrrataEspecialTransitionEvidence` for
            an art. 103.Dos option or its revocation evidenced *in this*
            ejercicio, or ``None`` when the regime merely continues. Required
            rather than defaulted: a regime is durable state, so an absent
            transition must be an explicit declaration and never an omission.
        sector_id: Sector identifier for a sectores-diferenciados register, or
            ``None`` for the whole-entity register. Present from birth so
            sectores land without migration; the per-sector compute is deferred.
        interrupted: The art. 105.Cinco "sin operaciones" marker — ``True`` when
            the taxpayer (or the differentiated sector) performed no operations
            during the ejercicio. Distinct from the ``ninguna`` regime (an
            *active* year under no prorrata): an interrupted year is *inactive*.
            An interrupted entry carries no provisional or definitive percentage
            and no volume inputs; the three-active-years seed walk skips it. The
            register thereby retains a truthful active/inactive history.
        provisional_percentage: The provisional deduction percentage (0-100) in
            force during the year's liquidations (art. 104.Uno + 105.Uno), or
            ``None`` when no percentage has resolved yet (never a fabricated
            default).
        provisional_provenance: The :class:`~core.prorrata_register.ProrrataProvisionalProvenance`
            the provisional percentage came from. Present iff
            ``provisional_percentage`` is present.
        authorisation_reference: The AEAT authorisation (art. 105.Dos) or
            inicio-de-actividades proposal (art. 105.Tres) reference. Required iff
            ``provisional_provenance`` is a referenced provenance; forbidden
            otherwise.
        definitive_percentage: The definitive deduction percentage (0-100)
            computed at settlement from the annual volumes (art. 105.Cuatro), or
            ``None`` before settlement.
        definitive_volume_con_derecho: The annual con-derecho operations volume
            the definitive percentage derived from. Present iff
            ``definitive_percentage`` is present.
        definitive_volume_sin_derecho: The annual sin-derecho operations volume
            the definitive percentage derived from. Present iff
            ``definitive_percentage`` is present.
        source_observation_ref: The prior settlement observation identity a
            ``carried_prior_definitiva`` entry was seeded from, so the register
            stays cross-checkable against the prior filing. Permitted only for the
            carried provenance.
        schema_version: Forward-compatible schema version. ``"3"``; a stored
            ``"2"`` entry is read forward unchanged.
    """

    model_config = STRICT_FROZEN_CONFIG

    ejercicio: FilingYear
    regime: ProrrataRegisterRegime
    especial_transition: ProrrataEspecialTransitionEvidence | None
    sector_id: str | None = Field(default=None, min_length=1, max_length=64)
    interrupted: bool = False
    provisional_percentage: Decimal | None = Field(default=None, ge=Decimal("0"), le=HUNDRED)
    provisional_provenance: ProrrataProvisionalProvenance | None = None
    authorisation_reference: str | None = Field(default=None, min_length=1)
    definitive_percentage: Decimal | None = Field(default=None, ge=Decimal("0"), le=HUNDRED)
    definitive_volume_con_derecho: Decimal | None = Field(default=None, ge=Decimal("0"))
    definitive_volume_sin_derecho: Decimal | None = Field(default=None, ge=Decimal("0"))
    source_observation_ref: str | None = Field(default=None, min_length=1)
    source_registry_snapshot_refs: tuple[RegistrySnapshotRef, ...]
    schema_version: str = PRORRATA_REGISTER_SCHEMA_VERSION

    @field_validator("schema_version")
    @classmethod
    @pydantic_validation_boundary
    def _schema_version_supported(cls, value: str) -> str:
        """Read a stored schema-2 entry forward unchanged; refuse every other stamp."""
        return _read_schema_version_forward(value, record="ProrrataRegisterEntry")

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_field_coupling(self) -> ProrrataRegisterEntry:
        """Enforce structural coupling of interrupted, provisional, and settlement groups."""
        _validate_interrupted_entry_fields(self)
        _validate_provisional_pair(self)
        _validate_settlement_field_coupling(self)
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate regime, provenance, and transition rules against ``authority``."""
        selected = require_explicit_authority(authority, subject="ProrrataRegisterEntry.validate_governed_facts")
        regime = require_prorrata_register_regime(self.regime, authority=selected)
        provenance = (
            None
            if self.provisional_provenance is None
            else require_prorrata_provenance(self.provisional_provenance, authority=selected)
        )
        updates: dict[str, object] = {}
        if regime != self.regime:
            updates["regime"] = regime
        if provenance != self.provisional_provenance:
            updates["provisional_provenance"] = provenance
        normalized = self.model_copy(update=updates) if updates else self
        _validate_provisional_authorisation_coupling(normalized, authority=selected)
        _validate_source_observation_provenance(normalized, authority=selected)
        _validate_registry_snapshot_coordinates(normalized, authority=selected)
        _validate_especial_transition_regime(normalized, authority=selected)
        return normalized


def _validate_interrupted_entry_fields(entry: ProrrataRegisterEntry) -> None:
    """Keep an interrupted exercise free from every active-operation field."""
    fields = (
        entry.provisional_percentage,
        entry.provisional_provenance,
        entry.authorisation_reference,
        entry.definitive_percentage,
        entry.definitive_volume_con_derecho,
        entry.definitive_volume_sin_derecho,
        entry.source_observation_ref,
    )
    if entry.interrupted and any(field is not None for field in fields):
        raise ProrrataRegisterValidationError(
            "an interrupted (sin operaciones) ejercicio carries no provisional/definitive percentage, "
            "volume inputs, authorisation, or source-observation reference"
        )


def _validate_provisional_pair(entry: ProrrataRegisterEntry) -> None:
    """Validate structural pairing of provisional percentage and provenance."""
    if (entry.provisional_percentage is None) != (entry.provisional_provenance is None):
        raise ProrrataRegisterValidationError(
            "provisional_percentage and provisional_provenance must be present or absent together"
        )


def _validate_provisional_authorisation_coupling(
    entry: ProrrataRegisterEntry,
    *,
    authority: GovernedFactSource,
) -> None:
    """Validate that referenced provenances and authorisation references agree."""
    referenced = entry.provisional_provenance in _referenced_provenances(authority=authority)
    if referenced and entry.authorisation_reference is None:
        raise ProrrataRegisterValidationError(
            f"provenance {entry.provisional_provenance} requires an authorisation_reference"
        )
    if not referenced and entry.authorisation_reference is not None:
        raise ProrrataRegisterValidationError(
            "authorisation_reference is permitted only for an AEAT-authorised or inicio-actividad provenance"
        )


def _validate_settlement_field_coupling(entry: ProrrataRegisterEntry) -> None:
    """Require definitive percentage and both annual volume inputs as one group."""
    settlement_fields = (
        entry.definitive_percentage,
        entry.definitive_volume_con_derecho,
        entry.definitive_volume_sin_derecho,
    )
    present = [field is not None for field in settlement_fields]
    if any(present) and not all(present):
        raise ProrrataRegisterValidationError(
            "definitive_percentage and both definitive volume inputs must be present or absent together"
        )


def _validate_source_observation_provenance(
    entry: ProrrataRegisterEntry,
    *,
    authority: GovernedFactSource,
) -> None:
    """Restrict source observations to the carried-prior-definitive lifecycle."""
    if (
        entry.source_observation_ref is not None
        and entry.provisional_provenance != carried_prior_definitiva_prorrata_provenance(authority=authority)
    ):
        raise ProrrataRegisterValidationError(
            "source_observation_ref is permitted only for a carried_prior_definitiva entry"
        )


def _validate_registry_snapshot_coordinates(
    entry: ProrrataRegisterEntry,
    *,
    authority: GovernedFactSource,
) -> None:
    """Require the producing registry coordinate for every derived percentage."""
    carries_prior_definitive = entry.provisional_provenance == carried_prior_definitiva_prorrata_provenance(
        authority=authority
    )
    if carries_prior_definitive and not entry.source_registry_snapshot_refs:
        raise ProrrataRegisterValidationError("carried-prior prorrata values require source_registry_snapshot_refs")


def _validate_especial_transition_regime(
    entry: ProrrataRegisterEntry,
    *,
    authority: GovernedFactSource,
) -> None:
    """Require the regime declared by a typed especial option or revocation."""
    transition = entry.especial_transition
    if transition is None:
        return
    is_option = transition.kind == opcion_prorrata_transition(authority=authority)
    required_regime = (
        especial_prorrata_register_regime(authority=authority)
        if is_option
        else general_prorrata_register_regime(authority=authority)
    )
    if entry.regime != required_regime:
        verb = "option" if is_option else "revocation"
        raise ProrrataRegisterValidationError(
            f"prorrata especial {verb} requires current {required_regime.value} regime"
        )


class ProrrataProvisionalResolution(BaseModel):
    """Outcome of the precedence-ladder resolution of the in-force provisional percentage.

    Attributes:
        percentage: The in-force provisional deduction percentage (0-100), or
            ``None`` when the ladder resolved no value (the visible unresolved
            state — the caller surfaces an advisory, never a silent default).
        provenance: The winning :class:`~core.prorrata_register.ProrrataProvisionalProvenance`, or
            ``None`` when unresolved.
    """

    model_config = STRICT_FROZEN_CONFIG

    percentage: Decimal | None
    provenance: ProrrataProvisionalProvenance | None

    @property
    def resolved(self) -> bool:
        """Whether the ladder resolved a percentage."""
        return self.percentage is not None


def resolve_provisional_percentage(
    candidates: Iterable[ProrrataRegisterEntry],
    *,
    authority: GovernedFactSource | None = None,
) -> ProrrataProvisionalResolution:
    """Resolve the in-force provisional percentage among candidate entries by the LIVA art. 105 ladder.

    Applies the single declared precedence ladder (:func:`_provenance_precedence`):
    an AEAT-authorised (art. 105.Dos) or inicio-de-actividades (art. 105.Tres)
    provisional percentage outranks the carried prior definitive (art. 105.Uno).
    Only candidates that actually carry a provisional percentage participate; a
    candidate recording a regime but no percentage does not contribute a value.
    When no candidate carries a percentage the result is the visible unresolved
    state (both fields ``None``) — never a fabricated default.

    Args:
        candidates: Register entries to resolve among. In the normal register
            this is the (at most one) entry for a ``(ejercicio, sector)`` key; the
            seeding/override recording path supplies several provenance candidates.
        authority: Explicit governed-fact authority for the precedence ladder.

    Returns:
        A :class:`ProrrataProvisionalResolution` naming the winning percentage and
        provenance, or both ``None`` when unresolved.
    """
    selected = require_governed_fact_authority(authority, subject="resolve_provisional_percentage")
    precedence = _provenance_precedence(authority=selected)
    winner: ProrrataRegisterEntry | None = None
    winning_rank: int | None = None
    for entry in candidates:
        if entry.provisional_percentage is None or entry.provisional_provenance is None:
            continue
        rank = precedence.index(entry.provisional_provenance)
        if winning_rank is None or rank < winning_rank:
            winner = entry
            winning_rank = rank
    if winner is None:
        return ProrrataProvisionalResolution(percentage=None, provenance=None)
    return ProrrataProvisionalResolution(
        percentage=winner.provisional_percentage,
        provenance=winner.provisional_provenance,
    )


class ProrrataOperatorGrossDeclaration(BaseModel):
    """Operator-declared gross deducible cuota of one earlier liquidation period.

    The annual regularisation (LIVA art. 105.Cuatro) applies the definitive
    percentage to the gross cuotas each earlier liquidation of the year deducted
    under the provisional percentage. When that liquidation was entered by hand
    the ledger holds no input IVA for it, so its gross base is unknown; this
    record lets the operator state it with a supporting document. It is a
    declared fact, never a ledger-derived one: the regularisation uses it only
    for a period whose ledger holds no deducible input, and a ledger that does
    hold input for the period must agree with it.

    Attributes:
        ejercicio: Filing year of the liquidation period.
        period: The Modelo 303 liquidation period (a quarter or a month).
        sector_id: Differentiated sector the gross cuota belongs to, or
            ``None`` for the whole entity.
        gross_cuota: Gross deducible cuota before prorrata, in euros and cents.
        evidence_reference: Operator-held document supporting the figure.
        provenance: Always ``operator_declared``.
        declared_at: When the operator declared it (timezone-aware).
    """

    model_config = STRICT_FROZEN_CONFIG

    ejercicio: FilingYear
    period: Period
    sector_id: str | None = Field(default=None, min_length=1, max_length=64)
    gross_cuota: Decimal = Field(ge=Decimal("0"), decimal_places=2)
    evidence_reference: str = Field(min_length=1, max_length=256)
    provenance: Literal["operator_declared"] = "operator_declared"
    declared_at: datetime

    @field_validator("evidence_reference")
    @classmethod
    @pydantic_validation_boundary
    def _evidence_reference_is_not_blank(cls, value: str) -> str:
        """Refuse whitespace-only evidence before it reaches encrypted storage."""
        if not value.strip():
            raise ProrrataRegisterValidationError("operator gross declaration evidence_reference must not be blank")
        return value

    @field_validator("declared_at")
    @classmethod
    @pydantic_validation_boundary
    def _declared_at_is_aware(cls, value: datetime) -> datetime:
        """Keep the declaration instant unambiguous across time zones."""
        if value.tzinfo is None or value.utcoffset() is None:
            raise ProrrataRegisterValidationError("operator gross declaration declared_at must be timezone-aware")
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _period_is_a_liquidation_of_the_ejercicio(self) -> ProrrataOperatorGrossDeclaration:
        """Require a quarterly or monthly liquidation period inside the declared ejercicio."""
        if self.period.filing_year != self.ejercicio:
            raise ProrrataRegisterValidationError("operator gross declaration period must belong to its ejercicio")
        if self.period.kind not in _OPERATOR_GROSS_PERIOD_KINDS:
            raise ProrrataRegisterValidationError(
                "operator gross declaration period must be a quarterly or monthly liquidation period"
            )
        return self

    @property
    def key(self) -> tuple[Period, str | None]:
        """Return the ``(period, sector)`` identity; the period carries the ejercicio."""
        return self.period, self.sector_id


class ProrrataRegister(BaseModel):
    """Encrypted JSON document holding the per-ejercicio prorrata register.

    Holds one :class:`ProrrataRegisterEntry` per ``(ejercicio, sector_id)`` key;
    a duplicate key is rejected at construction. The regime and sector axes are
    present from birth so prorrata especial and sectores diferenciados land
    without a schema migration (no-legacy-compatibility).

    Attributes:
        schema_version: Forward-compatible schema version. ``"3"``; a stored
            ``"2"`` register is read forward unchanged.
        entries: Tuple of :class:`ProrrataRegisterEntry` rows.
        sector_definitions: The operator-declared differentiated-sector partition
            (LIVA arts. 9.1.c / 101). Empty for a whole-entity register — the
            fail-closed default; when non-empty every per-sector
            :class:`ProrrataRegisterEntry` ``sector_id`` and every sectored
            ledger row references one of these declared sectors.
        activity_rows: Canonical, evidence-carrying Modelo 303 per-activity
            prorrata rows.  They are keyed by ``(ejercicio, activity_id)`` and
            retain their fixed official row slot without owning any global
            prorrata result.
        gross_declarations: Operator-declared gross deducible cuotas of earlier
            liquidation periods, one per ``(period, sector)``; each sector
            declaration names a declared differentiated sector.
    """

    model_config = STRICT_FROZEN_CONFIG

    schema_version: str = PRORRATA_REGISTER_SCHEMA_VERSION
    entries: tuple[ProrrataRegisterEntry, ...] = ()
    sector_definitions: tuple[SectorDefinition, ...] = ()
    activity_rows: tuple[ProrrataActivityRow, ...] = ()
    gross_declarations: tuple[ProrrataOperatorGrossDeclaration, ...] = ()

    @field_validator("schema_version")
    @classmethod
    @pydantic_validation_boundary
    def _schema_version_supported(cls, value: str) -> str:
        """Read a stored schema-2 register forward; it holds no gross declarations."""
        return _read_schema_version_forward(value, record="ProrrataRegister")

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _keys_unique(self) -> ProrrataRegister:
        """Reject a register that carries two entries for the same (ejercicio, sector_id)."""
        seen = [(entry.ejercicio, entry.sector_id) for entry in self.entries]
        if len(seen) != len(set(seen)):
            raise ProrrataRegisterValidationError("register carries duplicate (ejercicio, sector) entries")
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _sector_definitions_unique(self) -> ProrrataRegister:
        """Reject a register that declares two sector definitions for the same sector_id."""
        sector_ids = [definition.sector_id for definition in self.sector_definitions]
        if len(sector_ids) != len(set(sector_ids)):
            raise ProrrataRegisterValidationError("register carries duplicate sector_id definitions")
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _activity_row_keys_unique(self) -> ProrrataRegister:
        """Keep each activity identity and fixed row slot unambiguous per year."""
        activity_keys = [(row.ejercicio, row.activity_id) for row in self.activity_rows]
        if len(activity_keys) != len(set(activity_keys)):
            raise ProrrataRegisterValidationError("register carries duplicate (ejercicio, activity_id) activity rows")
        slot_keys = [(row.ejercicio, row.slot) for row in self.activity_rows]
        if len(slot_keys) != len(set(slot_keys)):
            raise ProrrataRegisterValidationError("register carries duplicate (ejercicio, slot) activity rows")
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _gross_declarations_are_unique_and_sector_bound(self) -> ProrrataRegister:
        """Keep one gross declaration per (period, sector), each naming a declared sector."""
        keys = [declaration.key for declaration in self.gross_declarations]
        if len(keys) != len(set(keys)):
            raise ProrrataRegisterValidationError(
                "register carries duplicate (ejercicio, period, sector) gross declarations"
            )
        declared = set(self.sector_ids())
        unknown = sorted(
            {
                declaration.sector_id
                for declaration in self.gross_declarations
                if declaration.sector_id is not None and declaration.sector_id not in declared
            }
        )
        if unknown:
            raise ProrrataRegisterValidationError(
                f"gross declarations reference undeclared differentiated sectors {tuple(unknown)}"
            )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _transitions_are_continuous_and_unambiguous(self) -> ProrrataRegister:
        """Enforce structural per-ejercicio transition kind and reference uniqueness."""
        kinds_by_ejercicio, references_by_ejercicio = _especial_transition_evidence(self.entries)
        _validate_one_transition_kind_per_ejercicio(kinds_by_ejercicio)
        _validate_one_transition_reference_per_ejercicio(references_by_ejercicio)
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate cross-year transition continuity against ``authority``."""
        selected = require_explicit_authority(authority, subject="ProrrataRegister.validate_governed_facts")
        _validate_option_follows_no_prior_especial_state(self, authority=selected)
        _validate_revocation_prior_especial_state(self, authority=selected)
        return self

    @property
    def is_sectorized(self) -> bool:
        """Whether the register declares a differentiated-sector partition.

        Fail-closed: ``False`` (whole-entity) when no sector definition exists,
        so a taxpayer with no declared partition keeps the landed cross-period
        behaviour byte-identical.
        """
        return bool(self.sector_definitions)

    def sector_ids(self) -> tuple[str, ...]:
        """Return the declared sector ids, in declaration order."""
        return tuple(definition.sector_id for definition in self.sector_definitions)

    def sector_definition_for(self, sector_id: str) -> SectorDefinition | None:
        """Return the declared :class:`SectorDefinition` for ``sector_id``, or ``None``."""
        for definition in self.sector_definitions:
            if definition.sector_id == sector_id:
                return definition
        return None

    def entries_for_ejercicio(self, ejercicio: int) -> tuple[ProrrataRegisterEntry, ...]:
        """Return every entry recorded for ``ejercicio`` across all sectors."""
        return tuple(entry for entry in self.entries if entry.ejercicio == ejercicio)

    def has_complete_current_entry_coverage(self, ejercicio: int) -> bool:
        """Whether every declared prorrata scope has an explicit current entry.

        A whole-entity register has exactly one ``None`` sector scope. Once
        sectors are declared, the common whole-entity scope remains required
        alongside every differentiated sector: a filing-wide Modelo 303
        reduction is valid only when the current ejercicio has exactly one
        entry for that complete set. It must not turn an absent declaration
        into ``NO``.
        """
        current_sector_ids = {entry.sector_id for entry in self.entries_for_ejercicio(ejercicio)}
        expected_sector_ids = {None, *self.sector_ids()} if self.is_sectorized else {None}
        return current_sector_ids == expected_sector_ids

    def activity_rows_for_ejercicio(self, ejercicio: int) -> tuple[ProrrataActivityRow, ...]:
        """Return the year's canonical activity rows in official fixed-slot order."""
        rows = (row for row in self.activity_rows if row.ejercicio == ejercicio)
        return tuple(sorted(rows, key=lambda row: row.slot))

    def requires_activity_rows_for(
        self,
        ejercicio: int,
        *,
        authority: GovernedFactSource | None = None,
    ) -> bool:
        """Whether the recorded prorrata regime makes the five rows applicable."""
        selected = require_governed_fact_authority(authority, subject="ProrrataRegister.requires_activity_rows_for")
        no_prorrata = ninguna_prorrata_register_regime(authority=selected)
        return any(
            not entry.interrupted and entry.regime != no_prorrata for entry in self.entries_for_ejercicio(ejercicio)
        )

    def activity_rows_complete_for(
        self,
        ejercicio: int,
        *,
        authority: GovernedFactSource | None = None,
    ) -> bool:
        """Whether an applicable year has exactly the declared official rows."""
        selected = require_governed_fact_authority(authority, subject="ProrrataRegister.activity_rows_complete_for")
        if not self.requires_activity_rows_for(ejercicio, authority=selected):
            return True
        rows = self.activity_rows_for_ejercicio(ejercicio)
        slots = range(1, _activity_slots(authority=selected) + 1)
        return len(rows) == len(slots) and {row.slot for row in rows} == set(slots)

    def entry_for(self, ejercicio: int, *, sector_id: str | None = None) -> ProrrataRegisterEntry | None:
        """Return the entry for a ``(ejercicio, sector_id)`` key, or ``None`` when absent."""
        for entry in self.entries:
            if entry.ejercicio == ejercicio and entry.sector_id == sector_id:
                return entry
        return None

    def gross_declaration_for(
        self,
        period: Period,
        *,
        sector_id: str | None = None,
    ) -> ProrrataOperatorGrossDeclaration | None:
        """Return the operator gross declaration for ``(period, sector_id)``, or ``None``."""
        for declaration in self.gross_declarations:
            if declaration.key == (period, sector_id):
                return declaration
        return None

    def gross_declarations_for_period(self, period: Period) -> tuple[ProrrataOperatorGrossDeclaration, ...]:
        """Return every operator gross declaration of one liquidation period, across sectors."""
        return tuple(declaration for declaration in self.gross_declarations if declaration.period == period)

    def with_gross_declarations(
        self,
        gross_declarations: tuple[ProrrataOperatorGrossDeclaration, ...],
    ) -> ProrrataRegister:
        """Return this register holding ``gross_declarations``, every other record unchanged."""
        return ProrrataRegister(
            entries=self.entries,
            sector_definitions=self.sector_definitions,
            activity_rows=self.activity_rows,
            gross_declarations=gross_declarations,
        )

    def resolve_provisional(
        self,
        ejercicio: int,
        *,
        sector_id: str | None = None,
        authority: GovernedFactSource | None = None,
    ) -> ProrrataProvisionalResolution:
        """Resolve the in-force provisional percentage for a ``(ejercicio, sector_id)`` key.

        Filters the register to the key's entry and applies
        :func:`resolve_provisional_percentage`, returning the visible unresolved
        state when no percentage is recorded.
        """
        entry = self.entry_for(ejercicio, sector_id=sector_id)
        return resolve_provisional_percentage(() if entry is None else (entry,), authority=authority)


def _especial_transition_evidence(
    entries: tuple[ProrrataRegisterEntry, ...],
) -> tuple[
    dict[int, set[ProrrataEspecialTransitionKind]],
    dict[int, set[str]],
]:
    """Collect the transition kinds and evidence references declared per exercise."""
    kinds_by_ejercicio: dict[int, set[ProrrataEspecialTransitionKind]] = {}
    references_by_ejercicio: dict[int, set[str]] = {}
    for entry in entries:
        transition = entry.especial_transition
        if transition is None:
            continue
        kinds_by_ejercicio.setdefault(entry.ejercicio, set()).add(transition.kind)
        references_by_ejercicio.setdefault(entry.ejercicio, set()).add(transition.evidence_reference)
    return kinds_by_ejercicio, references_by_ejercicio


def _validate_one_transition_kind_per_ejercicio(
    kinds_by_ejercicio: dict[int, set[ProrrataEspecialTransitionKind]],
) -> None:
    """Reject option and revocation evidence asserted for the same exercise."""
    contradictory_ejercicios = tuple(ejercicio for ejercicio, kinds in kinds_by_ejercicio.items() if len(kinds) > 1)
    if contradictory_ejercicios:
        raise ProrrataRegisterValidationError(
            "register carries contradictory prorrata especial option and revocation evidence for "
            f"ejercicio(s) {contradictory_ejercicios}"
        )


def _validate_one_transition_reference_per_ejercicio(
    references_by_ejercicio: dict[int, set[str]],
) -> None:
    """Reject divergent transition-evidence references for one exercise."""
    conflicting_reference_ejercicios = tuple(
        ejercicio for ejercicio, references in references_by_ejercicio.items() if len(references) > 1
    )
    if conflicting_reference_ejercicios:
        raise ProrrataRegisterValidationError(
            "register carries conflicting prorrata especial transition evidence references for "
            f"ejercicio(s) {conflicting_reference_ejercicios}"
        )


def _validate_option_follows_no_prior_especial_state(
    register: ProrrataRegister,
    *,
    authority: GovernedFactSource,
) -> None:
    """Reject an option declared over a same-sector especial regime already in force.

    The art. 103.Dos option is an election, not a restatement: once it is in
    force the regime simply continues into the next ejercicio.  Recording a
    fresh option on top of an immediately prior especial year would let durable
    state masquerade as current-period evidence.
    """
    option_kind = opcion_prorrata_transition(authority=authority)
    especial_regime = especial_prorrata_register_regime(authority=authority)
    for entry in register.entries:
        transition = entry.especial_transition
        if transition is None or transition.kind != option_kind:
            continue
        prior_entry = register.entry_for(entry.ejercicio - 1, sector_id=entry.sector_id)
        if prior_entry is not None and prior_entry.regime == especial_regime:
            raise ProrrataRegisterValidationError(
                "prorrata especial option cannot repeat an immediately prior especial regime for "
                f"sector {entry.sector_id!r}"
            )


def _validate_revocation_prior_especial_state(
    register: ProrrataRegister,
    *,
    authority: GovernedFactSource,
) -> None:
    """Require every revocation to follow the same sector's prior especial state."""
    revocation_kind = revocacion_prorrata_transition(authority=authority)
    especial_regime = especial_prorrata_register_regime(authority=authority)
    for entry in register.entries:
        transition = entry.especial_transition
        if transition is None or transition.kind != revocation_kind:
            continue
        prior_entry = register.entry_for(entry.ejercicio - 1, sector_id=entry.sector_id)
        if prior_entry is None or prior_entry.regime != especial_regime:
            raise ProrrataRegisterValidationError(
                "prorrata especial revocation requires a prior-year especial register state for "
                f"sector {entry.sector_id!r}"
            )


def create_prorrata_especial_transition_evidence(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> ProrrataEspecialTransitionEvidence:
    """Construct :class:`ProrrataEspecialTransitionEvidence` and validate against ``authority``."""
    return load_governed_model(ProrrataEspecialTransitionEvidence, fields, authority=authority)


def load_prorrata_especial_transition_evidence(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> ProrrataEspecialTransitionEvidence:
    """Load :class:`ProrrataEspecialTransitionEvidence` and validate against ``authority``."""
    return load_governed_model(ProrrataEspecialTransitionEvidence, data, authority=authority, strict=strict)


def validate_prorrata_especial_transition_evidence(
    evidence: ProrrataEspecialTransitionEvidence,
    *,
    authority: GovernedFactSource,
) -> ProrrataEspecialTransitionEvidence:
    """Validate :class:`ProrrataEspecialTransitionEvidence` against ``authority``."""
    return validate_governed_model(evidence, authority=authority)


def create_sector_definition(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> SectorDefinition:
    """Construct a :class:`SectorDefinition` and validate against ``authority``."""
    return load_governed_model(SectorDefinition, fields, authority=authority)


def load_sector_definition(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> SectorDefinition:
    """Load a :class:`SectorDefinition` and validate against ``authority``."""
    return load_governed_model(SectorDefinition, data, authority=authority, strict=strict)


def validate_sector_definition(
    definition: SectorDefinition,
    *,
    authority: GovernedFactSource,
) -> SectorDefinition:
    """Validate a :class:`SectorDefinition` against ``authority``."""
    return validate_governed_model(definition, authority=authority)


def create_prorrata_activity_row(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> ProrrataActivityRow:
    """Construct a :class:`ProrrataActivityRow` and validate against ``authority``."""
    return load_governed_model(ProrrataActivityRow, fields, authority=authority)


def load_prorrata_activity_row(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> ProrrataActivityRow:
    """Load a :class:`ProrrataActivityRow` and validate against ``authority``."""
    return load_governed_model(ProrrataActivityRow, data, authority=authority, strict=strict)


def validate_prorrata_activity_row(
    row: ProrrataActivityRow,
    *,
    authority: GovernedFactSource,
) -> ProrrataActivityRow:
    """Validate a :class:`ProrrataActivityRow` against ``authority``."""
    return validate_governed_model(row, authority=authority)


def create_prorrata_register_entry(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> ProrrataRegisterEntry:
    """Construct a :class:`ProrrataRegisterEntry` and validate against ``authority``."""
    return load_governed_model(ProrrataRegisterEntry, fields, authority=authority)


def load_prorrata_register_entry(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> ProrrataRegisterEntry:
    """Load a :class:`ProrrataRegisterEntry` and validate against ``authority``."""
    return load_governed_model(ProrrataRegisterEntry, data, authority=authority, strict=strict)


def validate_prorrata_register_entry(
    entry: ProrrataRegisterEntry,
    *,
    authority: GovernedFactSource,
) -> ProrrataRegisterEntry:
    """Validate a :class:`ProrrataRegisterEntry` against ``authority``."""
    return validate_governed_model(entry, authority=authority)


def create_prorrata_register(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> ProrrataRegister:
    """Construct a :class:`ProrrataRegister` and validate against ``authority``."""
    return load_governed_model(ProrrataRegister, fields, authority=authority)


def load_prorrata_register(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> ProrrataRegister:
    """Load a :class:`ProrrataRegister` and validate against ``authority``."""
    return load_governed_model(ProrrataRegister, data, authority=authority, strict=strict)


def load_prorrata_register_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> ProrrataRegister:
    """Load a :class:`ProrrataRegister` from JSON and validate against ``authority``."""
    return load_governed_model_json(ProrrataRegister, payload, authority=authority, strict=strict)


def validate_prorrata_register(
    register: ProrrataRegister,
    *,
    authority: GovernedFactSource,
) -> ProrrataRegister:
    """Validate a :class:`ProrrataRegister` against ``authority``."""
    return validate_governed_model(register, authority=authority)
