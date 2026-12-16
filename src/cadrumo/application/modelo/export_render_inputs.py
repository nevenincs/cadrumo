"""What a fichero is rendered from, resolved once for the export and again for the check that a file still matches.

The export resolves the accounts, the result disposition, the producer snapshot
the layout cites and the dictionary values from one approved draft, then renders
those inputs. The same resolution, run again over the declaration's current
calculation and the elections the export recorded, says whether the file the
operator holds still states every value it would state now: the digest of the
values the file cites, identity included, is recorded with the export and
compared with the one these inputs give now. The calculation is a :class:`CalculationRevision`, the draft a
:class:`ModeloDraft` and the profile a :class:`TaxpayerProfile`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from pydantic_core import to_jsonable_python

from ...core.export_layout_format import ExportLayoutFormat
from ...core.hashing import content_hash_hex
from ...core.period import Period
from ...core.result_disposition import ResultDisposition
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.export_semantics import ExportDraftAttribute
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.payment_instalment_split import first_instalment_share
from ...domain.calculations.registry.schema_exports import ExportLayoutDefinition
from ...domain.deadlines.models import ChargeAccount, RefundAccount, TaxpayerProfile
from ...domain.filing.schema import ModeloDraft
from ...domain.filing.software_identity import AeatProductSoftwareIdentity
from ...domain.identifiers import canonical_decimal_string
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.work_unit import WorkUnit
from ...domain.period import calculation_filing_date
from ..calculations.observations_repository import PriorDomiciliationElectionProjection
from ..filing.export_producer import filing_producer_values
from ..filing.producer_snapshot import AmendmentEvidence, FilingProducerSnapshot
from ..filing.runtime import RegistryModeloSubview, RegistrySchemaAccessor
from .export_accounts import (
    build_export_producer_snapshot,
    export_charge_account,
    export_refund_account,
    refund_account_country,
    require_domiciliation_before_cutoff,
    require_instalment_election_admissible,
    require_m360_solicitud_for_export,
    resolve_export_accounts,
    selected_account_reference,
)
from .export_contracts import ModeloExportAccountReference, ModeloExportCommand
from .export_input_scope import cited_producer_keys, export_layout_fields
from .export_ports import ModeloExportPorts
from .export_preparation import compose_export_dictionary_values, envelope_stamped_software_identity
from .export_settlement import DeclaredSettlement, declared_settlement, settlement_dictionary_values
from .refund_account_authority import refund_account_legal_refs
from .result_disposition_resolution import resolve_modelo_result_disposition


@dataclass(frozen=True, slots=True)
class ExportRenderInputs:
    """Everything a fichero is rendered from besides its approved draft."""

    resolved_result_disposition: ResultDisposition | None
    domiciliation_cutoff_unverified: bool
    export_subview: RegistryModeloSubview
    export_layout: ExportLayoutDefinition | None
    producer_snapshot: FilingProducerSnapshot
    selected_account: ModeloExportAccountReference | None
    software_identity: AeatProductSoftwareIdentity | None
    dictionary_values: dict[str, object] | None


def resolve_export_render_inputs(
    *,
    command: ModeloExportCommand,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    workflow_profile: TaxpayerProfile,
    period: Period,
    approved: ModeloDraft,
    exported_at: datetime,
    prior_domiciliation_election: PriorDomiciliationElectionProjection,
    amendment_evidence: AmendmentEvidence | None,
    export_ports: ModeloExportPorts,
    schema_provider: RegistrySchemaAccessor,
    operation: PinnedAuthorityOperation,
) -> ExportRenderInputs:
    """Resolve the accounts, the disposition, the producer snapshot and the dictionary values, or refuse.

    Reads the :class:`CalculationRevision`, the approved :class:`ModeloDraft` and the :class:`TaxpayerProfile`.
    """
    m360_solicitud = require_m360_solicitud_for_export(
        command, work_unit=work_unit, export_ports=export_ports, authority=operation
    )
    accounts = resolve_export_accounts(
        command,
        work_unit=work_unit,
        export_ports=export_ports,
        exported_at=exported_at,
        m360_solicitud=m360_solicitud,
    )
    resolved_result_disposition = resolve_modelo_result_disposition(
        work_unit=work_unit,
        revision=revision,
        workflow_profile=workflow_profile,
        period=period,
        refund_election=command.refund_election,
        payment_election=command.payment_election,
        refund_account_country=refund_account_country(accounts.refund),
        operation=operation,
    )
    domiciliation_cutoff_unverified = require_domiciliation_before_cutoff(
        command,
        work_unit=work_unit,
        resolved_result_disposition=resolved_result_disposition,
        exported_at=exported_at,
        operation=operation,
    )
    settlement = declared_settlement(
        str(work_unit.modelo),
        schema_provider.get_snapshot(str(work_unit.modelo)).revision,
        {value.casilla_id: value.value for value in approved.values},
        disposition=resolved_result_disposition,
        authority=operation,
    )
    require_instalment_election_admissible(
        command,
        work_unit=work_unit,
        revision=revision,
        resolved_result_disposition=resolved_result_disposition,
        settled_amount=settlement.amount,
        accounts=accounts,
        exported_at=exported_at,
        operation=operation,
    )
    export_subview = schema_provider.get_subview(str(work_unit.modelo))
    export_layout = export_subview.export_layouts[0] if export_subview.export_layouts else None
    producer_snapshot = build_export_producer_snapshot(
        command=command,
        work_unit=work_unit,
        revision=revision,
        workflow_profile=workflow_profile,
        resolved_result_disposition=resolved_result_disposition,
        prior_domiciliation_election=prior_domiciliation_election,
        amendment_evidence=amendment_evidence,
        accounts=accounts,
        m360_solicitud=m360_solicitud,
        export_ports=export_ports,
        operation=operation,
        export_layout=export_layout,
        cited_producer_keys=cited_producer_keys(export_subview),
        cites_period_start=any(
            field.draft_attribute is ExportDraftAttribute.PERIOD_START_DATE
            for field in export_layout_fields(export_subview)
        ),
    )
    dictionary_values = _dictionary_values_with_settlement(
        command,
        approved=approved,
        producer_snapshot=producer_snapshot,
        work_unit=work_unit,
        operation=operation,
        export_subview=export_subview,
        export_layout=export_layout,
        settlement=settlement,
        disposition=resolved_result_disposition,
        charge_account=export_charge_account(accounts),
        refund_account=export_refund_account(accounts),
    )
    return ExportRenderInputs(
        resolved_result_disposition=resolved_result_disposition,
        domiciliation_cutoff_unverified=domiciliation_cutoff_unverified,
        export_subview=export_subview,
        export_layout=export_layout,
        producer_snapshot=producer_snapshot,
        selected_account=selected_account_reference(producer_snapshot, accounts=accounts),
        software_identity=envelope_stamped_software_identity(
            export_layout,
            product_software_identity=export_ports.product_software_identity,
        ),
        dictionary_values=dictionary_values,
    )


def export_cited_values_digest(inputs: ExportRenderInputs, draft: ModeloDraft, *, authority: GovernedFactSource) -> str:
    """Digest every value a file of ``draft`` and ``inputs`` cites, identity included, and nothing it does not.

    The draft's figures and bound values, the modelo, period and taxpayer the
    draft (a :class:`ModeloDraft`) is for, the producer values the layout cites and the dictionary
    values a dictionary layout reads. The calculation's revision id, the
    figures' provenance and kind and the approval stamp are not cited, so a
    recalculation that states every cited value again gives the same digest.
    """
    producer_values = filing_producer_values(inputs.producer_snapshot, authority=authority)
    cited = sorted(cited_producer_keys(inputs.export_subview), key=lambda key: key.value)
    payload: dict[str, object] = {
        "modelo": draft.modelo,
        "period": draft.period.registry_token,
        "filing_year": draft.period.filing_year,
        "subject_tax_id": str(draft.subject_tax_id),
        "profile_tax_id": str(draft.profile_tax_id),
        "values": [
            [str(value.casilla_id), _canonical(value.value)]
            for value in sorted(draft.values, key=lambda value: value.casilla_id)
        ],
        "binding_values": [
            [str(value.binding_id), value.row_index, _canonical(value.value)]
            for value in sorted(draft.binding_values, key=lambda value: (value.binding_id, value.row_index or 0))
        ],
        "producer_values": {key.value: _canonical(producer_values.get(key)) for key in cited},
        "dictionary_values": None
        if inputs.dictionary_values is None
        else {name: _canonical(value) for name, value in inputs.dictionary_values.items()},
        "result_disposition": None
        if inputs.resolved_result_disposition is None
        else inputs.resolved_result_disposition.value,
    }
    return content_hash_hex(payload)


def _canonical(value: object) -> object:
    """A value as the digest compares it: an amount by its value, whatever its written scale."""
    if isinstance(value, Decimal):
        return canonical_decimal_string(value)
    return to_jsonable_python(value)


def _dictionary_values_with_settlement(
    command: ModeloExportCommand,
    *,
    approved: ModeloDraft,
    producer_snapshot: FilingProducerSnapshot,
    work_unit: WorkUnit,
    operation: PinnedAuthorityOperation,
    export_subview: RegistryModeloSubview,
    export_layout: ExportLayoutDefinition | None,
    settlement: DeclaredSettlement,
    disposition: ResultDisposition | None,
    charge_account: ChargeAccount | None,
    refund_account: RefundAccount | None,
) -> dict[str, object] | None:
    """Return the export dictionary values with the declared settlement values merged in."""
    dictionary_values = _dictionary_values_for_export(
        approved,
        producer_snapshot,
        work_unit,
        operation,
        export_subview,
        export_layout,
    )
    if dictionary_values is not None:
        dictionary_values.update(
            _settlement_values_for_export(
                command,
                settlement=settlement,
                work_unit=work_unit,
                disposition=disposition,
                charge_account=charge_account,
                refund_account=refund_account,
                operation=operation,
            )
        )
    return dictionary_values


def _settlement_values_for_export(
    command: ModeloExportCommand,
    *,
    settlement: DeclaredSettlement,
    work_unit: WorkUnit,
    disposition: ResultDisposition | None,
    charge_account: ChargeAccount | None,
    refund_account: RefundAccount | None,
    operation: PinnedAuthorityOperation,
) -> dict[str, object]:
    """Derive the settlement, instalment and account values an XML dictionary export carries."""
    return settlement_dictionary_values(
        disposition=disposition,
        settlement=settlement,
        instalment=command.instalment_election,
        first_instalment_share=first_instalment_share(
            str(work_unit.modelo),
            period_day=calculation_filing_date(work_unit.period, authority=operation),
            authority=operation,
        ),
        charge_account=charge_account,
        refund_account=refund_account,
        refund_legal_refs=lambda: refund_account_legal_refs(work_unit, operation=operation),
    )


def _dictionary_values_for_export(
    approved: ModeloDraft,
    producer_snapshot: FilingProducerSnapshot,
    work_unit: WorkUnit,
    operation: PinnedAuthorityOperation,
    export_subview: RegistryModeloSubview,
    export_layout: ExportLayoutDefinition | None,
) -> dict[str, object] | None:
    return (
        compose_export_dictionary_values(
            draft=approved,
            taxpayer_identity=producer_snapshot.taxpayer_identity,
            bucket_id=work_unit.bucket_id,
            operation=operation,
            profile_export_bindings=export_subview.profile_export_bindings,
        )
        if export_layout is not None and export_layout.format is ExportLayoutFormat.XML_DICTIONARY
        else None
    )


__all__ = ["ExportRenderInputs", "export_cited_values_digest", "resolve_export_render_inputs"]
