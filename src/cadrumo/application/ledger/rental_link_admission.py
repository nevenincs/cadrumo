"""Admitting the lease or property a ledger row names against the rows the profile holds.

A ledger row names a rental row of the profile by its stable row key. The ledger
and the profile are separate stores, so nothing but this check stops a row from
naming a lease or a property that was never stored, and the profile's removal
guard (which counts the rows naming the row it removes through
:func:`rental_ledger_references`, by keyed lookup) is what stops a stored one
from being removed while a row names it. The rows naming a rental row are read
by key as a :class:`TransactionCatalogue`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Final, Protocol

from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.contribuyente.inmueble_facts import ARRENDAMIENTO_SECTION, INMUEBLE_SECTION
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.ledger_links import LedgerLinkSubject
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..user_profile.rental_records import (
    RentalLedgerReferenceReader,
    RentalLedgerReferences,
    canonical_rental_ref,
    rental_row_keys,
)

if TYPE_CHECKING:  # pragma: no cover — import-cycle guard
    from ..user_profile.record_groups import LedgerRowsLoader

_LEASE_UNKNOWN_LOCALE_KEY: Final = "errors.transaction.rental_lease_unknown"
_PROPERTY_UNKNOWN_LOCALE_KEY: Final = "errors.transaction.rental_property_unknown"
LEASE_LIST_DOOR: Final = "aeat config profile arrendamiento list"
PROPERTY_LIST_DOOR: Final = "aeat config profile inmueble list"


class RentalProfileFactsLoader(Protocol):
    """Read the path-keyed facts of the one profile a ledger action is bound to."""

    def __call__(self) -> Mapping[str, str] | None:
        """Return the profile's facts, or ``None`` when the profile holds none."""
        ...


def _held_refs(section_key: str, loader: RentalProfileFactsLoader | None) -> frozenset[str]:
    facts = loader() if loader is not None else None
    if facts is None:
        return frozenset[str]()
    return frozenset(canonical_rental_ref(key) for key in rental_row_keys(section_key, facts))


def _require_held(
    ref: str,
    *,
    section_key: str,
    loader: RentalProfileFactsLoader | None,
    locale_key: str,
    door: str,
) -> None:
    if ref not in _held_refs(section_key, loader):
        raise TransactionValidationError(
            f"rental reference {ref!r} names no stored row of the profile",
            translated_message=locale_key,
            context={"ref": ref, "door": door},
        )


def verify_rental_link_references(
    *,
    arrendamiento_ref: str | None,
    inmueble_ref: str | None,
    stored_arrendamiento_ref: str | None,
    stored_inmueble_ref: str | None,
    loader: RentalProfileFactsLoader | None,
) -> None:
    """Refuse a lease or property reference the row newly names that the profile does not hold.

    A reference the stored row already carried is not asked again: removing the
    row it names is refused while any ledger row names it, so it stays held.

    Raises:
        TransactionValidationError: Naming the command that lists the profile's rows.
    """
    if arrendamiento_ref is not None and arrendamiento_ref != stored_arrendamiento_ref:
        _require_held(
            arrendamiento_ref,
            section_key=ARRENDAMIENTO_SECTION,
            loader=loader,
            locale_key=_LEASE_UNKNOWN_LOCALE_KEY,
            door=LEASE_LIST_DOOR,
        )
    if inmueble_ref is not None and inmueble_ref != stored_inmueble_ref:
        _require_held(
            inmueble_ref,
            section_key=INMUEBLE_SECTION,
            loader=loader,
            locale_key=_PROPERTY_UNKNOWN_LOCALE_KEY,
            door=PROPERTY_LIST_DOOR,
        )


class LedgerLinkReader(Protocol):
    """Find the ledger rows of one profile bucket linked to given leases, properties or positions by keyed lookup."""

    def transaction_ids_linked_to(
        self, subject: LedgerLinkSubject, refs: Sequence[str], *, operation: PinnedAuthorityOperation
    ) -> Mapping[str, tuple[str, ...]]:
        """Return, for each of ``refs``, the ids of the rows, in any lifecycle state, linked to that ``subject``."""
        ...

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the stored rows of ``transaction_ids``."""
        ...


type LedgerLinkReaderOpener = Callable[[str], LedgerLinkReader]
"""Open the ledger link read of one profile bucket."""


def rental_ledger_references(open_reader: LedgerLinkReaderOpener) -> RentalLedgerReferenceReader:
    """Bind the profile's removal guard to a keyed count of the ledger rows naming the rows it is removing."""

    def read(
        *,
        profile_id: str,
        operation: PinnedAuthorityOperation,
        leases: Collection[str] = (),
        properties: Collection[str] = (),
        positions: Collection[str] = (),
    ) -> RentalLedgerReferences:
        reader = open_reader(profile_id)

        def counts(subject: LedgerLinkSubject, refs: Collection[str]) -> dict[str, int]:
            if not refs:
                return {}
            named = reader.transaction_ids_linked_to(subject, tuple(refs), operation=operation)
            return {ref: len(ids) for ref, ids in named.items()}

        return RentalLedgerReferences(
            leases=counts(LedgerLinkSubject.LEASE, leases),
            properties=counts(LedgerLinkSubject.PROPERTY, properties),
            positions=counts(LedgerLinkSubject.POSITION, positions),
        )

    return read


def rental_ledger_rows(open_reader: LedgerLinkReaderOpener) -> LedgerRowsLoader:
    """Bind the profile's record groups to a keyed read of the ledger rows naming the leases and properties shown."""

    def read(
        profile_id: str,
        /,
        *,
        leases: Collection[str],
        properties: Collection[str],
        operation: PinnedAuthorityOperation,
    ) -> Iterable[Transaction]:
        reader = open_reader(profile_id)
        named = {
            transaction_id
            for subject, refs in ((LedgerLinkSubject.LEASE, leases), (LedgerLinkSubject.PROPERTY, properties))
            if refs
            for ids in reader.transaction_ids_linked_to(subject, tuple(refs), operation=operation).values()
            for transaction_id in ids
        }
        if not named:
            return ()
        return tuple(reader.load_by_ids(named, operation=operation).values())

    return read


__all__ = [
    "LEASE_LIST_DOOR",
    "PROPERTY_LIST_DOOR",
    "LedgerLinkReader",
    "LedgerLinkReaderOpener",
    "RentalProfileFactsLoader",
    "rental_ledger_references",
    "rental_ledger_rows",
    "verify_rental_link_references",
]
