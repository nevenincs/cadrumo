"""Domain-level repository Protocols for the modelos aggregate.

Application-layer code that persists or loads modelo work-unit catalogues,
filing records, calculation results, or verification reports depends on these
Protocols, not on the concrete adapter-backed repository classes. This keeps
the domain layer free of adapter imports while still providing typed port surfaces.

The calculation-revision, filing-record, and verification-report protocols
return :class:`CalculationRevisionCatalogue`, :class:`ModeloRecordCatalogue`,
and :class:`VerificationReportCatalogue` instances while keeping application
code independent of concrete storage adapters. The work-unit port is defined
directly in :mod:`~domain.modelos.work_unit_repository`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    # pragma: no cover - typing-only boundary DTO (lives in core, not adapters)
    from ...core.secure_object_write import SecureObjectRevisionAssertion, SecureObjectWrite, SecureObjectWriteUnit
    from ..calculations.registry.authority import PinnedAuthorityOperation
    from .calculation_revision import CalculationRevision, CalculationRevisionCatalogue
    from .filing_record import ModeloRecordCatalogue
    from .participation_index import TransactionRevisionParticipationIndex
    from .verification_report import VerificationReportCatalogue
    from .work_unit import WorkUnitCatalogue


@runtime_checkable
class CalculationRevisionCatalogueRepositoryProtocol(Protocol):
    """Narrow domain-facing repository contract for calculation revisions.

    Any object that provides ``exists``, ``load``, and ``save`` over a
    per-bucket :class:`CalculationRevisionCatalogue` satisfies this protocol.
    The concrete secure-object-backed implementation is
    :class:`CalculationRevisionCatalogueRepository`.
    """

    @property
    def bucket_id(self) -> str | None:
        """Return the profile bucket id when this repository resolved one."""
        ...

    def exists(self) -> bool:
        """Return whether a calculation-revision catalogue object has been persisted."""
        ...

    def stored_catalogue_is_known_override_free(self) -> bool:
        """Return whether the stored catalogue is already known to hold no relation override.

        ``False`` means unknown: the caller must read the catalogue to find out.
        """
        ...

    def stored_relation_override_keys(
        self, catalogue: CalculationRevisionCatalogue
    ) -> Mapping[str, frozenset[str] | None] | None:
        """Return the override keys each revision of ``catalogue`` holds as stored, decoding no revision.

        ``catalogue`` must be the one this repository's last read returned. Only
        revisions whose stored JSON holds an override appear, by stored key; a
        revision whose override member is not an object maps to ``None``.
        ``None`` means unknown: every revision must be decoded to find out.
        """
        ...

    def load(self, *, operation: PinnedAuthorityOperation) -> CalculationRevisionCatalogue:
        """Return the persisted catalogue or an empty catalogue if absent.

        Returns:
            The :class:`CalculationRevisionCatalogue` loaded from storage.

        ``operation`` pins validation to the caller's registry generation.
        """
        ...

    def load_revision(
        self, calculation_revision_id: str, *, operation: PinnedAuthorityOperation
    ) -> CalculationRevision | None:
        """Return the one stored revision under ``calculation_revision_id``, or ``None`` when none is stored.

        Only that revision is validated, refusing as reading it from
        :meth:`load` refuses; no other revision is decoded.
        """
        ...

    def load_revisioned(self, *, operation: PinnedAuthorityOperation) -> tuple[CalculationRevisionCatalogue, str]:
        """Return the catalogue together with its current persistence revision.

        Co-commit callers must carry this revision into their guarded write so
        rebuilding the singleton catalogue cannot overwrite a concurrent
        calculation revision.

        A calculation with a pinned authority passes ``operation`` through the
        revisioned read, so validation cannot lease a different generation.
        """
        ...

    def save(self, catalogue: CalculationRevisionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        """Persist ``catalogue`` as the encrypted singleton object, validated under ``operation``."""
        ...

    def to_secure_object_write_unit(
        self,
        catalogue: CalculationRevisionCatalogue,
        *,
        expected_revision_id: str | None = None,
        work_unit_update: tuple[WorkUnitCatalogue, str] | None = None,
        operation: PinnedAuthorityOperation,
    ) -> SecureObjectWriteUnit:
        """Return the writes and assertions that persist ``catalogue``, without committing them.

        A catalogue is stored across several rows: the catalogue row and the
        rendering bodies its revisions refer to. A caller composing it into
        another repository's batch carries every write and every assertion of
        the unit into that one batch.

        A supplied work unit update is validated as the parent catalogue and
        included in the unit at its expected storage revision.

        ``expected_revision_id`` is the compare-and-swap half. These
        catalogues are SINGLETON rows, so a co-commit composed from an
        unguarded read writes the whole row back and discards any entry
        another caller added in between. It is declared HERE, not only on
        the concrete repository, because a caller typed against this
        protocol could otherwise not pass it at all -- the guard existed
        and was unreachable.
        """
        ...

    def save_with_secure_object_writes(
        self,
        catalogue: CalculationRevisionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        expected_revision_id: str | None = None,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Persist ``catalogue`` plus co-emitted secure-object writes atomically, validated under ``operation``."""
        ...


@runtime_checkable
class ModeloRecordCatalogueRepositoryProtocol(Protocol):
    """Narrow domain-facing repository contract for modelo filing records.

    Any object that provides ``exists``, ``load``, and ``save`` over a
    per-bucket :class:`ModeloRecordCatalogue` satisfies this protocol. The
    concrete secure-object-backed implementation is
    :class:`ModeloRecordCatalogueRepository`. The loaded catalogue supports
    member-scoped ``current_for`` and ``history_for`` lookups for grupo fan-in
    filings.
    """

    @property
    def bucket_id(self) -> str | None:
        """Return the profile bucket id when this repository resolved one."""
        ...

    def exists(self) -> bool:
        """Return whether a modelo-record catalogue object has been persisted."""
        ...

    def load(self, *, operation: PinnedAuthorityOperation) -> ModeloRecordCatalogue:
        """Return the persisted :class:`ModeloRecordCatalogue` or an empty catalogue if absent.

        ``operation`` pins validation to the caller's registry generation.
        """
        ...

    def load_revisioned(self, *, operation: PinnedAuthorityOperation) -> tuple[ModeloRecordCatalogue, str]:
        """Return the catalogue and secure-object revision for guarded co-commit, validated under ``operation``."""
        ...

    def save(self, catalogue: ModeloRecordCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        """Persist ``catalogue`` as the encrypted singleton object, validated under ``operation``."""
        ...

    def mutate(
        self,
        mutation: Callable[[ModeloRecordCatalogue], ModeloRecordCatalogue],
        *,
        operation: PinnedAuthorityOperation,
    ) -> ModeloRecordCatalogue:
        """Apply ``mutation`` to the stored catalogue as one revision-guarded unit of work.

        On the port because the application needs it: the catalogue is a
        singleton row, so stamping one record rewrites every other, and doing
        that through ``save`` discards whatever a concurrent caller wrote.
        """
        ...

    def to_secure_object_write(
        self,
        catalogue: ModeloRecordCatalogue,
        *,
        expected_revision_id: str | None = None,
        operation: PinnedAuthorityOperation,
    ) -> SecureObjectWrite:
        """Return the :class:`SecureObjectWrite` for ``catalogue`` without committing it.

        ``expected_revision_id`` is the compare-and-swap half. These
        catalogues are SINGLETON rows, so a co-commit composed from an
        unguarded read writes the whole row back and discards any entry
        another caller added in between. It is declared HERE, not only on
        the concrete repository, because a caller typed against this
        protocol could otherwise not pass it at all -- the guard existed
        and was unreachable.
        """
        ...

    def save_with_secure_object_writes(
        self,
        catalogue: ModeloRecordCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        expected_revision_id: str | None = None,
        assertions: tuple[SecureObjectRevisionAssertion, ...] = (),
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Persist ``catalogue`` plus co-emitted secure-object writes atomically.

        ``assertions`` are the source revisions a co-emitted write unit
        requires; the batch commits only while each still holds.
        """
        ...


@runtime_checkable
class VerificationReportCatalogueRepositoryProtocol(Protocol):
    """Narrow domain-facing repository contract for verification reports.

    The revisioned read and guarded write pin an approved report while a
    filing commits other encrypted catalogues. The concrete implementation is
    :class:`VerificationReportCatalogueRepository`.
    """

    @property
    def bucket_id(self) -> str | None:
        """Return the profile bucket id when this repository resolved one."""
        ...

    def exists(self) -> bool:
        """Return whether a verification-report catalogue object has been persisted."""
        ...

    def load(self, *, operation: PinnedAuthorityOperation | None = None) -> VerificationReportCatalogue:
        """Return the persisted catalogue or an empty catalogue if absent.

        Returns:
            The :class:`VerificationReportCatalogue` loaded from storage.
        """
        ...

    def load_revisioned(
        self, *, operation: PinnedAuthorityOperation | None = None
    ) -> tuple[VerificationReportCatalogue, str]:
        """Return the validated catalogue and revision for a guarded co-commit."""
        ...

    def to_secure_object_write(
        self,
        catalogue: VerificationReportCatalogue,
        *,
        expected_revision_id: str,
        operation: PinnedAuthorityOperation | None = None,
    ) -> SecureObjectWrite:
        """Guard the approved report snapshot in the filing transaction."""
        ...

    def save(
        self, catalogue: VerificationReportCatalogue, *, operation: PinnedAuthorityOperation | None = None
    ) -> None:
        """Persist ``catalogue`` as the encrypted singleton object."""
        ...


@runtime_checkable
class TransactionParticipationIndexRepositoryProtocol(Protocol):
    """Narrow domain-facing repository contract for the participation index.

    The participation index is a per-transaction, derived-and-rebuildable
    read-side cache mapping a ledger transaction to the calculation revisions
    it participates in. Unlike the singleton catalogue repositories, its objects
    are keyed by ``transaction_id``. Any object that provides ``exists``,
    ``load``, and ``save`` over a
    :class:`TransactionRevisionParticipationIndex` satisfies this protocol; the
    concrete secure-object-backed implementation is
    :class:`TransactionParticipationIndexRepository`. Lifecycle correctness never
    depends on this cache's freshness — it is rebuilt from the revision
    catalogue — so the port is a navigation/read seam, not a source of truth.
    """

    @property
    def bucket_id(self) -> str | None:
        """Return the profile bucket id when this repository resolved one."""
        ...

    def exists(self, transaction_id: str) -> bool:
        """Return whether a participation-index object exists for ``transaction_id``."""
        ...

    def load(self, transaction_id: str) -> TransactionRevisionParticipationIndex:
        """Return the persisted index for ``transaction_id`` or an empty index if absent."""
        ...

    def save(self, index: TransactionRevisionParticipationIndex) -> None:
        """Persist ``index`` as the encrypted per-transaction object."""
        ...

    def to_secure_object_write(self, index: TransactionRevisionParticipationIndex) -> SecureObjectWrite:
        """Return the secure-object upsert for ``index`` without committing it."""
        ...


__all__ = [
    "CalculationRevisionCatalogueRepositoryProtocol",
    "ModeloRecordCatalogueRepositoryProtocol",
    "TransactionParticipationIndexRepositoryProtocol",
    "VerificationReportCatalogueRepositoryProtocol",
]
