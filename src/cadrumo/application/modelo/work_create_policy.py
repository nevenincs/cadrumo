"""Application policies for creating modelo work units.

The work-create command runs these guards before provisioning a work unit. They
cover three distinct policy surfaces: modelo codes that are still stub-only in
the local work-unit flow, modelos that do not apply to the active profile's
taxpayer model, and active profiles whose CCAA points at a foral tax regime.

Stub-only checks are locale-key lookups over :class:`Modelo` members and a few
registry-known numeric forms. Applicability checks derive a profile projection
from the active workflow state, then ask the registry-owned applicability rules
whether the requested modelo is excluded. The foral check delegates to the
canonical tax-region parser so the CLI renders the same refusal text as profile
setup. Once these CLI policy guards pass,
:func:`cadrumo.application.modelo.work_lifecycle.create_work_unit` performs the application
readiness and registry revision checks before inserting the
:class:`~WorkUnit`.

See Also:
    :mod:`cadrumo.entrypoints.cli.modelo_work_lifecycle_cli`:
        Calls these guards from ``app modelo work create``.
    :func:`cadrumo.domain.calculations.registry.applicability.derive_modelo_applicability`:
        Registry-owned modelo applicability classifier used by this guard.
    :func:`cadrumo.domain.contribuyente.tax_residence.parse_tax_region`:
        Canonical CCAA parser that raises foral-regime refusals.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from pydantic import ValidationError

from ...core.period import Period
from ...core.time.clock import today_madrid
from ...domain.calculations.registry.applicability import derive_modelo_applicability
from ...domain.calculations.registry.applicability_models import ApplicabilityVerdict, ModeloApplicability
from ...domain.calculations.registry.form_codes import resolve_form_codes
from ...domain.deadlines.errors import DeadlineValidationError
from ...domain.modelos.errors import ModeloError
from ...domain.user_profile.errors import ProfileFactUnreadableError
from ..user_profile.projections import projection_for_taxpayer

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
    from ...domain.deadlines.models import TaxpayerProfile
    from ...domain.user_profile.schema import ProfileSchemaDefinition
    from ...domain.user_profile.values import UserProfileRecord

#: Ceded autonomic-tax modelos that are administered by the Comunidades
#: Autónomas rather than the AEAT, and are therefore absent from the
#: calculation registry entirely: ITP-AJD (``600``, ``620``) and ISD (``650``,
#: ``660``) are tributos cedidos. A registry discovery lookup for one of these
#: codes must redirect the operator to the competent regional Hacienda / CCAA
#: instead of surfacing a generic not-present-in-registry error. The values
#: reuse the work-create refusal copy, which already names the ceded tax, its
#: enabling law, and the regional filing route in every locale.
_CEDED_AUTONOMIC_LOCALE_KEY = "cli.app.modelo.work.create_stub_modelo_{modelo}_refused"


def _ceded_autonomic_modelos(*, authority: GovernedFactSource) -> frozenset[str]:
    """Read the ceded-modelo list from the caller's governed-fact source."""
    return resolve_form_codes("form-row-codes", authority=authority).codes("ceded_autonomic.modelos")


def ceded_autonomic_modelo_locale_key(modelo: str, *, authority: GovernedFactSource) -> str | None:
    """Return the instructive autonomic-redirect locale key for a ceded modelo.

    ITP-AJD and ISD are ceded autonomic taxes administered by the Comunidades Autónomas, not AEAT modelos present in
    the calculation registry. Discovery surfaces (``describe`` / ``casillas`` /
    ``formulas``) must redirect an operator who references one of these codes to
    the competent regional Hacienda / CCAA rather than surface a generic
    not-present error. Whitespace is normalised; ``None`` is returned for any
    other modelo, including registry-backed and genuinely unknown codes.

    See Also:
        :func:`modelo_work_create_refusal_locale_key`:
            The sibling work-create refusal this discovery redirect mirrors.
    """
    code = modelo.strip()
    if code not in _ceded_autonomic_modelos(authority=authority):
        return None
    return _CEDED_AUTONOMIC_LOCALE_KEY.format(modelo=code)


@dataclass(frozen=True, slots=True)
class ModeloWorkCreateApplicabilityRefusal:
    """Application refusal for a modelo the active profile should not file.

    ``modelo`` is the stripped requested modelo code. ``reason`` is the
    registry-derived applicability reason surfaced by the CLI together with its
    ``--allow-not-applicable`` escape hatch.
    """

    modelo: str
    reason: str


class ModeloWorkCreateApplicabilityRefusedError(ModeloError):
    """Registered refusal identity for blocked work creation in profile custody."""


class ModeloWorkCreateCededRefusedError(ModeloError):
    """Registered refusal identity for work on a tax another administration manages."""


BLOCKING_APPLICABILITY_VERDICTS = frozenset(
    {ApplicabilityVerdict.NOT_APPLICABLE, ApplicabilityVerdict.ATTRIBUTION_PASS_THROUGH}
)


def work_profile_as_of(period: Period, *, today: date) -> date | None:
    """Date of the profile facts for work on a calendar period."""
    return min(period.end_date, today) if period.has_date_span() else None


def project_work_taxpayer(
    record: UserProfileRecord,
    *,
    schema: ProfileSchemaDefinition,
    period: Period,
    today: date,
    authority: GovernedFactSource,
) -> TaxpayerProfile:
    """Project the profile facts in force for a work target.

    ``record`` is the profile's :class:`UserProfileRecord`.
    """
    return projection_for_taxpayer(
        record, schema=schema, as_of=work_profile_as_of(period, today=today), authority=authority
    )


def derive_work_applicability(
    taxpayer: TaxpayerProfile,
    modelo: str,
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
    verdicts: MutableMapping[tuple[str, bool], ModeloApplicability] | None = None,
) -> ModeloApplicability:
    """Decide on the work period, preserving the exercise anchor for event periods.

    ``taxpayer`` is the projected :class:`TaxpayerProfile`; ``verdicts`` keeps
    its verdicts for its other periods, as :func:`derive_modelo_applicability` describes.
    """
    reference_date = period.end_date if period.has_date_span() else date(period.filing_year, 12, 31)
    return derive_modelo_applicability(
        taxpayer, modelo.strip(), reference_date=reference_date, operation=operation, verdicts=verdicts
    )


def modelo_work_create_refusal_locale_key(modelo: str, *, authority: GovernedFactSource) -> str | None:
    """Return the jurisdiction redirect for a ceded autonomic tax, if any.

    AEAT modelo capability is deliberately absent from this policy. Registry
    snapshot, readiness, calculation, and filing boundaries each validate the
    capability they actually require; a hand-maintained "stub" classification
    cannot represent those distinct surfaces and inevitably lags them.

    See Also:
        :func:`ceded_autonomic_modelo_locale_key`:
            The domain-owned jurisdiction classifier delegated to here.
        :mod:`cadrumo.application.modelo.work_create_operation`:
            Refuses work creation with this key as its ceded refusal detail.
    """
    return ceded_autonomic_modelo_locale_key(modelo, authority=authority)


def modelo_work_create_applicability_refusal(
    modelo: str,
    *,
    period: Period,
    allow_not_applicable: bool,
    record: UserProfileRecord | None,
    operation: PinnedAuthorityOperation,
) -> ModeloWorkCreateApplicabilityRefusal | None:
    """Return an applicability refusal for the active profile, if one applies.

    When ``allow_not_applicable`` is true, the guard deliberately returns
    ``None`` so the CLI can provision the work unit and record that the operator
    bypassed the applicability guard. Otherwise the caller's loaded profile record is
    projected into :class:`cadrumo.domain.deadlines.models.TaxpayerProfile` facts and
    checked against the registry-owned applicability rules. Only
    ``NOT_APPLICABLE`` and ``ATTRIBUTION_PASS_THROUGH`` verdicts block creation.

    Args:
        modelo: Modelo code of the work being created.
        period: Exact filing period of the work being created.
        allow_not_applicable: Whether the operator bypassed the guard.
        record: The active profile record, or ``None`` when none is loaded.
        operation: Caller-held pinned operation for applicability facts.

    Returns:
        A :class:`ModeloWorkCreateApplicabilityRefusal` for a blocking verdict,
        or ``None`` when the modelo is applicable, unsupported by an explicit
        rule, or deliberately bypassed.

    See Also:
        :func:`cadrumo.domain.calculations.registry.applicability.derive_modelo_applicability`:
            Registry-owned applicability classifier used by this guard.
        :func:`cadrumo.application.user_profile.projections.projection_for_taxpayer`:
            Builds the taxpayer profile consumed by the classifier.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    if allow_not_applicable:
        return None

    try:
        profile = (
            projection_for_taxpayer({}, schema=operation.profile_schema(), authority=operation)
            if record is None
            else project_work_taxpayer(
                record, schema=operation.profile_schema(), period=period, today=today_madrid(), authority=operation
            )
        )
    except (ProfileFactUnreadableError, ValidationError, DeadlineValidationError):
        # Facts that do not project leave applicability unknown; the readiness gate names the missing ones.
        return None
    return taxpayer_work_create_applicability_refusal(modelo, period=period, taxpayer=profile, operation=operation)


def taxpayer_work_create_applicability_refusal(
    modelo: str,
    *,
    period: Period,
    taxpayer: TaxpayerProfile,
    operation: PinnedAuthorityOperation,
) -> ModeloWorkCreateApplicabilityRefusal | None:
    """The creation refusal for ``modelo`` under an already projected taxpayer, or ``None`` when it may be created.

    Only a verdict that positively rules the modelo out refuses; an undecided one
    leaves creation open. The new-declaration list reads the same refusal, so it
    marks exactly the addresses this gate would refuse.

    Core types:
    :class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`.
    """
    applicability = derive_work_applicability(taxpayer, modelo, period=period, operation=operation)
    if applicability.verdict not in BLOCKING_APPLICABILITY_VERDICTS:
        return None
    return ModeloWorkCreateApplicabilityRefusal(modelo=modelo.strip(), reason=applicability.reason)


def guard_active_profile_foral_ccaa(record: UserProfileRecord | None, *, authority: GovernedFactSource) -> None:
    """Raise the canonical foral-regime refusal for the active profile, if present.

    The guard reads ``tax_residence.ccaa`` from the active profile record the
    caller already loaded and delegates
    to :func:`cadrumo.domain.contribuyente.tax_residence.parse_tax_region`. Common-regime CCAA
    values pass through; foral values raise the domain refusal before work-unit
    creation reaches the generic unsupported-modelo checks.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    from ...domain.contribuyente.tax_residence import parse_tax_region
    from ..user_profile.projections import fact_value

    raw_ccaa = fact_value(record, "tax_residence.ccaa")
    if raw_ccaa is not None and raw_ccaa:
        parse_tax_region(raw_ccaa, authority=authority)


__all__ = [
    "BLOCKING_APPLICABILITY_VERDICTS",
    "ModeloWorkCreateApplicabilityRefusal",
    "ModeloWorkCreateApplicabilityRefusedError",
    "ModeloWorkCreateCededRefusedError",
    "ceded_autonomic_modelo_locale_key",
    "derive_work_applicability",
    "guard_active_profile_foral_ccaa",
    "modelo_work_create_applicability_refusal",
    "modelo_work_create_refusal_locale_key",
    "project_work_taxpayer",
    "taxpayer_work_create_applicability_refusal",
    "work_profile_as_of",
]
