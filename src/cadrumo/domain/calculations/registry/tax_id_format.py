"""Authority adapters for the pure Spanish tax-identifier validation kernel."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Annotated, Final

from pydantic import AfterValidator

from ....core.errors.hierarchy import CoreValidationError, pydantic_validation_boundary
from ....core.identity.documents import TAX_ID_FORMAT_CONTEXT, SpanishTaxIdFormat
from ....core.identity.tax_id import validate_spanish_tax_id
from ....core.time.clock import today_madrid
from .facts.payloads import GovernedFactFamily, MappingFactPayload
from .facts.resolution import MappingFactQuery, ResolvedGovernedFact, ResolvedMappingFact
from .facts.schema import GovernedFactCatalogue
from .form_codes import form_codes_in_scope
from .governed_fact_boundary import require_explicit_authority
from .governed_fact_editions import answer_per_edition
from .governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from .schema_base import DateAxis

TAX_ID_FORMAT_FACT_ID: Final = "spanish-tax-identifier-format"


def _runtime_object(value: object) -> object:
    """Capture declarations before applying the runtime shape guard."""
    return value


def _declarations_from_payload(payload: MappingFactPayload) -> dict[str, str]:
    declarations: dict[str, str] = {}
    for entry in payload.entries:
        key = entry.key
        value = entry.value
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} declarations must all be strings")
        declarations[key] = value
    return declarations


def _require_tax_id_declarations(declarations: Mapping[str, str]) -> str:
    """Validate the complete declared key set and return the N.I.E. leaders."""
    if any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in ((_runtime_object(key), _runtime_object(value)) for key, value in declarations.items())
    ):
        raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} declarations must all be strings")
    required = {
        "tax_id.width",
        "tax_id.country_prefix",
        "tax_id.country_prefixed_width",
        "tax_id.country_prefix_strip_width",
        "tax_id.leaders.prefixed_nif",
        "tax_id.leaders.nie",
        "tax_id.leaders.cif",
        "tax_id.check.nif_letters",
        "tax_id.check.nif_modulus",
        "tax_id.check.cif_digit_only_kinds",
        "tax_id.check.cif_letter_only_kinds",
        "tax_id.check.cif_letter_table",
    }
    nie_leaders = declarations.get("tax_id.leaders.nie")
    if not isinstance(nie_leaders, str):
        raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} declarations must all be strings")
    expected = required | {f"tax_id.check.nie_prefix.{leader}" for leader in nie_leaders}
    missing = sorted(expected - declarations.keys())
    if missing:
        raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} is missing declarations: {missing!r}")
    unknown = sorted(declarations.keys() - expected)
    if unknown:
        raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} has unknown declarations: {unknown!r}")
    return nie_leaders


def _tax_id_widths(declarations: Mapping[str, str]) -> tuple[int, int, int]:
    try:
        width = int(declarations["tax_id.width"])
        prefixed_width = int(declarations["tax_id.country_prefixed_width"])
        strip_width = int(declarations["tax_id.country_prefix_strip_width"])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} width declarations must be decimal integers") from exc
    return width, prefixed_width, strip_width


def _nif_check_modulus(declarations: Mapping[str, str]) -> int:
    try:
        return int(declarations["tax_id.check.nif_modulus"])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} NIF check modulus must be a decimal integer") from exc


def _nie_prefix_substitutions(declarations: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    prefix = "tax_id.check.nie_prefix."
    return tuple(
        sorted((key.removeprefix(prefix), value) for key, value in declarations.items() if key.startswith(prefix))
    )


def tax_id_format_from_declarations(declarations: Mapping[str, str]) -> SpanishTaxIdFormat:
    """Build the typed format from a complete fact mapping, without defaults."""
    _require_tax_id_declarations(declarations)
    width, prefixed_width, strip_width = _tax_id_widths(declarations)
    return SpanishTaxIdFormat(
        width=width,
        country_prefix=declarations["tax_id.country_prefix"],
        country_prefixed_width=prefixed_width,
        country_prefix_strip_width=strip_width,
        prefixed_nif_leaders=declarations["tax_id.leaders.prefixed_nif"],
        nie_leaders=declarations["tax_id.leaders.nie"],
        cif_leaders=declarations["tax_id.leaders.cif"],
        nif_letters=declarations["tax_id.check.nif_letters"],
        nif_check_modulus=_nif_check_modulus(declarations),
        nie_prefix_substitutions=_nie_prefix_substitutions(declarations),
        cif_digit_only_kinds=declarations["tax_id.check.cif_digit_only_kinds"],
        cif_letter_only_kinds=declarations["tax_id.check.cif_letter_only_kinds"],
        cif_letter_table=declarations["tax_id.check.cif_letter_table"],
    )


def _format_from_resolved(resolved: ResolvedGovernedFact) -> SpanishTaxIdFormat:
    if not isinstance(resolved, ResolvedMappingFact):
        raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} did not resolve as a mapping")
    return tax_id_format_from_declarations(_declarations_from_payload(resolved.payload))


def tax_id_format_from_catalogue(catalogue: GovernedFactCatalogue) -> SpanishTaxIdFormat:
    """Derive one temporally invariant bootstrap format from a catalogue."""
    fact = catalogue.facts.get(TAX_ID_FORMAT_FACT_ID)
    if fact is None or fact.family is not GovernedFactFamily.MAPPING:
        raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} is missing or is not a mapping")
    formats: set[SpanishTaxIdFormat] = set()
    for variant in fact.variants:
        if not isinstance(variant.payload, MappingFactPayload):
            raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} contains a non-mapping variant")
        declarations = _declarations_from_payload(variant.payload)
        formats.add(tax_id_format_from_declarations(declarations))
    if len(formats) != 1:
        raise ValueError(f"{TAX_ID_FORMAT_FACT_ID} must declare one invariant bootstrap format")
    return formats.pop()


def tax_id_format(authority: GovernedFactSource, *, effective_date: date) -> SpanishTaxIdFormat:
    """Resolve the format from one explicitly supplied established authority."""
    # Asked for every printed identifier; the format changes only with the fact's edition.
    return answer_per_edition((TAX_ID_FORMAT_FACT_ID,), _format_on, effective_date=effective_date, authority=authority)


def _format_on(*, effective_date: date, authority: GovernedFactSource) -> SpanishTaxIdFormat:
    return _format_from_resolved(
        authority.resolve_governed_fact(
            MappingFactQuery(
                fact_id=TAX_ID_FORMAT_FACT_ID, date_axis=DateAxis.FILING_PERIOD, effective_date=effective_date
            )
        )
    )


def tax_id_format_value(
    key: str,
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> str:
    """Resolve one declaration through the established runtime authority."""
    selected_authority = require_governed_fact_authority(authority, subject="Spanish tax-ID format")
    resolved = tax_id_format(selected_authority, effective_date=effective_date or today_madrid())
    values = {
        "tax_id.width": str(resolved.width),
        "tax_id.country_prefix": resolved.country_prefix,
        "tax_id.country_prefixed_width": str(resolved.country_prefixed_width),
        "tax_id.country_prefix_strip_width": str(resolved.country_prefix_strip_width),
        "tax_id.leaders.prefixed_nif": resolved.prefixed_nif_leaders,
        "tax_id.leaders.nie": resolved.nie_leaders,
        "tax_id.leaders.cif": resolved.cif_leaders,
        "tax_id.check.nif_letters": resolved.nif_letters,
        "tax_id.check.cif_digit_only_kinds": resolved.cif_digit_only_kinds,
        "tax_id.check.cif_letter_only_kinds": resolved.cif_letter_only_kinds,
        "tax_id.check.cif_letter_table": resolved.cif_letter_table,
        **{f"tax_id.check.nie_prefix.{leader}": value for leader, value in resolved.nie_prefix_substitutions},
    }
    try:
        return values[key]
    except KeyError as exc:
        raise ValueError(f"Spanish tax-ID format declaration is missing: {key}") from exc


def runtime_tax_id_format(
    *,
    effective_date: date | None = None,
    authority: GovernedFactSource,
) -> SpanishTaxIdFormat:
    """Resolve the format from the caller's explicit authority."""
    selected_authority = require_explicit_authority(authority, subject="Spanish tax-ID format")
    return tax_id_format(selected_authority, effective_date=effective_date or today_madrid())


def spanish_tax_id_width_in_scope() -> int | None:
    """Return the declared identifier width for a model validator, or ``None`` outside every scope.

    Only a validator may use this reader; see :func:`.form_codes.form_codes_in_scope`.
    """
    codes = form_codes_in_scope(TAX_ID_FORMAT_FACT_ID)
    return None if codes is None else codes.integer("tax_id.width")


def require_spanish_tax_id_width(value: str | None) -> str | None:
    """Return ``value`` unless the scope's format fact declares another identifier width."""
    width = spanish_tax_id_width_in_scope()
    if value is not None and width is not None and len(value) != width:
        raise CoreValidationError(f"a Spanish tax identifier has {width} characters")
    return value


@pydantic_validation_boundary
def _validate_subject_tax_id(value: str) -> str:
    """Validate an ordinary runtime subject against the established artifact."""
    authority = require_governed_fact_authority(None, subject="subject tax ID")
    return validate_spanish_tax_id(value, runtime_tax_id_format(authority=authority))


type SubjectTaxId = Annotated[str, AfterValidator(_validate_subject_tax_id)]
"""Canonical Spanish NIF/NIE/CIF validated by the established runtime authority."""


__all__ = [
    "TAX_ID_FORMAT_CONTEXT",
    "TAX_ID_FORMAT_FACT_ID",
    "SubjectTaxId",
    "runtime_tax_id_format",
    "tax_id_format",
    "tax_id_format_from_catalogue",
    "tax_id_format_from_declarations",
    "tax_id_format_value",
]
