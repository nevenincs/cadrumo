"""Parse activity-asset statements from the Ledger TUI inputs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, TypeAdapter, ValidationError

from ....application.actividad_asset.operation_dtos import ActivityAssetDisposalSnapshot
from ....application.actividad_asset.request_restoration import restoring
from ....application.operations.public_scalar import PublicDecimal, require_stated_decimals
from ....core.decimal.grammar import CENT_FRACTION_DIGITS, try_parse_canonical_decimal
from ....core.errors.hierarchy import CadrumoError
from ....core.i18n.render import tr
from ....core.parsing.dates import require_iso8601_date
from ....domain.renta.actividad_asset.disposal import ActivityAssetDisposalReason, PriorFreeDepreciationRegime
from ....domain.renta.actividad_asset.election import ActivityAssetAmortizationElection, AmortizationMethod
from ....domain.renta.actividad_asset.lifecycle import ActivityAssetBasis, ActivityAssetRevision

_STATED_REVISION = TypeAdapter(Annotated[ActivityAssetRevision, AfterValidator(require_stated_decimals)])
"""A revision as its JSON states it, each number judged before its text is read into a decimal."""


class InputRefusedError(CadrumoError):
    """An entry the operator can correct, already worded for the screen in the interface language."""


def stated_date(text: str) -> date:
    """Read a day written as ``YYYY-MM-DD``, or say how to write it."""
    try:
        return require_iso8601_date(text)
    except ValueError:
        raise InputRefusedError(tr("tui.ledger.activity_asset.errors.date_invalid")) from None


def _amount(text: str) -> Decimal:
    """Read a hand-typed euro amount, or say how to write it; ``1.000`` and ``1e3`` are refused."""
    parsed = try_parse_canonical_decimal(text, signed=False, max_fraction_digits=CENT_FRACTION_DIGITS)
    if parsed is None:
        raise InputRefusedError(tr("tui.ledger.activity_asset.errors.amount_invalid"))
    return parsed


def stated_choice[Choice: StrEnum](choices: type[Choice], text: str) -> Choice:
    """Read one member of a closed set, or list the members."""
    try:
        return choices(text)
    except ValueError:
        raise InputRefusedError(
            tr("tui.ledger.activity_asset.errors.choice_invalid", options=", ".join(member.value for member in choices))
        ) from None


def stated_disposal(read_value: Callable[[str], str]) -> ActivityAssetDisposalSnapshot:
    """Read the baja's inputs; a blank amount is refused because only a written 0.00 states zero."""
    market_value = read_value("asset-disposal-market-value")
    prior_regime = read_value("asset-disposal-prior-regime")
    later_affectation = read_value("asset-disposal-later-affectation")
    return ActivityAssetDisposalSnapshot(
        disposal_date=stated_date(read_value("asset-disposal-date")),
        reason=stated_choice(ActivityAssetDisposalReason, read_value("asset-disposal-reason")),
        proceeds=_required_amount(
            read_value("asset-disposal-proceeds"), field=tr("tui.ledger.activity_asset.disposal_proceeds")
        ),
        transmission_costs=_required_amount(
            read_value("asset-disposal-costs"), field=tr("tui.ledger.activity_asset.disposal_costs")
        ),
        market_value=_public_amount(market_value) if market_value else None,
        prior_free_depreciation_regime=stated_choice(PriorFreeDepreciationRegime, prior_regime)
        if prior_regime
        else None,
        later_affectation_on=stated_date(later_affectation) if later_affectation else None,
    )


def _required_amount(text: str, *, field: str) -> PublicDecimal:
    """Read an amount that must be stated, naming the field left blank."""
    if not text:
        raise InputRefusedError(tr("tui.ledger.activity_asset.errors.amount_required", field=field))
    return _public_amount(text)


def _public_amount(text: str) -> PublicDecimal:
    return PublicDecimal(decimal=str(_amount(text)))


def stated_revision(read_value: Callable[[str], str], revision_json: str) -> ActivityAssetRevision:
    """Read the revision, with each typed fact the operator stated in place of the one it carries."""
    try:
        revision = _STATED_REVISION.validate_json(revision_json)
    except ValidationError:
        raise InputRefusedError(
            tr("tui.ledger.activity_asset.errors.json_invalid", field=tr("tui.ledger.activity_asset.revision"))
        ) from None
    price = _fact_amount(read_value, "asset-price")
    non_deductible_iva = _fact_amount(read_value, "asset-non-deductible-iva")
    in_service = read_value("asset-in-service-date")
    method = read_value("asset-method")
    updates: dict[str, object] = {}
    if price is not None or non_deductible_iva is not None:
        basis = dict(revision.basis)
        if price is not None:
            basis["basis_amount"] = price
        if non_deductible_iva is not None:
            basis["non_deductible_iva"] = non_deductible_iva
        updates["basis"] = ActivityAssetBasis.model_validate(basis)
    if in_service:
        updates["in_service_date"] = stated_date(in_service)
    if method:
        election = dict(revision.amortization)
        election["method"] = stated_choice(AmortizationMethod, method)
        updates["amortization"] = restoring(lambda: ActivityAssetAmortizationElection.model_validate(election))
    if not updates:
        return revision
    return ActivityAssetRevision.model_validate({**dict(revision), **updates})


def _fact_amount(read_value: Callable[[str], str], input_id: str) -> Decimal | None:
    """Read a stated amount; an empty field is no statement."""
    text = read_value(input_id)
    return _amount(text) if text else None


__all__ = [
    "InputRefusedError",
    "stated_choice",
    "stated_date",
    "stated_disposal",
    "stated_revision",
]
