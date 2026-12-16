"""The overview status report and the advisories it carries.

These four builders were defined directly in the package namespace, which is
why that namespace could not be made inert by deleting an export map: there
was production code in it. They live in a module of their own now, and the
package root re-exports nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from ...core.decimal.coercion import coerce_decimal_strict
from ...core.logging import get_logger
from ...core.modelo import Modelo
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.renta_codes_catalogue import fiscal_residency_requires_country
from ...domain.deadlines.fact_context import DeadlineFactResolutionContext
from ...domain.deadlines.models import evaluate_multiple_pagadores_obligation
from .calendar_models import (
    OverviewStatusReport,
)

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..auth.certificate_secret_backend import CertificateSecretBackendFactory
    from ..auth.operator_probe_ports import OperatorProbePorts
    from ..auth.operator_scope_ports import OperatorScopePorts
    from ..state_projection_models import OperatorStateProjection
    from ..state_projection_ports import StateProjectionReadPorts
    from ..workflow.state_models import WorkflowState

_log = get_logger(__name__)
_MULTIPLE_PAGADORES_OBLIGATION_LOCALE_KEY = "cli.overview.status.filing_obligation_multiple_pagadores"


def build_filing_obligation_advisories(
    raw_values: Mapping[str, object] | None,
    *,
    filing_year: int | None = None,
    operation: PinnedAuthorityOperation,
) -> tuple[str, ...]:
    """Derive overview-status advisory locale keys from raw profile values.

    The helper feeds :class:`OverviewStatusReport` and stays on the local
    read-model path. It implements the Art. 96.2.a)/96.3 LIRPF
    multiple-pagadores rule through
    :func:`domain.deadlines.models.evaluate_multiple_pagadores_obligation`:
    when the operator has declared ``irpf.pagadores_count >= 2`` and
    ``irpf.pagadores_secondary_income > 1500``, the work-income exemption
    limit drops from the general €22,000 to the per-year reduced limit, and
    Modelo 100 filing is mandatory when ``irpf.pagadores_total_work_income``
    exceeds that reduced limit. When the total work income is undeclared, the
    advisory surfaces conservatively rather than granting a false clear.

    Args:
        raw_values: Profile raw values mapping, or ``None``.
        filing_year: The income year selecting the dated reduced limit.  A
            yearless surface cannot make this dated legal assertion and emits
            no advisory.
        operation: The caller's retained authority pin for dated thresholds.

    Returns a tuple of ``tr()``-resolvable locale keys, empty when no
    evidence of a mandatory obligation is present. Malformed raw values are
    logged only by profile-field name and exception type.
    """
    if raw_values is None:
        return ()

    def _to_int(field_name: str, v: object) -> int | None:
        if v is None or str(v).strip() == "":
            return None
        try:
            return int(str(v).strip())
        except ValueError as exc:
            _log.debug(
                "overview filing obligation advisory ignored invalid integer profile value",
                extra={"profile_field": field_name, "error_type": type(exc).__name__},
            )
            return None

    def _to_decimal(field_name: str, v: object) -> Decimal | None:
        if v is None or str(v).strip() == "":
            return None
        try:
            return coerce_decimal_strict(v)
        except (InvalidOperation, ValueError) as exc:
            _log.debug(
                "overview filing obligation advisory ignored invalid decimal profile value",
                extra={"profile_field": field_name, "error_type": type(exc).__name__},
            )
            return None

    pagadores_count = _to_int("irpf.pagadores_count", raw_values.get("irpf.pagadores_count"))
    secondary_income = _to_decimal("irpf.pagadores_secondary_income", raw_values.get("irpf.pagadores_secondary_income"))
    total_work_income = _to_decimal(
        "irpf.pagadores_total_work_income",
        raw_values.get("irpf.pagadores_total_work_income"),
    )
    if filing_year is None:
        # Parsing still runs so malformed profile fields are diagnosable, but a
        # yearless surface cannot select a dated legal mapping.
        return ()

    # Authority composition is application work.  The domain evaluator only
    # accepts this explicit context and never reads bundled facts itself.
    coordinate = date(filing_year, 12, 31)
    facts = DeadlineFactResolutionContext(
        authority=operation,
        filing_period=coordinate,
        submission_date=coordinate,
    )
    if evaluate_multiple_pagadores_obligation(
        pagadores_count,
        secondary_income,
        total_work_income,
        filing_year=filing_year,
        facts=facts,
    ):
        return (_MULTIPLE_PAGADORES_OBLIGATION_LOCALE_KEY,)
    return ()


def sede_only_irnr_modelo(
    raw_values: Mapping[str, object] | None,
    *,
    authority: PinnedAuthorityOperation,
) -> str | None:
    """Return the IRNR income modelo when the profile is non-resident, else ``None``.

    A non-resident profile files its IRNR income return through the Sede only:
    the local work-create path does not exist for it. The modelo is the one the
    caller's pinned registry routes the ``irnr.income`` role to.
    """
    if raw_values is None:
        return None
    fiscal_residency = (
        str(
            raw_values.get("taxpayer.fiscal_residency") or raw_values.get("taxpayer_type.fiscal_residency") or "",
        )
        .strip()
        .lower()
    )
    if fiscal_residency_requires_country(fiscal_residency, authority=authority):
        return Modelo(form_for_role("irnr.income", authority=authority)).value
    return None


def build_unsupported_work_create_modelos(
    raw_values: Mapping[str, object] | None,
    *,
    authority: PinnedAuthorityOperation,
) -> tuple[str, ...]:
    """Return modelos whose local work-create path is unsupported.

    The result feeds :class:`OverviewStatusReport` and uses canonical
    :class:`core.modelo.Modelo` identifiers resolved from ``authority``.
    """
    modelo = sede_only_irnr_modelo(raw_values, authority=authority)
    return () if modelo is None else (modelo,)


def overview_status_report_from_projection(
    projection: OperatorStateProjection,
    *,
    operation: PinnedAuthorityOperation,
    raw_values: Mapping[str, object] | None = None,
) -> OverviewStatusReport:
    """Project the canonical state projection into the ``overview status`` emit shape.

    The :class:`OverviewStatusReport` is a CLI emit shape derived from
    the one :class:`application.state_projection_models.OperatorStateProjection`;
    it is not a second state-assembly path. Both the declaration-draft
    :class:`domain.filing.schema.ModeloDraft` count and the
    :class:`~WorkUnitCatalogue` count are carried
    distinctly.

    Args:
        projection: The canonical state projection to project.
        raw_values: Optional profile raw values mapping. When supplied,
            used to evaluate filing-obligation advisories (e.g., the
            Art. 96.3 LIRPF multiple-pagadores rule).
        operation: The caller's retained authority pin; it names the
            modelos the profile cannot create local work for.

    Returns:
        An :class:`OverviewStatusReport` derived from the projection.
    """
    return OverviewStatusReport(
        active_profile_name=projection.active_profile.label,
        transactions=projection.workspace.transactions,
        invoices=projection.workspace.invoices,
        drafts=projection.workspace.drafts,
        work_units=projection.workspace.work_units,
        discarded_work_units=projection.workspace.discarded_work_units,
        calculation_revisions=projection.workspace.calculation_revisions,
        unreadable_rows=projection.workspace.unreadable_rows,
        filing_obligation_advisories=(),
        unsupported_work_create_modelos=build_unsupported_work_create_modelos(raw_values, authority=operation),
        sede_only_irnr_modelo=sede_only_irnr_modelo(raw_values, authority=operation),
    )


def build_overview_status_report(
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    operator_probe_ports: OperatorProbePorts,
    operator_scope_ports: OperatorScopePorts,
    read_ports: StateProjectionReadPorts,
    operation: PinnedAuthorityOperation,
    state: WorkflowState | None = None,
    raw_values: Mapping[str, object] | None = None,
) -> OverviewStatusReport:
    """Build and return the :class:`OverviewStatusReport` used by root and overview status.

    Consumes the canonical
    :func:`application.state_projection.build_operator_state_projection`
    and projects it through :func:`overview_status_report_from_projection`;
    the bespoke per-surface store assembly this function once carried is
    deleted. ``overview status`` therefore reports the same counters as
    every other operator surface — including the ``modelo work`` work units the
    old assembly never read.
    """
    from ..state_projection import build_operator_state_projection

    projection = build_operator_state_projection(
        certificate_secret_backend_factory=certificate_secret_backend_factory,
        operator_probe_ports=operator_probe_ports,
        operator_scope_ports=operator_scope_ports,
        state=state,
        read_ports=read_ports,
        operation=operation,
        # Status consumes the workspace counters and profile label. Its filing
        # coverage comes from the calendar's own evidence-backed schedule.
        include_pending_obligations=False,
    )
    return overview_status_report_from_projection(projection, operation=operation, raw_values=raw_values)
