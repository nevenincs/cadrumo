"""Typed projection of the non-Modelo NIF-IVA country-format fact."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Final

from ....core.identity.nif_iva import NifIvaFormatSpec, NifIvaPrefix
from .errors import RegistryValidationError
from .facts.resolution import required_mapping_entry, unique_mapping_tokens
from .facts.string_mapping import (
    MappingValueWhitespace,
    StringMappingFact,
    StringMappingPolicy,
)
from .governed_fact_boundary import cache_for_authority
from .governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from .schema_base import DateAxis

_ENTRY_SUBJECT: Final = "NIF-IVA catalogue"

_FACT_ID = "nif-iva-country-format-catalogue"
_ORDER_KEY = "nif_iva.order"
_PREFIX = "nif_iva.prefix."
_NON_UNION_OSS = "nif_iva.non_union_oss."


@dataclass(frozen=True, slots=True)
class NifIvaDefinition:
    """One registry-declared NIF-IVA prefix and its structural format."""

    prefix: NifIvaPrefix
    iso_country: str
    iso_aliases: tuple[str, ...]
    spec: NifIvaFormatSpec


@dataclass(frozen=True, slots=True)
class NifIvaCatalogue:
    """Complete typed projection of the dated NIF-IVA country catalogue.

    ``non_union_oss`` is the structure of the number a Member State allocates to a
    supplier established outside the Union under the OSS non-Union scheme; it
    belongs to no country, so no country resolves to it.
    """

    definitions: tuple[NifIvaDefinition, ...]
    non_union_oss: NifIvaFormatSpec

    @property
    def prefixes(self) -> frozenset[NifIvaPrefix]:
        """Return every NIF-IVA prefix declared by the catalogue."""
        return frozenset(item.prefix for item in self.definitions)

    def require_prefix(self, value: object) -> NifIvaPrefix:
        """Return a prefix only when the selected fact declares it."""
        if isinstance(value, NifIvaPrefix):
            token = value
        elif isinstance(value, str):
            raw = value.strip().upper()
            if not raw:
                raise RegistryValidationError("NIF-IVA prefix must be non-empty")
            token = NifIvaPrefix.from_registry(raw)
        else:
            raise RegistryValidationError("NIF-IVA prefix must be a string token")
        if token not in self.prefixes:
            raise RegistryValidationError(
                f"NIF-IVA prefix {str(token)!r} is not declared by fact {_FACT_ID!r}",
            )
        return token

    def definition(self, value: object) -> NifIvaDefinition:
        """Return the definition for a registry-declared prefix."""
        token = self.require_prefix(value)
        return next(item for item in self.definitions if item.prefix == token)

    def prefix_for_country(self, value: object) -> NifIvaPrefix | None:
        """Resolve an ISO/IVA country token, refusing undeclared countries."""
        if isinstance(value, NifIvaPrefix):
            return self.require_prefix(value)
        if not isinstance(value, str):
            return None
        country = value.strip().upper()
        if not country:
            return None
        return next(
            (item.prefix for item in self.definitions if country in item.iso_aliases),
            None,
        )

    def format_for_country(self, value: object) -> NifIvaFormatSpec | None:
        """Return the structural format for a declared country or prefix."""
        prefix = self.prefix_for_country(value)
        if prefix is None:
            return None
        return self.definition(prefix).spec

    def iso_country_for_prefix(self, value: object) -> str:
        """Return the canonical ISO country for a declared prefix."""
        return self.definition(value).iso_country


_ENTRIES_POLICY = StringMappingPolicy(subject=_ENTRY_SUBJECT, value_whitespace=MappingValueWhitespace.PRESERVE)


_ENTRIES_FACT = StringMappingFact(fact_id=_FACT_ID, date_axis=DateAxis.FILING_PERIOD, policy=_ENTRIES_POLICY)


def _format_spec(entries: Mapping[str, str], key: str, raw_prefix: str) -> NifIvaFormatSpec:
    """Read the anchored pattern, description and matching example one format declares under ``key``."""
    if required_mapping_entry(entries, f"{key}value", subject=_ENTRY_SUBJECT) != raw_prefix:
        raise RegistryValidationError(f"NIF-IVA prefix {raw_prefix!r} declares a mismatched value")
    pattern = required_mapping_entry(entries, f"{key}pattern", subject=_ENTRY_SUBJECT)
    if not pattern.startswith("^") or not pattern.endswith("$"):
        raise RegistryValidationError(f"NIF-IVA prefix {raw_prefix!r} pattern must be anchored")
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        raise RegistryValidationError(f"NIF-IVA prefix {raw_prefix!r} pattern is invalid") from exc
    example = required_mapping_entry(entries, f"{key}example", subject=_ENTRY_SUBJECT)
    if compiled.fullmatch(example) is None:
        raise RegistryValidationError(f"NIF-IVA prefix {raw_prefix!r} example does not match its pattern")
    return NifIvaFormatSpec(
        prefix=NifIvaPrefix.from_registry(raw_prefix),
        country_name=required_mapping_entry(entries, f"{key}country_name", subject=_ENTRY_SUBJECT),
        pattern=compiled,
        description=required_mapping_entry(entries, f"{key}description", subject=_ENTRY_SUBJECT),
        example=example,
    )


def _definition(entries: Mapping[str, str], raw_prefix: str) -> NifIvaDefinition:
    key = f"{_PREFIX}{raw_prefix}."
    spec = _format_spec(entries, key, raw_prefix)
    iso_country = required_mapping_entry(entries, f"{key}iso_country", subject=_ENTRY_SUBJECT).upper()
    iso_aliases = tuple(
        alias.upper() for alias in unique_mapping_tokens(entries, f"{key}iso_aliases", subject=_ENTRY_SUBJECT)
    )
    if iso_country not in iso_aliases:
        raise RegistryValidationError(f"NIF-IVA prefix {raw_prefix!r} omits its canonical ISO country")
    return NifIvaDefinition(prefix=spec.prefix, iso_country=iso_country, iso_aliases=iso_aliases, spec=spec)


def _non_union_oss(entries: Mapping[str, str], prefixes: frozenset[NifIvaPrefix]) -> NifIvaFormatSpec:
    raw_prefix = required_mapping_entry(entries, f"{_NON_UNION_OSS}value", subject=_ENTRY_SUBJECT)
    spec = _format_spec(entries, _NON_UNION_OSS, raw_prefix)
    if spec.prefix in prefixes:
        raise RegistryValidationError("the OSS non-Union identifier prefix must not be a country's NIF-IVA prefix")
    return spec


def _catalogue(entries: Mapping[str, str]) -> NifIvaCatalogue:
    definitions = tuple(
        _definition(entries, raw_prefix)
        for raw_prefix in unique_mapping_tokens(entries, _ORDER_KEY, subject=_ENTRY_SUBJECT)
    )
    prefixes = [item.prefix for item in definitions]
    if len(prefixes) != len(set(prefixes)):
        raise RegistryValidationError("NIF-IVA catalogue contains duplicate prefixes")
    countries = [country for item in definitions for country in item.iso_aliases]
    if len(countries) != len(set(countries)):
        raise RegistryValidationError("NIF-IVA catalogue contains duplicate country aliases")
    if "ES" in countries:
        raise RegistryValidationError("Spain must remain absent from the NIF-IVA structural catalogue")
    return NifIvaCatalogue(definitions=definitions, non_union_oss=_non_union_oss(entries, frozenset(prefixes)))


def resolve_nif_iva_catalogue(
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> NifIvaCatalogue:
    """Resolve the selected NIF-IVA country/format fact."""
    return _scoped_catalogue(require_governed_fact_authority(authority, subject=_ENTRY_SUBJECT), effective_date)


# Every printed tax identifier an invoice decode reads asks for this catalogue; built once per
# generation and date rather than once per identifier.
@cache_for_authority(maxsize=512)
def _scoped_catalogue(authority: GovernedFactSource, effective_date: date | None) -> NifIvaCatalogue:
    return _catalogue(_ENTRIES_FACT.resolve_scoped_entries(effective_date=effective_date, authority=authority))


def nif_iva_format_for_country(iso_country: str, *, authority: GovernedFactSource) -> NifIvaFormatSpec | None:
    """Return the published structural format for a country, when declared."""
    return resolve_nif_iva_catalogue(authority=authority).format_for_country(iso_country)


__all__ = [
    "NifIvaCatalogue",
    "NifIvaDefinition",
    "nif_iva_format_for_country",
    "resolve_nif_iva_catalogue",
]
