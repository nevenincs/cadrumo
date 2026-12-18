"""Modelo work-unit value records.

:class:`WorkUnit` and :class:`WorkUnitCatalogue` bind a :class:`ModeloCode`,
:class:`Period`, :class:`BucketId`, and :data:`WorkUnitId` into the
operator-facing handle addressed by :func:`derive_work_unit_id`.

A modelo work unit is a stable, bucket-scoped handle over one
calculation revision of a specific (modelo, year, period). It is
the operator-facing object the modelo workflow verbs
(``calculate``, ``verify``, ``file``, ``filing-record``, etc.)
attach state to. The work unit itself carries metadata only —
its calculation results, verification reports, and filing records
live in separate stores keyed by ``work_unit_id``.

The work-unit identifier is a SHA-256 hex digest derived
deterministically from ``(bucket_id, modelo, filing_year, period,
revision_id)`` and, for a unit opened after a discard, the
identifier of the discarded unit it replaces. The coordinates alone
therefore name only the first unit of a filing target: a reader that
wants the unit a target has now asks the catalogue
(:meth:`WorkUnitCatalogue.live_unit`) instead of deriving the id.
Renaming a work unit does not change the identifier; ``name`` is a
display-only attribute.
"""

from __future__ import annotations

from collections.abc import Mapping, ValuesView
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.filing_year import FilingYear
from ...core.hashing import content_hash_hex
from ...core.hex import Hex64Str
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import WorkUnitId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operator_action_enums import NoRecoveryOutcome
from ...core.period import Period
from ...core.time.utc import UtcInstant
from ..calculations.registry.ids import RevisionId
from ..contribuyente.ccaa import CCAA
from .codes import ModeloCode, coerce_modelo_code
from .errors import ModeloValidatedRecord, ModeloValidationError
from .filing_text import ModeloActorLabel, OperatorReason


class WorkUnitState(StrEnum):
    """Closed enumeration of work-unit lifecycle states.

    * ``BORRADOR`` — default state at creation. The work unit
      participates in default listings and accepts mutation
      (rename, future calculation revisions).
    * ``DESCARTADO`` — operator marked the work unit abandoned.
      Excluded from default listings; mutations are rejected.
      Revision payloads remain in storage for audit; the work
      unit cannot be re-activated. A new unit for the same filing
      target replaces it and names it.
    """

    BORRADOR = "borrador"
    DESCARTADO = "descartado"


_RevisionId = RevisionId
"""The canonical registry revision-id type, not a second local constraint.

``revision_id`` names a registry revision, so the value type that decides which
spellings exist belongs to the registry. The local alias this replaced only
stripped whitespace and bounded length, which accepted values the registry
grammar refuses -- ``"BAD revision/with spaces"`` among them. Because membership
and law-resolution checks run later in the application layer, such a revision was
accepted, content-addressed into the work-unit identity, and persisted before any
resolver could object, leaving a durable record whose identity was derived from a
value no registry revision could ever match.
"""
_DisplayName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=256),
]


def derive_work_unit_id(
    *,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: Period,
    revision_id: RevisionId,
    replaces_work_unit_id: str | None = None,
) -> str:
    """Return the deterministic ``work_unit_id`` for a filing target and the unit it replaces.

    ``replaces_work_unit_id`` enters the hash only when it is stated, so the
    first unit of a target keeps the identity its coordinates give it and each
    replacement after a discard has one of its own.

    The inputs are normalised (stripped, upper-cased where case is
    insignificant) into a keyed payload and hashed through
    :func:`~cadrumo.core.hashing.content_hash_hex`, the project's one
    content-addressing primitive, yielding 64-character lowercase hex.

    This derivation previously joined the components with a separator
    byte and called :func:`~cadrumo.core.hashing.sha256_hex` directly,
    while this docstring claimed it was "identical to the catalogue-key
    shape the project uses elsewhere". It was not: every other derived
    id in the tree hashes canonical JSON through ``content_hash_hex``.
    Routing this one onto that primitive makes the claim true and leaves
    one content-addressing mechanism rather than two.

    Determinism is the operative contract: callers that state the
    same inputs see the same identifier.
    """
    if period.filing_year != int(filing_year):
        raise ModeloValidationError(
            f"filing_year {filing_year!r} does not match period year {period.filing_year!r}",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.WORK_UNIT,
        )
    payload = {
        "bucket_id": bucket_id.strip(),
        "modelo": modelo.strip().upper(),
        "filing_year": int(filing_year),
        "period": period.registry_token,
        "revision_id": revision_id.strip(),
    }
    if replaces_work_unit_id is not None:
        payload["replaces_work_unit_id"] = replaces_work_unit_id
    return content_hash_hex(payload)


def _validate_work_unit_identity(unit: WorkUnit) -> None:
    """Validate the filing-year binding and content-addressed work-unit id."""
    if unit.period.filing_year != unit.filing_year:
        raise ModeloValidationError(
            f"filing_year {unit.filing_year!r} does not match period year {unit.period.filing_year!r}",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.WORK_UNIT,
        )
    derived = derive_work_unit_id(
        bucket_id=unit.bucket_id,
        modelo=unit.modelo,
        filing_year=unit.filing_year,
        period=unit.period,
        revision_id=unit.revision_id,
        replaces_work_unit_id=unit.replaces_work_unit_id,
    )
    if derived != unit.work_unit_id:
        raise ModeloValidationError(
            f"work_unit_id {unit.work_unit_id!r} does not match the derived id "
            f"{derived!r} for (bucket={unit.bucket_id!r}, modelo={unit.modelo!r}, "
            f"year={unit.filing_year}, period={unit.period!r}, revision={unit.revision_id!r}, "
            f"replaces={unit.replaces_work_unit_id!r})",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.WORK_UNIT,
        )


def _validate_work_unit_timestamps(unit: WorkUnit) -> None:
    """Validate that the latest update is not before creation."""
    if unit.updated_at < unit.created_at:
        raise ModeloValidationError(
            f"updated_at {unit.updated_at.isoformat()} precedes created_at {unit.created_at.isoformat()}",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.WORK_UNIT,
        )


def _validate_work_unit_state(unit: WorkUnit) -> None:
    """Validate discard metadata against the work-unit lifecycle state."""
    if unit.state is WorkUnitState.BORRADOR:
        if unit.discarded_at is not None or unit.discarded_by is not None or unit.discard_reason is not None:
            raise ModeloValidationError(
                "draft work unit must not carry discard metadata (discarded_at / discarded_by / discard_reason)",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.WORK_UNIT,
            )
    else:
        if unit.discarded_at is None or unit.discarded_by is None:
            raise ModeloValidationError(
                "discarded work unit must carry discarded_at and discarded_by",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.WORK_UNIT,
            )
        if unit.discarded_at < unit.created_at:
            raise ModeloValidationError(
                f"discarded_at {unit.discarded_at.isoformat()} precedes created_at {unit.created_at.isoformat()}",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.WORK_UNIT,
            )


class WorkUnit(BaseModel):
    """One operator-facing modelo calculation work unit.

    Attributes:
        work_unit_id: Lowercase 64-char SHA-256 derived from
            ``(bucket_id, modelo, filing_year, period, revision_id)``
            and ``replaces_work_unit_id`` by :func:`derive_work_unit_id`. The identifier is
            stable across renames.
        bucket_id: Stable bucket identity the work unit lives
            inside. Two work units with the same modelo / year /
            period / revision in different buckets have different
            ``work_unit_id`` values.
        replaces_work_unit_id: The discarded unit of the same bucket,
            modelo and period this unit was opened to replace.
            ``None`` for the first unit of a filing target.
        modelo: AEAT modelo code (e.g. ``"303"``, ``"130"``).
        filing_year: Tax year for which the modelo is being filed.
        period: Typed filing period value carrying the filing year and
            bare registry token (e.g. ``"4T"``, ``"0A"``, ``"01"``).
        revision_id: Stable id of the registry-known modelo
            revision the work unit targets.
        name: Display name. Defaults to ``"<modelo>-<year>-<period>"``
            when the operator does not supply one explicitly.
        created_at: Timezone-aware UTC timestamp at first creation.
        updated_at: Timezone-aware UTC timestamp at the most recent
            mutation. Equals ``created_at`` on a fresh work unit.
        state: Lifecycle state — ``BORRADOR`` by default, ``DESCARTADO``
            once the operator marks the unit abandoned via the
            discard verb.
        discarded_at: Timezone-aware UTC timestamp set at discard
            time. ``None`` for non-discarded units.
        discarded_by: Actor label captured at discard time.
            ``None`` for non-discarded units.
        discard_reason: Operator-supplied free-text reason for
            the discard. ``None`` when no reason was given (or
            when the unit is not discarded).
    """

    model_config = STRICT_FROZEN_CONFIG

    work_unit_id: WorkUnitId
    bucket_id: BucketId
    modelo: ModeloCode
    filing_year: FilingYear
    period: Period
    revision_id: _RevisionId
    name: _DisplayName
    created_at: UtcInstant
    updated_at: UtcInstant
    state: WorkUnitState = WorkUnitState.BORRADOR
    discarded_at: UtcInstant | None = None
    discarded_by: ModeloActorLabel | None = None
    discard_reason: OperatorReason | None = None
    current_calculation_revision_id: Hex64Str | None = None
    filed_calculation_revision_id: Hex64Str | None = None
    current_filing_record_id: Hex64Str | None = None
    # ISD (Modelo 650/660) and ITPyAJD (Modelo 600/620) context axis:
    # CCAA of the causante (Ley 22/2009 Art. 32) or the bien-location CCAA.
    # None for modelos where jurisdiction follows the declarant's profile CCAA.
    causante_ccaa: CCAA | None = None
    replaces_work_unit_id: WorkUnitId | None = None

    @field_validator("modelo", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_modelo(cls, value: object) -> ModeloCode:
        """Accept a raw modelo string and coerce it into ``ModeloCode``.

        Pydantic's strict mode rejects implicit ``str`` → ``ModeloCode``
        coercion; this validator runs before strict mode so callers
        can pass a plain ``str`` from CLI input without losing the
        typed-key invariant downstream.
        """
        return coerce_modelo_code(value)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _enforce_derived_id(self) -> WorkUnit:
        """Confirm ``work_unit_id`` matches the deterministic derivation.

        The identifier is content-addressed; if a caller persists a
        work unit with a mismatched id (e.g. through manual
        editing), reads will refuse the record. This keeps the
        catalogue's content-addressing invariant intact.
        """
        _validate_work_unit_identity(self)
        _validate_work_unit_timestamps(self)
        _validate_work_unit_state(self)
        return self


def _addresses(unit: WorkUnit, *, bucket_id: str, modelo: str, period: Period) -> bool:
    return unit.bucket_id == bucket_id.strip() and unit.modelo == coerce_modelo_code(modelo) and unit.period == period


def _validate_replacements(work_units: Mapping[str, WorkUnit]) -> None:
    """Validate that each replaced unit held here is discarded, shares the address and is replaced once."""
    replaced_ids: set[str] = set()
    for unit in work_units.values():
        replaced_id = unit.replaces_work_unit_id
        if replaced_id is None:
            continue
        replaced = work_units.get(replaced_id)
        if replaced_id in replaced_ids or (
            replaced is not None
            and (
                replaced.state is not WorkUnitState.DESCARTADO
                or (replaced.bucket_id, replaced.modelo, replaced.period) != (unit.bucket_id, unit.modelo, unit.period)
            )
        ):
            raise ModeloValidationError(
                f"work unit {unit.work_unit_id!r} cannot replace {replaced_id!r}: a replaced unit is a discarded "
                "unit of the same bucket, modelo and period, replaced by one unit only",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.WORK_UNIT,
            )
        replaced_ids.add(replaced_id)


class WorkUnitCatalogue(BaseModel):
    """Immutable catalogue of every work unit known in storage.

    The catalogue is a frozen mapping keyed by ``work_unit_id``.
    Lookups by other shapes (bucket, modelo, year, period) are
    iterated at the catalogue boundary; the catalogue itself does
    not index secondary keys.
    """

    model_config = STRICT_FROZEN_CONFIG

    work_units: Mapping[str, WorkUnit] = Field(default_factory=dict)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _enforce_keys_match(self) -> WorkUnitCatalogue:
        """Pin that every mapping key equals its record's ``work_unit_id``."""
        for key, unit in self.work_units.items():
            if key != unit.work_unit_id:
                raise ModeloValidationError(
                    f"catalogue key {key!r} does not match work_unit_id {unit.work_unit_id!r}",
                    no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                    record=ModeloValidatedRecord.WORK_UNIT,
                )
        _validate_replacements(self.work_units)
        return self

    def __len__(self) -> int:
        """How many work units the catalogue holds."""
        return len(self.work_units)

    def __contains__(self, key: object) -> bool:
        """Whether the catalogue holds this work unit, by record or by id."""
        if isinstance(key, WorkUnit):
            return key.work_unit_id in self.work_units
        if isinstance(key, str):
            return key in self.work_units
        return False

    def get(self, work_unit_id: str) -> WorkUnit | None:
        """Return the work unit for ``work_unit_id`` or ``None`` if absent.

        Returns:
            The :class:`WorkUnit` for the given id, or ``None`` when not found.
        """
        return self.work_units.get(work_unit_id)

    def live_unit(self, *, bucket_id: str, modelo: str, period: Period, revision_id: str) -> WorkUnit | None:
        """Return the unit in use for a filing target at one registry revision, or ``None``.

        A discarded :class:`WorkUnit` is never returned: it is kept for audit
        while the target waits for, or already has, the unit that replaces it.
        """
        return next(
            (
                unit
                for unit in self.work_units.values()
                if unit.state is WorkUnitState.BORRADOR
                and unit.revision_id == revision_id
                and _addresses(unit, bucket_id=bucket_id, modelo=modelo, period=period)
            ),
            None,
        )

    def discarded_unit_to_replace(self, *, bucket_id: str, modelo: str, period: Period) -> WorkUnit | None:
        """Return the last discarded unit of a filing target that no unit replaces yet, or ``None``.

        The registry revision is not part of the question: a target whose law
        selects another revision by now is still the target whose
        :class:`WorkUnit` was discarded.
        """
        replaced_ids = {unit.replaces_work_unit_id for unit in self.work_units.values()}
        return max(
            (
                unit
                for unit in self.work_units.values()
                if unit.state is WorkUnitState.DESCARTADO
                and unit.work_unit_id not in replaced_ids
                and _addresses(unit, bucket_id=bucket_id, modelo=modelo, period=period)
            ),
            key=lambda unit: (unit.updated_at, unit.work_unit_id),
            default=None,
        )

    def values(self) -> ValuesView[WorkUnit]:
        """Return a view of every :class:`WorkUnit` in the catalogue."""
        return self.work_units.values()


__all__ = [
    "WorkUnit",
    "WorkUnitCatalogue",
    "WorkUnitState",
    "derive_work_unit_id",
]
