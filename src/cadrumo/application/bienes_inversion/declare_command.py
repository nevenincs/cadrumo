"""Declaring a capital good from operator intent, rather than from a finished record.

``BienesInversionRegisterService.declare`` takes a
:class:`BienInversionIvaRecord` that is already valid. Someone has to build it,
and building it is not clerical: the operator supplies a disposal year and a
disposal regime as two separate answers, and neither is meaningful without the
other. That pairing rule lived in the CLI, which meant the register could only
be added to from one surface — and a second surface adding to it would have had
to restate the rule and hope it matched.

The refusal is typed rather than an interface error, because a half-declared
disposal is a fact about the declaration, not about how it was typed in. The
adapter maps it to its own message; a different frontend maps it differently.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Self

from pydantic import BaseModel, NonNegativeInt

from ...core.errors.hierarchy import CadrumoError
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.bienes_inversion.register import (
    BienesInversionIvaRegister,
    BienInversionDisposal,
    BienInversionIvaRecord,
)
from ...domain.bienes_inversion.vocabulary import BienInversionDisposalRegime, BienInversionKind
from ...domain.calculations.registry.bienes_inversion_catalogue import (
    require_bien_inversion_disposal_regime,
    require_bien_inversion_kind,
)
from ...domain.calculations.registry.governed_fact_boundary import require_explicit_authority
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource, validating_governed_facts
from .service import BienesInversionRegisterService


class BienInversionDisposalIncompleteError(CadrumoError):
    """Raised when exactly one half of a disposal was supplied.

    A disposal is a year AND a regime: the year alone does not say how the
    remaining window is imputed, and the regime alone does not say when. The
    error names which half is missing so a surface can point at the right
    input.
    """

    def __init__(self, *, missing: str) -> None:
        """Record which half of the disposal pair was omitted."""
        super().__init__(f"a bien de inversión disposal requires both a year and a regime; {missing} is missing")
        self.missing = missing


class BienInversionDeclarationCommand(BaseModel):
    """One operator's intent to track a capital good in the register."""

    model_config = STRICT_FROZEN_CONFIG

    identifier: str
    description: str
    acquisition_year: NonNegativeInt
    acquisition_ledger_id: str
    cuota_soportada: Decimal
    prorrata_inicial_pct: Decimal
    kind: BienInversionKind
    art108_elegible: bool = True
    prorrata_sector_id: str | None = None
    disposal_year: NonNegativeInt | None = None
    disposal_regime: BienInversionDisposalRegime | None = None

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate capital-good kind and disposal regime against ``authority``."""
        selected = require_explicit_authority(authority, subject="BienInversionDeclarationCommand")
        with validating_governed_facts(selected):
            require_bien_inversion_kind(self.kind.value)
            if self.disposal_regime is not None:
                require_bien_inversion_disposal_regime(self.disposal_regime.value)
        return self


class BienInversionDeclarationResultV1(BaseModel):
    """The persisted record and the register it now belongs to."""

    model_config = STRICT_FROZEN_CONFIG

    record: BienInversionIvaRecord
    updated_register: BienesInversionIvaRegister


def resolve_bien_inversion_disposal(
    *,
    disposal_year: int | None,
    disposal_regime: BienInversionDisposalRegime | None,
) -> BienInversionDisposal | None:
    """Pair a disposal year with its regime, or refuse a half-supplied one.

    Args:
        disposal_year: The year the good was transmitted, when it was.
        disposal_regime: How the remaining window is imputed, when disposed.

    Returns:
        The disposal, or ``None`` when neither half was supplied.

    Raises:
        BienInversionDisposalIncompleteError: When exactly one half is present.
    """
    if disposal_year is None and disposal_regime is None:
        return None
    if disposal_year is None:
        raise BienInversionDisposalIncompleteError(missing="year")
    if disposal_regime is None:
        raise BienInversionDisposalIncompleteError(missing="regime")
    return BienInversionDisposal(year=disposal_year, regime=disposal_regime)


def build_bien_inversion_record(command: BienInversionDeclarationCommand) -> BienInversionIvaRecord:
    """Validate operator intent into a complete record before persistence.

    Keeping record construction separate lets registered operations distinguish
    known validation refusals from failures after a durable write has begun.
    """
    return BienInversionIvaRecord(
        identifier=command.identifier,
        description=command.description,
        acquisition_year=command.acquisition_year,
        cuota_soportada=command.cuota_soportada,
        prorrata_inicial_pct=command.prorrata_inicial_pct,
        kind=command.kind,
        art108_elegible=command.art108_elegible,
        acquisition_ledger_id=command.acquisition_ledger_id,
        prorrata_sector_id=command.prorrata_sector_id,
        disposal=resolve_bien_inversion_disposal(
            disposal_year=command.disposal_year,
            disposal_regime=command.disposal_regime,
        ),
    )


def persist_bien_inversion_record(
    record: BienInversionIvaRecord,
    *,
    service: BienesInversionRegisterService,
) -> BienInversionDeclarationResultV1:
    """Persist one already validated record and return its canonical result."""
    register = service.declare(record)
    return BienInversionDeclarationResultV1(record=record, updated_register=register)


__all__ = [
    "BienInversionDeclarationCommand",
    "BienInversionDeclarationResultV1",
    "BienInversionDisposalIncompleteError",
    "build_bien_inversion_record",
    "persist_bien_inversion_record",
    "resolve_bien_inversion_disposal",
]
