"""What the ledger classification job operations need from outside the application.

A job is stored through one profile's repository, its movements are read from
that profile's transaction catalogue, and the lane it is bound to is the one the
agent service resolves for the reading role. The outer composition root binds
each to the exact profile and pinned authority of the operation that asks.

The lane is resolved through the same model-run lookup the ledger's
classification review dispatches with, so a job is bound to the model a review
would read with, naming the classification task kind. The agent service owns
which lane, model and effort that is: a setting the person makes for the
classification task kind answers the lookup, else the model documents are read
with does, and Cadrumo names no model of its own.

A run reads each movement through the same classification reader the review
asks.

An apply writes each accepted proposal through the ledger's own action ports,
the ones the reviewed classification writes through.

Core types: :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from datetime import date

    from cadrumo_client.contracts.model_runs import ModelRunLane, ModelRunTaskKind

    from ...core.config import Settings
    from ...core.model_roles import ModelRole
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.transactions.models import TransactionCatalogue
    from .action_ports import LedgerActionPortsFactory
    from .classification_job_repository import ClassificationJobRepository
    from .llm_classification_ports import LLMClassificationPorts
    from .protocols import TransactionCatalogueCoCommitWriterProtocol

__all__ = [
    "ClassificationJobApplyPorts",
    "ClassificationJobEnqueuePorts",
    "ClassificationJobMovementReader",
    "ClassificationJobMovementSource",
    "ClassificationJobReader",
    "ClassificationJobReaderFactory",
    "ClassificationJobRepositoryFactory",
    "ClassificationJobRunPorts",
    "ClassificationLaneResolver",
]


class ClassificationJobRepositoryFactory(Protocol):
    """Construct the classification job repository of one profile bucket."""

    def __call__(self, *, bucket_id: str) -> ClassificationJobRepository:
        """Return the encrypted repository bound to ``bucket_id``."""
        ...


class ClassificationJobMovementReader(Protocol):
    """The two bounded reads a job's scope can name: a filing-date window or a set of movements."""

    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the movements filed in ``[start, end]`` inclusive."""
        ...

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the addressed movements; an identifier the profile does not hold is omitted."""
        ...


class ClassificationJobMovementSource(Protocol):
    """Bind the movement reads of the profile a job is enqueued for."""

    def __call__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> ClassificationJobMovementReader:
        """Return the profile's movement reads under the operation's pinned authority."""
        ...


class ClassificationLaneResolver(Protocol):
    """Resolve the lane the agent service would read with for ``role`` doing ``task_kind``.

    A refused lookup is raised as the ledger's typed reader refusal: no picked
    model, a model not installed, an unreachable service, each with the verdict
    the service gave. Nothing is sent to a model.
    """

    async def __call__(self, role: ModelRole, *, task_kind: ModelRunTaskKind) -> ModelRunLane:
        """Return the lane the person set for ``task_kind``, else the one ``role`` reads with, or raise its refusal."""
        ...


@dataclass(frozen=True, slots=True)
class ClassificationJobEnqueuePorts:
    """The repository, movement reads and lane lookup an enqueue reads and writes."""

    jobs: ClassificationJobRepositoryFactory
    movements: ClassificationJobMovementSource
    resolve_lane: ClassificationLaneResolver


@dataclass(frozen=True, slots=True)
class ClassificationJobReader:
    """The profile's movements and the classification reader one run reads them with."""

    transactions: TransactionCatalogueCoCommitWriterProtocol
    llm: LLMClassificationPorts
    settings: Settings


class ClassificationJobReaderFactory(Protocol):
    """Compose the reader a job's run reads with."""

    def __call__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> ClassificationJobReader:
        """Return the profile's classification reader."""
        ...


@dataclass(frozen=True, slots=True)
class ClassificationJobRunPorts:
    """The repository a run reads and writes the job through, the reader and the lane lookup."""

    jobs: ClassificationJobRepositoryFactory
    readers: ClassificationJobReaderFactory
    resolve_lane: ClassificationLaneResolver


@dataclass(frozen=True, slots=True)
class ClassificationJobApplyPorts:
    """The repository an apply reads and marks the job through, and the ledger it writes accepted proposals to."""

    jobs: ClassificationJobRepositoryFactory
    ledger: LedgerActionPortsFactory
