"""Typed projection of the member-state identifications that reach the intra-community rules for goods only."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Final

from ...iva.schema import EUMemberState
from .eu_member_state_catalogue import resolve_eu_member_state_catalogue
from .facts.resolution import unique_mapping_tokens
from .facts.string_mapping import MappingValueWhitespace, StringMappingFact, StringMappingPolicy
from .governed_fact_boundary import cache_for_authority
from .governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from .schema_base import DateAxis

_SUBJECT: Final = "goods-only member-state identification"
_GOODS_ONLY_KEY: Final = "member_state.goods_only"
_SERVICE_CLAVES_KEY: Final = "modelo.349.service_claves"

_FACT = StringMappingFact(
    fact_id="eu-member-state-goods-only-identification",
    date_axis=DateAxis.FILING_PERIOD,
    policy=StringMappingPolicy(subject=_SUBJECT, value_whitespace=MappingValueWhitespace.PRESERVE),
)


@dataclass(frozen=True, slots=True)
class GoodsOnlyIdentification:
    """The identifications that report goods only, and the Modelo 349 claves that report services."""

    member_states: frozenset[EUMemberState]
    service_claves: frozenset[str]

    def admits(self, identification: EUMemberState, clave: str) -> bool:
        """Whether a counterparty identified in ``identification`` can be reported under ``clave``."""
        return identification not in self.member_states or clave not in self.service_claves


@cache_for_authority(maxsize=512)
def _scoped(authority: GovernedFactSource, effective_date: date) -> GoodsOnlyIdentification:
    entries = _FACT.resolve_scoped_entries(effective_date=effective_date, authority=authority)
    catalogue = resolve_eu_member_state_catalogue(
        effective_date=effective_date,
        authority=authority,
    )
    return GoodsOnlyIdentification(
        member_states=frozenset(
            catalogue.require(token) for token in unique_mapping_tokens(entries, _GOODS_ONLY_KEY, subject=_SUBJECT)
        ),
        service_claves=frozenset(unique_mapping_tokens(entries, _SERVICE_CLAVES_KEY, subject=_SUBJECT)),
    )


def resolve_goods_only_identification(
    *,
    effective_date: date,
    authority: GovernedFactSource | None = None,
) -> GoodsOnlyIdentification:
    """Resolve, on the supply's date, which identifications reach the intra-community rules for goods only."""
    selected = require_governed_fact_authority(authority, subject=_SUBJECT)
    return _scoped(selected, effective_date)


__all__ = ["GoodsOnlyIdentification", "resolve_goods_only_identification"]
