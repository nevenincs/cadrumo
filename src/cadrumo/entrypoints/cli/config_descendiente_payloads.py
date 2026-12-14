"""Typed ``--json`` payload schemas for the ``config profile descendiente`` family.

Bucket-history schemas live in
:mod:`cadrumo.entrypoints.cli.profile_history_results`. This module owns
declared-descendant transport and its full canonical contract.

:class:`ProfileDescendientePayload` is a lossless projection of
:class:`~cadrumo.domain.contribuyente.descendant.DescendantInfo`: every field the canonical
record validates is re-declared here with the same shape, including the two
tax-driving inputs (``meses_madre_trabajo``, ``gastos_guarderia_euros``) that
feed the Art. 81 LIRPF deducción maternidad (81.1) and guardería increment (81.2).
Dropping either at the transport boundary would silently remove a taxpayer's
deduction from every machine-readable surface, so they are carried, not summarised.

``birth_date`` and the two entry-event dates are declared as real
:class:`datetime.date` values rather than free strings. The strict
:class:`OutputSchema` base refuses an ISO string for a date field, so emit sites
pass the typed value they already hold; ``model_dump(mode="json")`` renders the
same ISO-8601 wire form as before.

``relacion`` rides as a registry-projected :class:`~cadrumo.core.descendant_relacion.DescendantRelacion`
token rather than a bare string, so a consumer reading this transport gets the
same authority-owned relationship catalogue the engine branches on. It is what
decides whether the Art. 58.2 increase applies at all — a temporal acogimiento
takes the tranches and not the increase — so flattening it here would put the one
distinction the axis exists to draw outside the machine-readable contract.

``gastos_guarderia_mensuales`` rides as typed month rows rather than the canonical
``MM:AMOUNT`` string the ``--descendiente`` flag and the fact index carry. That
string is an INPUT grammar, chosen so a month map fits a flag value that already
splits on commas; a machine-readable transport has structure available and should
not make its consumer re-implement a parser to read a month.
"""

from __future__ import annotations

from typing import Annotated, Self, override

from pydantic import AfterValidator, NonNegativeInt, StringConstraints, field_validator, model_validator

from ...application.user_profile.family_rows import ProfileFamilyGroupState
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.json_contract import OutputSchema
from ...core.text_bounds import is_canonical_month_set
from ...core.time.clock import today_madrid
from ...domain.calculations.registry.descendant_relacion_catalogue import (
    descendant_relacion_adoption_token,
    descendant_relacion_entitling_tokens,
)
from ...domain.calculations.registry.governed_fact_boundary import require_explicit_authority
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.tax_id_format import require_spanish_tax_id_width
from ...domain.contribuyente.descendant_record import DescendantRecordFields

DescendantNif = Annotated[
    str,
    StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=64),
    AfterValidator(pydantic_validation_boundary(require_spanish_tax_id_width)),
]
"""Optional descendant NIF/NIE, shaped exactly as :class:`DescendantInfo` validates it."""


class ProfileDescendientePayload(DescendantRecordFields, OutputSchema):
    """One declared descendant row in the ``config profile descendiente`` surface.

    Lossless projection of :class:`~cadrumo.domain.contribuyente.descendant.DescendantInfo`;
    ``index`` is the 0-based position :func:`~cadrumo.domain.contribuyente.descendant_facts.descendant_list_from_facts`
    assigns, the same index ``descendiente remove`` addresses.
    """

    index: NonNegativeInt
    # ``convive_con_contribuyente``, ``custodia_compartida`` and
    # ``gastos_guarderia_mensuales`` come from the shared field vocabulary with
    # their canonical types; the projection always states them explicitly.
    nif: DescendantNif | None = None

    @field_validator("meses_madre_trabajo")
    @classmethod
    @pydantic_validation_boundary
    def _validate_meses_madre_trabajo(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        """Mirror the canonical month-set rules on the wire.

        Mirrored for the same reason the coherence rules below are: this
        transport is a lossless projection, so a payload a consumer could
        construct but the canonical record would refuse is a shape that exists
        only on the wire.
        """
        if not is_canonical_month_set(value):
            raise ValueError(
                "meses_madre_trabajo must name real months, once each, in ascending order",
            )
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_guarderia_spend(self) -> ProfileDescendientePayload:
        """Mirror the canonical one-spend-authority-per-child rule on the wire.

        Mirrored rather than left to the record for the same reason the entry-date
        coherence rules are: this transport is a lossless projection, so a payload
        a consumer could construct but the canonical record would refuse is a
        shape that exists only on the wire. Here that shape is a child carrying
        both an annual total and a monthly breakdown — two spend figures with no
        rule saying which reached the filing, which is exactly the ambiguity the
        canonical refusal exists to remove.

        The repeated-month half is mirrored too. A sparse map's only way to
        contradict itself is two rows for one month, and summing them would
        invent a figure nobody stated.
        """
        months = [row.month for row in self.gastos_guarderia_mensuales]
        duplicates = sorted({month for month in months if months.count(month) > 1})
        if duplicates:
            raise ValueError(f"gastos_guarderia_mensuales declares month(s) {duplicates} more than once")
        if self.gastos_guarderia_mensuales and self.gastos_guarderia_euros > 0:
            raise ValueError(
                "gastos_guarderia_euros and gastos_guarderia_mensuales cannot both be declared for one descendant",
            )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_entry_event_dates(self) -> ProfileDescendientePayload:
        """Mirror the canonical entry-date ordering structurally."""
        for field_name, value in (
            ("inscripcion_registro_civil_date", self.inscripcion_registro_civil_date),
            ("acogimiento_resolucion_date", self.acogimiento_resolucion_date),
        ):
            if value is None:
                continue
            if value < self.birth_date:
                raise ValueError(f"{field_name} {value} must be >= birth_date {self.birth_date}")
            today = today_madrid()
            if value > today:
                raise ValueError(f"{field_name} {value} must not be in the future (today={today})")
        return self

    @override
    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate relación coherence rules against ``authority``."""
        selected = require_explicit_authority(authority, subject="ProfileDescendientePayload")
        validated = super().validate_governed_facts(selected)
        relacion_value = validated.relacion.value if validated.relacion is not None else None
        if (
            validated.inscripcion_registro_civil_date is not None
            and validated.relacion != descendant_relacion_adoption_token(authority=selected)
        ):
            raise ValueError(
                f"inscripcion_registro_civil_date cannot be carried by relacion={relacion_value!r}",
            )
        if (
            validated.acogimiento_resolucion_date is not None
            and validated.relacion not in descendant_relacion_entitling_tokens(authority=selected)
        ):
            raise ValueError(
                f"acogimiento_resolucion_date cannot be carried by relacion={relacion_value!r}",
            )
        return validated

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_alta_posterior_coherence(self) -> ProfileDescendientePayload:
        """Mirror the canonical alta-posterior/worked-months coherence rule on the wire.

        Mirrored for the same reason the entry-date rules above are: a payload a
        consumer could construct but the canonical record would refuse is a
        shape that exists only on the wire.
        """
        if self.alta_posterior_nacimiento_mes is None:
            return self
        if not self.meses_madre_trabajo:
            raise ValueError(
                "alta_posterior_nacimiento_mes is declared but meses_madre_trabajo is empty",
            )
        if self.alta_posterior_nacimiento_mes != self.meses_madre_trabajo[0]:
            raise ValueError(
                "alta_posterior_nacimiento_mes must equal the first declared working month",
            )
        return self


class ConfigProfileDescendienteAddResult(OutputSchema):
    """JSON envelope for ``aeat config profile descendiente add``."""

    profile: str
    added: NonNegativeInt
    total: NonNegativeInt
    none_declared: bool = False


class ConfigProfileDescendienteListResult(OutputSchema):
    """JSON envelope for ``aeat config profile descendiente list``.

    ``state`` is the backend's reading of the group: ``rows``, ``incomplete``,
    ``none_declared`` (the profile states there are none) or ``unknown`` (nothing was
    stated). An empty ``descendientes`` list says only that no row is stored. The paged
    door, which reads no group, leaves ``state`` and ``stated_count`` unset.
    """

    profile: str
    total: NonNegativeInt
    state: ProfileFamilyGroupState | None = None
    stated_count: str | None = None
    descendientes: list[ProfileDescendientePayload] = []


class ConfigProfileDescendienteRemoveResult(OutputSchema):
    """JSON envelope for ``aeat config profile descendiente remove``."""

    profile: str
    removed_index: NonNegativeInt
    total: NonNegativeInt
