"""A statement that a period's records hold nothing, which records of that period contradict.

A family such as the statement that a quarter had no deductible expenses says
the records a figure adds up hold none for the period. While the calculation
holds a record of the period that the figure's own source could not place (a
received invoice no movement names, a movement it cannot date or classify),
the records do hold something (the source issues of the current
:class:`CalculationRevision`), so the statement would contradict them. The
edit refuses it, its check names those records, and the form, mirroring the
same rule, does not offer it and says why: the filer places the records
instead, and the figure comes from them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from ...core.aggregation import BindingSourceKind
from ...core.i18n.render import tr
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.schema import BindingDefinition
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.calculation_revision_sources import CalculationNoteSentence

_RECORD_REF_PREFIXES: Final = ("invoice:", "transaction:")
"""The source references of a note about one record of the period: a received invoice or a ledger movement."""

_INVOICE_SENTENCES: Final = frozenset(
    {
        CalculationNoteSentence.RECEIVED_INVOICE_LEFT_OUT,
        CalculationNoteSentence.RECEIVED_INVOICE_PART_LEFT_OUT,
        CalculationNoteSentence.RECEIVED_INVOICE_NO_MOVEMENT,
        CalculationNoteSentence.RECEIVED_INVOICE_PART_COVERED,
    }
)
_INVOICE_LOCALE_KEY: Final = "application.modelo.work_form.carry_attestation.withheld.invoice"
#: The count of the other records named, by whether it is one.
_OTHERS_LOCALE_KEYS: Final[Mapping[bool, str]] = MappingProxyType(
    {
        True: "application.modelo.work_form.carry_attestation.withheld.movements.one",
        False: "application.modelo.work_form.carry_attestation.withheld.movements.other",
    }
)
RECORDS_CONTRADICT_ABSENCE: Final = "records_contradict_absence"
"""The refusal and check finding of such a statement; the finding's message arguments name the records."""
#: The most invoices a check's finding names one by one; any further ones are counted with the other records.
MAX_NAMED_INVOICES: Final = 15


@dataclass(frozen=True, slots=True)
class ContradictingRecords:
    """The records of the period a statement of none would contradict: invoices by number, the rest counted."""

    invoices: tuple[str, ...] = ()
    others: int = 0

    def __bool__(self) -> bool:
        """Whether any record contradicts the statement."""
        return bool(self.invoices) or self.others > 0

    def arguments(self) -> tuple[str, ...]:
        """The finding's message arguments: the count of other records, then each invoice number."""
        named = self.invoices[:MAX_NAMED_INVOICES]
        return (str(self.others + len(self.invoices) - len(named)), *named)

    @classmethod
    def from_arguments(cls, arguments: tuple[str, ...]) -> ContradictingRecords:
        """The records a finding's message arguments name, as :meth:`arguments` wrote them."""
        if not arguments or not arguments[0].isdigit():
            return cls()
        return cls(invoices=arguments[1:], others=int(arguments[0]))


def records_none_binding_sources(bindings: Iterable[BindingDefinition]) -> Mapping[BindingId, BindingSourceKind]:
    """The source of each binding whose statement says the records it adds up hold nothing for the period."""
    return MappingProxyType(
        {
            binding.id: binding.provider.kind
            for binding in bindings
            if binding.absence_attestation is not None and binding.absence_attestation.records_none
        }
    )


def contradicting_records(source: BindingSourceKind | None, head: CalculationRevision | None) -> ContradictingRecords:
    """The records of the period the current calculation could not place for a figure drawn from ``source``.

    ``source`` is ``None`` for a binding whose statement is not that its records hold nothing, which nothing
    contradicts this way. ``head`` is the current :class:`CalculationRevision`, whose source issues name the
    records; with none, nothing contradicts the statement.
    """
    if source is None or head is None:
        return ContradictingRecords()
    invoices: dict[str, None] = {}
    others: set[str] = set()
    for issue in head.source_issues:
        ref = issue.source_ref
        if issue.binding_source != source or ref is None or not ref.startswith(_RECORD_REF_PREFIXES):
            continue
        fact = issue.fact
        number = None if fact is None or fact.sentence not in _INVOICE_SENTENCES else dict(fact.values).get("invoice")
        if number is None:
            others.add(ref)
        else:
            invoices[number] = None
    return ContradictingRecords(invoices=tuple(invoices), others=len(others))


def contradicting_records_words(records: ContradictingRecords, locale: str) -> str:
    """The records named in the filer's language: each invoice by its number, then how many others."""
    named = [tr(_INVOICE_LOCALE_KEY, number=number, locale=locale) for number in records.invoices]
    if records.others:
        named.append(tr(_OTHERS_LOCALE_KEYS[records.others == 1], count=records.others, locale=locale))
    return ", ".join(named)


__all__ = [
    "MAX_NAMED_INVOICES",
    "RECORDS_CONTRADICT_ABSENCE",
    "ContradictingRecords",
    "contradicting_records",
    "contradicting_records_words",
    "records_none_binding_sources",
]
