"""The persistence ports the provider-settings and local model list services read and write through.

The application owns these contracts; the encrypted secure-object adapters
implement them for one exact admitted profile. Each port speaks in typed values
rather than storage exceptions, so a locked profile, a revision conflict and an
unreadable record each reach the service as a value it must handle, and none of
them can read as an absent record.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel

from cadrumo.core.hex import Hex64Str
from cadrumo.core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from cadrumo_client.contracts.deadline_budget import TimeoutDeadline
from cadrumo_client.contracts.model_runs import ModelRunMediaKind

from ..domain.catalog import BackgroundOption, EffortLevel, LaneId, LiveCatalogModel, ProviderCatalog
from ..domain.record import LocalModelListRecord, ProviderSettingsRecord


class StoredProviderRecord(BaseModel):
    """A present record that decrypted and validated, with its row revision."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    record: ProviderSettingsRecord
    revision: Hex64Str


class AbsentProviderRecord(BaseModel):
    """No record is stored for the provider: both axes are unset."""

    model_config = STRICT_FROZEN_CONFIG

    provider: LaneId


class UnreadableProviderRecord(BaseModel):
    """A record is stored but cannot be decrypted or validated.

    It fails closed: it is never treated as absent, and only a guarded reset
    may remove it.
    """

    model_config = STRICT_FROZEN_CONFIG

    provider: LaneId
    revision: Hex64Str | None


type ProviderRecordRead = StoredProviderRecord | AbsentProviderRecord | UnreadableProviderRecord


class StoredLocalModelList(BaseModel):
    """The local model list record decrypted and validated, with its row revision."""

    model_config = STRICT_FROZEN_CONFIG

    record: LocalModelListRecord
    revision: Hex64Str


class AbsentLocalModelList(BaseModel):
    """No model list record is stored: the person added no model by name."""

    model_config = STRICT_FROZEN_CONFIG


class UnreadableLocalModelList(BaseModel):
    """A model list record is stored but cannot be decrypted or validated.

    It fails closed: no model reads as listed or as unlisted, and only a
    guarded reset may remove it. It always carries the revision that reset is
    guarded by: every record in the list's capability was written through the
    secure-object funnel, which stamps a revision on each write.
    """

    model_config = STRICT_FROZEN_CONFIG

    revision: Hex64Str


type LocalModelListRead = StoredLocalModelList | AbsentLocalModelList | UnreadableLocalModelList


class StoreRefusalCode(StrEnum):
    """Why the store could not serve a read or a write."""

    NOT_SIGNED_IN = "not_signed_in"
    PROFILE_LOCKED = "profile_locked"
    REVISION_CONFLICT = "revision_conflict"
    UNKNOWN = "unknown"


class StoreRefusal(BaseModel):
    """A typed store refusal carrying no storage detail."""

    model_config = STRICT_FROZEN_CONFIG

    code: StoreRefusalCode


class StoreGenerations(BaseModel):
    """The current sign-in and provider-settings generations; neither is secret.

    ``sign_in`` changes with every sign-in of the profile; ``provider_settings``
    changes with every committed provider-settings write or deletion.
    """

    model_config = STRICT_FROZEN_CONFIG

    sign_in: Hex64Str
    provider_settings: Hex64Str


class ProviderCatalogUnavailableReason(StrEnum):
    """Why cadrumo-agent could not report its providers."""

    AGENT_NOT_FOUND = "agent_not_found"
    AGENT_FAILED = "agent_failed"
    CATALOG_MALFORMED = "catalog_malformed"


class ProviderCatalogUnavailableError(Exception):
    """cadrumo-agent did not report a usable provider catalog; carries only a closed reason."""

    def __init__(self, reason: ProviderCatalogUnavailableReason) -> None:
        """Keep the closed reason."""
        super().__init__(reason.value)
        self.reason = reason


class ProviderCatalogSource(Protocol):
    """Where the provider catalog comes from: cadrumo-agent, at run time.

    There is no stored copy to fall back on. An agent that cannot report its
    providers makes provider settings unavailable.
    """

    def catalog(self, *, deadline: TimeoutDeadline | None = None) -> ProviderCatalog:
        """Return the catalog the agent reports.

        Raises:
            ProviderCatalogUnavailableError: When the agent cannot be run or its
                document is refused.
        """
        ...


class LiveLaneBackground(BaseModel):
    """What the running agent's live catalogue says a background run on one lane takes."""

    model_config = STRICT_FROZEN_CONFIG

    accepted_media: tuple[ModelRunMediaKind, ...] | None
    """The attachment families the lane takes; ``None`` when the catalogue does not say."""
    options: tuple[BackgroundOption, ...]
    """The run options the lane honours; empty when it honours none or does not say."""
    model_efforts: dict[str, tuple[EffortLevel, ...]]
    """The effort levels each of the lane's live models offers, by model value; a model that states none is absent."""


class LiveCatalogModels(Protocol):
    """The models the running agent's live catalogue lists for one lane, and what its background runs take.

    The live catalogue adds what the declared one cannot know, such as the
    models installed on a local server. It exists only while an agent runs.
    """

    def snapshot(self) -> LiveCatalogModels:
        """Return a view that answers every question from one read of the live catalogue, made when first asked.

        A lookup or a run takes one snapshot, so its entries, media and
        options come from the same document. A snapshot is never kept past the
        lookup or run that took it.
        """
        ...

    def lane_background(self, provider: str, transport: str) -> LiveLaneBackground | None:
        """Return what a background run on the lane takes; ``None`` when no live catalogue says."""
        ...

    def lane_models(self, provider: str, transport: str) -> tuple[LiveCatalogModel, ...] | None:
        """Return the lane's live entries, empty when the lane lists none.

        ``None`` means there is no live catalogue to read: no agent is running,
        or the one running did not answer with a document that validates.
        """
        ...

    def lane_recommended(self, provider: str, transport: str) -> dict[str, str] | None:
        """Return the models the live catalogue recommends on the lane, by capability, each one of its live entries.

        The running agent may recommend what its declaration cannot: a local
        engine's lane, whose models its server presents at run time, declares
        none. ``None`` means no live catalogue states the lane's
        recommendation: no agent is running, the document does not validate,
        or it lists no such lane.
        """
        ...


class ProviderSettingsStore(Protocol):
    """Encrypted per-profile provider-settings records for one admitted profile."""

    def read(
        self, provider_ids: tuple[str, ...], *, deadline: TimeoutDeadline | None = None
    ) -> tuple[ProviderRecordRead, ...] | StoreRefusal:
        """Return one read per requested provider, in request order, or a refusal."""
        ...

    def write(self, record: ProviderSettingsRecord, *, expected_revision: str) -> StoreRefusal | None:
        """Commit ``record`` only if the stored revision still equals ``expected_revision``."""
        ...

    def delete(self, provider_id: str, *, expected_revision: str) -> StoreRefusal | None:
        """Remove the provider's record only if its revision still equals ``expected_revision``."""
        ...

    def observe_generations(self, *, deadline: TimeoutDeadline | None = None) -> StoreGenerations | None:
        """Return the current generations, or ``None`` when the profile is not usable.

        Never extends the session's idle time, so a background observer cannot
        keep a sign-in alive.
        """
        ...


class LocalModelListStore(Protocol):
    """The encrypted local model list record of one admitted profile.

    It is a record capability of its own, apart from the provider records, so a
    list change never moves the provider-settings generation a running agent
    tree was started under.
    """

    def read(self) -> LocalModelListRead | StoreRefusal:
        """Return the profile's model list record, absent, or unreadable, or a refusal."""
        ...

    def write(self, record: LocalModelListRecord, *, expected_revision: str) -> StoreRefusal | None:
        """Commit ``record`` only if the stored revision still equals ``expected_revision``."""
        ...

    def delete(self, *, expected_revision: str) -> StoreRefusal | None:
        """Remove the record, readable or not, only if its revision still equals ``expected_revision``."""
        ...


__all__ = [
    "AbsentLocalModelList",
    "AbsentProviderRecord",
    "LiveCatalogModels",
    "LiveLaneBackground",
    "LocalModelListRead",
    "LocalModelListStore",
    "ProviderCatalogSource",
    "ProviderCatalogUnavailableError",
    "ProviderCatalogUnavailableReason",
    "ProviderRecordRead",
    "ProviderSettingsStore",
    "StoreGenerations",
    "StoreRefusal",
    "StoreRefusalCode",
    "StoredLocalModelList",
    "StoredProviderRecord",
    "UnreadableLocalModelList",
    "UnreadableProviderRecord",
]
