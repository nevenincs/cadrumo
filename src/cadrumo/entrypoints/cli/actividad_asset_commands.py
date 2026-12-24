"""Thin machine-facing adapter for registered activity-asset operations."""

from __future__ import annotations

import json
from typing import Annotated

import typer
from pydantic import AfterValidator, BaseModel, Field, TypeAdapter, ValidationError, field_validator
from pydantic_core import InitErrorDetails

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.secure_input import MachineSecretPayload, read_protected_json_stdin

from ...application.actividad_asset.activity_asset_contracts import (
    ActivityAssetAcquisitionPart,
    ActivityAssetKeptPart,
    ActivityAssetSupersedingClaim,
)
from ...application.actividad_asset.activity_asset_read_models import ActivityAssetPlanRow
from ...application.actividad_asset.operation_dtos import ActivityAssetDisposalSnapshot
from ...application.operations.public_scalar import PublicDecimal, require_stated_decimals
from ...core.errors.hierarchy import InternalInvariantError
from ...core.i18n.render import tr
from ...domain.renta.actividad_asset.disposal import ActivityAssetDisposalReason, PriorFreeDepreciationRegime
from ...domain.renta.actividad_asset.lifecycle import ActivityAssetRevision, AssetKind
from ...domain.renta.actividad_asset.register_records import AcquisitionDocumentKind, ActivityAssetDescriptorFacts
from ...domain.renta.actividad_asset.schedule import ScheduledAmortizationCharge, parse_requested_free_amount
from .actividad_asset_payloads import (
    ActivityAssetFilingHandoffPayload,
    ActivityAssetForecastPayload,
    ActivityAssetHistoryPayload,
    ActivityAssetReadPayload,
    ActivityAssetSplitAcquisitionPayload,
)
from .actividad_asset_receipts import claim_receipt, inspection_receipt
from .common import emit_envelope
from .date_parsing import parse_iso_date
from .decimal_parsing import parse_decimal_amount
from .operation_ledger_actividad_asset import (
    acquisition_candidates_activity_asset,
    calculate_activity_asset_disposal,
    claim_activity_asset,
    correct_activity_asset,
    create_activity_asset,
    describe_activity_asset,
    dispose_activity_asset,
    filing_handoff_activity_asset,
    forecast_activity_asset,
    form_options_activity_asset,
    inspect_activity_asset,
    list_activity_assets,
    plan_activity_asset,
    split_activity_asset_acquisition,
    timeline_activity_asset,
)

_STATED_REVISION = TypeAdapter(Annotated[ActivityAssetRevision, AfterValidator(require_stated_decimals)])
"""A revision as its JSON states it, each number judged before its text is read into a decimal."""
_SUPERSEDING_CLAIMS = TypeAdapter(tuple[ActivityAssetSupersedingClaim, ...])
_ACQUISITION_PARTS = TypeAdapter(tuple[ActivityAssetAcquisitionPart, ...])


class _ActivityAssetCreateInput(MachineSecretPayload):
    """The typed revision and its descriptor in one protected stdin object."""

    revision: ActivityAssetRevision = Field(repr=False)
    descriptor: ActivityAssetDescriptorFacts = Field(repr=False)

    @field_validator("revision", mode="before")
    @classmethod
    def _parse_revision(cls, value: object) -> ActivityAssetRevision:
        # The protected reader checks every object for duplicate keys before
        # these models apply their strict JSON rules for dates, enums and decimals.
        return _STATED_REVISION.validate_json(json.dumps(value))

    @field_validator("descriptor", mode="before")
    @classmethod
    def _parse_descriptor(cls, value: object) -> ActivityAssetDescriptorFacts:
        return ActivityAssetDescriptorFacts.model_validate_json(json.dumps(value))


def _descriptor(
    name: str,
    serial_number: str | None,
    description: str | None,
    document_kind: str | None,
    document_number: str | None,
    supplier_name: str | None,
    supplier_tax_id: str | None,
) -> ActivityAssetDescriptorFacts:
    return ActivityAssetDescriptorFacts(
        name=name,
        serial_number=serial_number,
        description=description,
        document_kind=None if document_kind is None else AcquisitionDocumentKind(document_kind),
        document_number=document_number,
        supplier_name=supplier_name,
        supplier_tax_id=supplier_tax_id,
    )


def actividad_asset_create(
    ctx: typer.Context,
    asset_stdin: bool = False,
) -> None:
    """Create an activity asset from one protected JSON input object."""
    refusal_key = "cli.app.ledger.actividad_asset.create_input_refused"
    if not asset_stdin:
        raise CliRefusedBoundaryError(translated_message=refusal_key)
    payload = read_protected_json_stdin(_ActivityAssetCreateInput, refusal_message=refusal_key)
    result = create_activity_asset(ctx, revision=payload.revision, descriptor=payload.descriptor)
    if result.history is None:
        raise InternalInvariantError("successful activity-asset creation omitted its history")
    history = result.history.to_domain()
    payload = ActivityAssetHistoryPayload(root=history.model_dump(mode="json"))
    emit_envelope(
        ctx,
        command="ledger.actividad_asset.create",
        result=payload,
        lines=(f"revisions\t{len(history.revisions)}",),
    )


def actividad_asset_inspect(ctx: typer.Context, asset_id: str) -> None:
    """Inspect one activity asset revision chain."""
    result = inspect_activity_asset(ctx, asset_id=asset_id)
    if result.asset_id is None or result.revisions is None:
        raise InternalInvariantError("successful activity-asset inspection omitted its revision chain")
    receipt = inspection_receipt(asset_id, tuple(item.revision.to_domain() for item in result.revisions))
    emit_envelope(
        ctx,
        command="ledger.actividad_asset.inspect",
        result=receipt,
        lines=(f"asset_id\t{receipt.asset_id}", f"revisions\t{len(receipt.revisions)}"),
    )


def correction_revision(revision_json: str) -> ActivityAssetRevision:
    """Parse a correction's revision, which states its baja or states null to remove it."""
    revision = _STATED_REVISION.validate_json(revision_json)
    if "disposal" not in revision.model_fields_set:
        missing = InitErrorDetails(type="missing", loc=("disposal",), input={})
        raise ValidationError.from_exception_data(ActivityAssetRevision.__name__, [missing])
    return revision


def actividad_asset_correct(
    ctx: typer.Context,
    revision_json: str,
    superseding_claims_json: str | None = None,
) -> None:
    """Append a typed JSON correction revision, with the claims it replaces in the same write."""
    result = correct_activity_asset(
        ctx,
        revision=correction_revision(revision_json),
        superseding_claims=(
            () if superseding_claims_json is None else _SUPERSEDING_CLAIMS.validate_json(superseding_claims_json)
        ),
    )
    if result.history is None:
        raise InternalInvariantError("successful activity-asset correction omitted its history")
    history = result.history.to_domain()
    payload = ActivityAssetHistoryPayload(root=history.model_dump(mode="json"))
    emit_envelope(
        ctx,
        command="ledger.actividad_asset.correct",
        result=payload,
        lines=(f"revisions\t{len(history.revisions)}",),
    )


def actividad_asset_split_acquisition(
    ctx: typer.Context,
    transaction_id: str,
    parts_json: str,
    kept_json: str | None = None,
) -> None:
    """Split one purchase into the elements it bought, each with its own taxable base and IVA."""
    result = split_activity_asset_acquisition(
        ctx,
        transaction_id=transaction_id,
        parts=_ACQUISITION_PARTS.validate_json(parts_json),
        kept=None if kept_json is None else ActivityAssetKeptPart.model_validate_json(kept_json),
    )
    if result.parent_transaction_id is None or result.part_transaction_ids is None:
        raise InternalInvariantError("successful purchase split omitted its parts")
    history = None if result.history is None else result.history.to_domain().model_dump(mode="json")
    payload = ActivityAssetSplitAcquisitionPayload(
        parent_transaction_id=result.parent_transaction_id,
        part_transaction_ids=list(result.part_transaction_ids),
        history=history,
    )
    emit_envelope(
        ctx,
        command="ledger.actividad_asset.split_acquisition",
        result=payload,
        lines=tuple(f"part\t{transaction_id}" for transaction_id in result.part_transaction_ids),
    )


def actividad_asset_forecast(
    ctx: typer.Context,
    asset_id: str,
    covered_from: str,
    covered_until: str,
    free_depreciation_amount: str | None = None,
    supersedes_claim_id: str | None = None,
) -> None:
    """Preview an asset charge under its revision's election without recording a claim."""
    result = forecast_activity_asset(
        ctx,
        asset_id=asset_id,
        covered_from=parse_iso_date(covered_from, label="covered-from"),
        covered_until=parse_iso_date(covered_until, label="covered-until"),
        requested_free_amount=parse_requested_free_amount(free_depreciation_amount),
        supersedes_claim_id=supersedes_claim_id,
    )
    if result.forecast is None:
        raise InternalInvariantError("successful activity-asset forecast omitted its schedule")
    forecast = result.forecast.to_domain()
    payload = ActivityAssetForecastPayload(root=forecast.model_dump(mode="json"))
    emit_envelope(ctx, command="ledger.actividad_asset.forecast", result=payload, lines=(f"amount\t{forecast.amount}",))


def actividad_asset_record_claim(
    ctx: typer.Context,
    forecast_json: str,
    supersedes_claim_id: str | None = None,
) -> None:
    """Explicitly record one forecast as an idempotent claim."""
    completed = claim_activity_asset(
        ctx,
        forecast=ScheduledAmortizationCharge.model_validate_json(forecast_json),
        supersedes_claim_id=supersedes_claim_id,
    )
    if completed.claim_result is None:
        raise InternalInvariantError("successful activity-asset claim omitted its persisted result")
    result = completed.claim_result.to_domain()
    emit_envelope(
        ctx,
        command="ledger.actividad_asset.claim",
        result=claim_receipt(result),
        lines=(f"claim_id\t{result.claim.claim_id}", f"reused\t{str(result.reused_existing_claim).lower()}"),
    )


def actividad_asset_filing_handoff(ctx: typer.Context, tax_year: int, m130_period: str) -> None:
    """Inspect non-consuming M100 and M130 claim projections."""
    result = filing_handoff_activity_asset(ctx, tax_year=tax_year, m130_period=m130_period)
    if result.filing_handoff is None:
        raise InternalInvariantError("successful activity-asset handoff omitted its filing projections")
    handoff = result.filing_handoff.to_domain()
    if handoff.material_m130 is None or handoff.intangible_m130 is None:
        raise InternalInvariantError("activity-asset handoff for a Modelo 130 period omitted its accruals")
    emit_envelope(
        ctx,
        command="ledger.actividad_asset.filing_handoff",
        result=ActivityAssetFilingHandoffPayload(root=handoff.model_dump(mode="json")),
        lines=(
            f"m100_material\t{'box_unbound' if handoff.material_m100 is None else handoff.material_m100.amount}",
            f"m100_intangible\t{'box_unbound' if handoff.intangible_m100 is None else handoff.intangible_m100.amount}",
            f"m130_material\t{handoff.material_m130.amount}",
            f"m130_intangible\t{handoff.intangible_m130.amount}",
        ),
    )


def _emit_read(ctx: typer.Context, command: str, projection: BaseModel, *lines: str) -> None:
    document = projection.model_dump(mode="json", exclude={"profile_id", "authority", "outcome", "refusal"})
    emit_envelope(ctx, command=command, result=ActivityAssetReadPayload(root=document), lines=lines)


def actividad_asset_describe(
    ctx: typer.Context,
    asset_id: str,
    name: str,
    serial_number: str | None = None,
    description: str | None = None,
    document_kind: str | None = None,
    document_number: str | None = None,
    supplier_name: str | None = None,
    supplier_tax_id: str | None = None,
) -> None:
    """Append one element's descriptive facts, which change no calculation."""
    result = describe_activity_asset(
        ctx,
        asset_id=asset_id,
        descriptor=_descriptor(
            name,
            serial_number,
            description,
            document_kind,
            document_number,
            supplier_name,
            supplier_tax_id,
        ),
    )
    if result.history is None:
        raise InternalInvariantError("successful activity-asset description omitted its history")
    history = result.history.to_domain()
    emit_envelope(
        ctx,
        command="ledger.actividad_asset.describe",
        result=ActivityAssetHistoryPayload(root=history.model_dump(mode="json")),
        lines=(f"descriptors\t{len(history.descriptors)}",),
    )


def _euro_amount(raw: str, *, label: str) -> PublicDecimal:
    """Read a hand-typed euro amount with the canonical grammar, so ``1.000`` is refused rather than one euro."""
    return PublicDecimal(decimal=str(parse_decimal_amount(raw, label=label, signed=False)))


def _disposal(
    disposal_date: str,
    reason: str,
    proceeds: str,
    transmission_costs: str,
    market_value: str | None,
    prior_free_depreciation_regime: str | None,
    later_affectation_on: str | None,
) -> ActivityAssetDisposalSnapshot:
    return ActivityAssetDisposalSnapshot(
        disposal_date=parse_iso_date(disposal_date, label="disposal-date"),
        reason=ActivityAssetDisposalReason(reason),
        proceeds=_euro_amount(proceeds, label="--proceeds"),
        transmission_costs=_euro_amount(transmission_costs, label="--transmission-costs"),
        market_value=None if market_value is None else _euro_amount(market_value, label="--market-value"),
        prior_free_depreciation_regime=(
            None
            if prior_free_depreciation_regime is None
            else PriorFreeDepreciationRegime(prior_free_depreciation_regime)
        ),
        later_affectation_on=(
            None if later_affectation_on is None else parse_iso_date(later_affectation_on, label="later-affectation-on")
        ),
    )


def actividad_asset_dispose(
    ctx: typer.Context,
    asset_id: str,
    disposal_date: str,
    reason: str,
    proceeds: str,
    transmission_costs: str,
    market_value: str | None = None,
    prior_free_depreciation_regime: str | None = None,
    later_affectation_on: str | None = None,
) -> None:
    """Record one element's baja, superseding the claims past its last service day in the same write."""
    result = dispose_activity_asset(
        ctx,
        asset_id=asset_id,
        disposal=_disposal(
            disposal_date,
            reason,
            proceeds,
            transmission_costs,
            market_value,
            prior_free_depreciation_regime,
            later_affectation_on,
        ),
    )
    if result.history is None:
        raise InternalInvariantError("successful activity-asset baja omitted its history")
    history = result.history.to_domain()
    emit_envelope(
        ctx,
        command="ledger.actividad_asset.dispose",
        result=ActivityAssetHistoryPayload(root=history.model_dump(mode="json")),
        lines=(f"revisions\t{len(history.revisions)}", f"claims\t{len(history.claims)}"),
    )


def stated_disposal(
    disposal_date: str | None,
    reason: str | None,
    proceeds: str | None,
    transmission_costs: str | None,
    market_value: str | None,
    prior_free_depreciation_regime: str | None,
    later_affectation_on: str | None,
) -> ActivityAssetDisposalSnapshot | None:
    """Build the preview these options state, or ``None`` to read the recorded baja.

    A preview states its proceeds and costs as a baja does; an omitted one is
    refused rather than shown as a zero nobody entered.
    """
    if disposal_date is None:
        return None
    absent = [
        InitErrorDetails(type="missing", loc=(name,), input={})
        for name, value in (("proceeds", proceeds), ("transmission_costs", transmission_costs))
        if value is None
    ]
    if absent:
        raise ValidationError.from_exception_data(ActivityAssetDisposalSnapshot.__name__, absent)
    return _disposal(
        disposal_date,
        reason or "",
        str(proceeds),
        str(transmission_costs),
        market_value,
        prior_free_depreciation_regime,
        later_affectation_on,
    )


def actividad_asset_disposal_calculate(
    ctx: typer.Context,
    asset_id: str,
    disposal_date: str | None = None,
    reason: str | None = None,
    proceeds: str | None = None,
    transmission_costs: str | None = None,
    market_value: str | None = None,
    prior_free_depreciation_regime: str | None = None,
    later_affectation_on: str | None = None,
) -> None:
    """Work out a baja's figures: the one these options state as a preview, or else the recorded one."""
    stated = stated_disposal(
        disposal_date,
        reason,
        proceeds,
        transmission_costs,
        market_value,
        prior_free_depreciation_regime,
        later_affectation_on,
    )
    result = calculate_activity_asset_disposal(ctx, asset_id=asset_id, disposal=stated)
    calculation = result.calculation
    if calculation is None:
        raise InternalInvariantError("successful activity-asset baja calculation omitted its figures")
    _emit_read(
        ctx,
        "ledger.actividad_asset.disposal_calculate",
        result,
        f"net_value\t{calculation.net_value.decimal}",
        f"excess\t{calculation.excess.decimal}",
        f"result\t{calculation.result.decimal if calculation.result else ''}",
    )


def actividad_asset_list(ctx: typer.Context) -> None:
    """List the register's elements with their figures and findings."""
    result = list_activity_assets(ctx)
    _emit_read(
        ctx,
        "ledger.actividad_asset.list",
        result,
        *(f"{row.asset_id}\t{row.name or ''}\t{row.state.value}" for row in result.rows or ()),
    )


def actividad_asset_plan(ctx: typer.Context, asset_id: str) -> None:
    """Show one element's amortization plan, year by year."""
    result = plan_activity_asset(ctx, asset_id=asset_id)
    _emit_read(
        ctx,
        "ledger.actividad_asset.plan",
        result,
        *(
            f"{row.tax_year}\t{row.planned.decimal if row.planned else row.absence or ''}"
            f"\t{row.claimed.decimal}\t{row.claim_state.value}\t{minimum_amortization_fields(row)}"
            for row in result.rows or ()
        ),
    )


def minimum_amortization_fields(row: ActivityAssetPlanRow) -> str:
    """Label the served minimum amortization, naming a year without authority rather than hiding it.

    A figure from an incomplete walk leaves a year out, so it carries the word
    for incomplete instead of reading as the whole minimum.
    """
    figure = row.minimum_through.decimal if row.minimum_through is not None else ""
    fields = [tr("cli.ledger.actividad_asset.plan_minimum"), figure]
    if not row.minimum_complete:
        fields.append(tr("cli.ledger.actividad_asset.plan_minimum_incomplete"))
    return "\t".join(fields)


def actividad_asset_timeline(ctx: typer.Context, asset_id: str) -> None:
    """Show one element's history in order."""
    result = timeline_activity_asset(ctx, asset_id=asset_id)
    _emit_read(
        ctx,
        "ledger.actividad_asset.timeline",
        result,
        *(f"{event.sequence}\t{event.kind.value}\t{event.record_id}" for event in result.events or ()),
    )


def actividad_asset_form_options(ctx: typer.Context, asset_kind: str, tax_year: int) -> None:
    """Show the methods and table groups the registry admits."""
    result = form_options_activity_asset(ctx, asset_kind=AssetKind(asset_kind), tax_year=tax_year)
    if result.options is None:
        raise InternalInvariantError("successful activity-asset form options omitted their content")
    _emit_read(
        ctx,
        "ledger.actividad_asset.form_options",
        result,
        f"methods\t{len(result.options.methods)}",
        f"table_groups\t{len(result.options.table_groups)}",
    )


def actividad_asset_acquisition_candidates(ctx: typer.Context) -> None:
    """List the ledger payments an element could name as its acquisition."""
    result = acquisition_candidates_activity_asset(ctx)
    _emit_read(
        ctx,
        "ledger.actividad_asset.acquisition_candidates",
        result,
        *(f"{item.transaction_id}\t{item.booked_date}\t{item.amount.decimal}" for item in result.candidates or ()),
    )


__all__ = [
    "actividad_asset_acquisition_candidates",
    "actividad_asset_correct",
    "actividad_asset_create",
    "actividad_asset_describe",
    "actividad_asset_disposal_calculate",
    "actividad_asset_dispose",
    "actividad_asset_filing_handoff",
    "actividad_asset_forecast",
    "actividad_asset_form_options",
    "actividad_asset_inspect",
    "actividad_asset_list",
    "actividad_asset_plan",
    "actividad_asset_record_claim",
    "actividad_asset_split_acquisition",
    "actividad_asset_timeline",
]
