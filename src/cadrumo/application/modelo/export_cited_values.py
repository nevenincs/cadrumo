"""Whether the latest exported file still states every value it would state now.

A file is current exactly when every value its layout cites, the taxpayer's
identity included, is unchanged. The export records the digest of those values
with its event; this module resolves them again, the way the export resolves
them, over the declaration's current calculation, the profile as it is now and
the elections the export recorded, and gives the digest they have now. A
recalculation that states every cited value again leaves the file current; a
changed figure, account or name makes it stale, whichever revision is current.
The calculation is a :class:`CalculationRevision` and the profile a :class:`TaxpayerProfile`.

When the values cannot be resolved now, because the export would refuse or a
record it reads is gone, nothing says the file still matches, so no digest is
given and the file is not current.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from ...core.errors.hierarchy import CadrumoError
from ...core.payment_election import PaymentElection
from ...core.payment_instalment_election import PaymentInstalmentElection
from ...core.prior_domiciliation_election import PriorDomiciliationElection
from ...core.refund_election import RefundElection
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.deadlines.models import TaxpayerProfile
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.transactions.own_accounts import OwnAccountRole
from ..filing.runtime import build_runtime_schema_provider
from .export_amendment_evidence import resolve_persisted_amendment_export_evidence
from .export_contracts import ModeloExportCommand
from .export_ports import ModeloExportPorts
from .export_preparation import build_revision_export_draft, resolve_work_unit_period
from .export_render_inputs import export_cited_values_digest, resolve_export_render_inputs
from .prior_domiciliation import resolveprior_domiciliation_election

#: The event payload key the export records the digest of its cited values under.
EXPORT_CITED_VALUES_DIGEST_KEY = "export_cited_values_digest"

#: Gives the digest of the values a recorded export's file would cite now, for the
#: declaration's current calculation, or ``None`` when they cannot be resolved.
type ExportCitedValuesReader = Callable[[CalculationRevision, Mapping[str, str], datetime, str], str | None]


def current_export_cited_values_digest(
    revision: CalculationRevision,
    exported: Mapping[str, str],
    exported_at: datetime,
    actor: str,
    *,
    workflow_profile: TaxpayerProfile,
    export_ports: ModeloExportPorts,
    operation: PinnedAuthorityOperation,
) -> str | None:
    """The digest of the values the recorded export's file would cite for ``revision`` now, or ``None``.

    ``revision`` is the :class:`CalculationRevision` the declaration holds now and the profile read is the
    active :class:`TaxpayerProfile`.

    ``exported`` is the export event's payload: the elections and the account it
    was made with are taken from it, so only what the file cites can differ.
    ``exported_at`` is when the file was made, the day its dated facts are read on.
    """
    work_unit = export_ports.work_unit.load().get(revision.work_unit_id)
    if work_unit is None:
        return None
    try:
        command = _command_from_export(revision, exported, actor)
        period = resolve_work_unit_period(work_unit)
        schema_provider = build_runtime_schema_provider(
            filing_year=period.filing_year, period=period, modelos=(str(work_unit.modelo),), operation=operation
        )
        amendment_evidence = resolve_persisted_amendment_export_evidence(
            command,
            revision,
            work_unit=work_unit,
            workflow_profile=workflow_profile,
            work_unit_repository=export_ports.work_unit,
            filing_repository=export_ports.filing,
            justificante_repository=export_ports.justificante,
            operation=operation,
        )
        prior_domiciliation_election = resolveprior_domiciliation_election(
            election=command.prior_domiciliation_election or PriorDomiciliationElection.KEEP,
            work_unit=work_unit,
            revision=revision,
            filing_repository=export_ports.filing,
            observation_repository=export_ports.observation,
            operation=operation,
        )
        draft = build_revision_export_draft(
            work_unit=work_unit,
            revision=revision,
            workflow_profile=workflow_profile,
            period=period,
            schema_provider=schema_provider,
            operation=operation,
        )
        inputs = resolve_export_render_inputs(
            command=command,
            work_unit=work_unit,
            revision=revision,
            workflow_profile=workflow_profile,
            period=period,
            approved=draft,
            exported_at=exported_at,
            prior_domiciliation_election=prior_domiciliation_election,
            amendment_evidence=amendment_evidence,
            export_ports=export_ports,
            schema_provider=schema_provider,
            operation=operation,
        )
    except (CadrumoError, ValueError):
        # The export would refuse these inputs now, so no file made from them can be said to match.
        return None
    return export_cited_values_digest(inputs, draft, authority=operation)


def _command_from_export(revision: CalculationRevision, exported: Mapping[str, str], actor: str) -> ModeloExportCommand:
    """The export command the recorded export was made with, for ``revision``."""
    role = exported.get("selected_account_role")
    account = exported.get("selected_own_account_id")
    prior = exported.get("prior_domiciliation_election")
    return ModeloExportCommand(
        calculation_revision_id=revision.calculation_revision_id,
        output_path=Path(exported.get("output_path") or "."),
        actor=actor,
        refund_election=RefundElection(exported.get("refund_election", RefundElection.COMPENSAR.value)),
        payment_election=PaymentElection(exported.get("payment_election", PaymentElection.INGRESO.value)),
        instalment_election=PaymentInstalmentElection(
            exported.get("instalment_election", PaymentInstalmentElection.SINGLE.value)
        ),
        prior_domiciliation_election=None if prior is None else PriorDomiciliationElection(prior),
        charge_account_id=account if role == OwnAccountRole.CHARGE.value else None,
        refund_account_id=account if role == OwnAccountRole.REFUND.value else None,
    )


__all__ = [
    "EXPORT_CITED_VALUES_DIGEST_KEY",
    "ExportCitedValuesReader",
    "current_export_cited_values_digest",
]
