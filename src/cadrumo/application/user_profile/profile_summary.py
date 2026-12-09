"""The pure, non-authenticating profile listing boundary.

This module is the whole public surface for "which profiles exist and what are
they called".  It is deliberately separate from
:mod:`cadrumo.application.user_profile.profile_repository`: that module owns the
authenticated aggregate, and reaching it pulls the transaction journal, the
password material reader, and the label-head publisher -- roughly a hundred
modules, and a per-profile custody lock, to answer a question that needs
neither.

Listing therefore never unwraps a DEK, derives a key, reads keyring or session
state, opens a password or recovery envelope, authenticates a sentinel, reads
encrypted facts, runs recovery, publishes a label head, or repairs a
projection.  Those all remain with the commands that own them.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from ...core.identity.profile import ProfileId
from ...core.identity.profile_label import ProfileLabel
from ...core.paths import effective_storage_root
from ...core.profile_discovery import ProfileSummaryOutcome
from ...core.profile_publication import ProfilePublicationKindValue
from ...core.time.utc import parse_iso_datetime
from .custody_crypto_contracts import ProfileCustodyConcurrentChangeError, ProfileCustodyRecordIntegrityError
from .custody_ports import profile_custody_port
from .custody_record_ports import ProfileCustodyCapsuleSummaryWitnessPort
from .custody_repository import ProfileCustodyTransactionRepository

_SUMMARY_MODEL_CONFIG = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class ProfileSummary(BaseModel):
    """Listing projection with no key, KDF, manifest, or recovery material.

    Every field is read from the two records one anchored observation already
    proved coherent, so building a summary costs no further filesystem work and
    cannot carry another capsule's provenance.  There is deliberately nothing
    here that implies custody health: a summary says a capsule is committed and
    what it is called, never that it can be unlocked.
    """

    model_config = _SUMMARY_MODEL_CONFIG

    profile_id: ProfileId
    label: ProfileLabel
    label_revision: int
    published_at: datetime
    publication_kind: ProfilePublicationKindValue
    publication_unconfirmed: bool = False
    """The capsule is published, but the disk has not yet confirmed its publication is durable.

    Read from the capsule adapter's own marker, not from custody: opening the
    profile fences it again and clears this.
    """
    creation_unresolved: bool = False
    """The create that published the capsule has a journal but no receipt.

    A crash between publication and the receipt leaves this.  Signing in to the
    profile finishes the create; one it cannot finish without guessing, such as
    a selection that has changed since, stays unresolved and is shown here.
    """


class ProfileSummaryInventory(BaseModel):
    """The complete result of one non-authenticating listing observation.

    A caller reads ``outcome`` before ``summaries``.  A degraded or concurrent
    observation carries no summaries at all rather than a partial set, because
    a partial listing is indistinguishable from a store that genuinely holds
    fewer profiles -- and "your profile is gone" is the one wrong answer this
    boundary must never give.
    """

    model_config = _SUMMARY_MODEL_CONFIG

    outcome: ProfileSummaryOutcome = ProfileSummaryOutcome.RECOGNIZED
    summaries: tuple[ProfileSummary, ...] = ()
    detail: str | None = None

    @property
    def recognized(self) -> bool:
        """Whether the observation produced a trustworthy complete listing."""
        return self.outcome is ProfileSummaryOutcome.RECOGNIZED


_INVENTORY_SNAPSHOT: ContextVar[dict[Path, ProfileSummaryInventory] | None] = ContextVar(
    "profile_summary_inventory_snapshot",
    default=None,
)


@contextmanager
def summary_inventory_snapshot() -> Generator[None]:
    """Let everything inside one read-only command share one listing observation.

    A single command asks which profiles exist from several layers -- the
    session gate, the active-bucket resolver, the envelope's profile label, the
    sandbox notice -- and each paid a full anchored scan. Inside this scope the
    first recognized observation of a root answers the rest. The scope is the
    whole cache: nothing survives it, because the store belongs to other
    processes too, and a command that writes profile state must not open one.
    Nested scopes share the outermost observation.
    """
    if _INVENTORY_SNAPSHOT.get() is not None:
        yield
        return
    token = _INVENTORY_SNAPSHOT.set({})
    try:
        yield
    finally:
        _INVENTORY_SNAPSHOT.reset(token)


def summary_inventory(*, root: Path | None = None) -> ProfileSummaryInventory:
    """Project every committed capsule from recognized witnesses alone.

    The adapter's single anchored scan is the entire read: an empty store costs
    one directory enumeration, and a populated one costs two bounded reads and
    three presence checks per profile.  Both failure endings are typed rather than raised, because a
    listing that cannot be trusted must still render -- saying so -- instead of
    aborting the command an operator ran to find out what they have.

    Within :func:`summary_inventory_snapshot` a recognized observation is reused
    for the same root; a degraded or concurrent one never is, so a retry inside
    the command observes the store again.
    """
    resolved_root = effective_storage_root(root)
    snapshot = _INVENTORY_SNAPSHOT.get()
    if snapshot is not None:
        observed = snapshot.get(resolved_root)
        if observed is not None:
            return observed
    inventory = observe_summary_inventory(resolved_root)
    if snapshot is not None and inventory.recognized:
        snapshot[resolved_root] = inventory
    return inventory


class ProfileListingRow(BaseModel):
    """One committed profile as a listing shows it: its label, its identity, and whether it is selected."""

    model_config = _SUMMARY_MODEL_CONFIG

    name: ProfileLabel
    bucket_id: ProfileId
    active: bool
    publication_unconfirmed: bool = False
    creation_unresolved: bool = False


class ProfileListingResult(BaseModel):
    """What a profile listing answers with: the selected profile's label and every row."""

    model_config = _SUMMARY_MODEL_CONFIG

    active_profile: ProfileLabel | None = None
    profiles: tuple[ProfileListingRow, ...] = ()


class ProfileListing(BaseModel):
    """One listing observation joined to one read of the active-profile selection."""

    model_config = _SUMMARY_MODEL_CONFIG

    inventory: ProfileSummaryInventory
    active_profile_id: str | None = None

    def result(self) -> ProfileListingResult:
        """Join the summaries to the selection and order them for display.

        The join happens here, in memory, so nothing that renders a row can
        reach storage a second time. Rows are ordered by casefolded label so a
        listing reads alphabetically, with the profile id as the tie-break so
        two profiles sharing a casefolded label keep one order between runs.
        """
        rows = tuple(
            ProfileListingRow(
                name=summary.label,
                bucket_id=summary.profile_id,
                active=summary.profile_id == self.active_profile_id,
                publication_unconfirmed=summary.publication_unconfirmed,
                creation_unresolved=summary.creation_unresolved,
            )
            for summary in sorted(self.inventory.summaries, key=lambda item: (item.label.casefold(), item.profile_id))
        )
        return ProfileListingResult(active_profile=next((row.name for row in rows if row.active), None), profiles=rows)


def selected_profile_id(*, root: Path | None = None) -> str | None:
    """Read which profile is selected: the process override, or one pointer read.

    The pointer read is of the storage root the caller names, so a caller that
    names a root never answers from another root's pointer.
    """
    from ...core.bucket_pointer import read_pointer_selection
    from ...core.config import load_settings

    override = (load_settings().cadrumo_active_profile or "").strip()
    return override or read_pointer_selection(effective_storage_root(root)).bucket_id


def profile_listing(*, root: Path | None = None) -> ProfileListing:
    """Observe the committed profiles and the selected one, each exactly once."""
    resolved_root = effective_storage_root(root)
    return ProfileListing(
        inventory=summary_inventory(root=resolved_root),
        active_profile_id=selected_profile_id(root=resolved_root),
    )


def observe_summary_inventory(root: Path) -> ProfileSummaryInventory:
    """Observe the committed profile summaries, reporting concurrent change or degradation."""
    try:
        witnesses = profile_custody_port().list_committed_capsule_summaries(root=root)
    except ProfileCustodyConcurrentChangeError as exc:
        return ProfileSummaryInventory(outcome=ProfileSummaryOutcome.CONCURRENT_CHANGE, detail=str(exc))
    except ProfileCustodyRecordIntegrityError as exc:
        return ProfileSummaryInventory(outcome=ProfileSummaryOutcome.DEGRADED, detail=str(exc))
    journals = ProfileCustodyTransactionRepository(root=root)
    return ProfileSummaryInventory(summaries=tuple(_summary_of(witness, journals) for witness in witnesses))


def require_summaries(*, root: Path | None = None) -> tuple[ProfileSummary, ...]:
    """Return the summaries, refusing rather than reporting a degraded read.

    :func:`summary_inventory` reports an unreadable store as a typed outcome
    with no rows, which is right for a surface that can show the operator why.
    A caller that only gets a sequence back cannot show anything, and an empty
    sequence there would mean "you have no profiles" -- the opposite of the
    truth, and the answer that makes someone think their data is gone. Such a
    caller uses this instead and handles the refusal.
    """
    inventory = summary_inventory(root=root)
    if not inventory.recognized:
        raise ProfileCustodyRecordIntegrityError(inventory.detail or str(inventory.outcome))
    return inventory.summaries


def _summary_of(
    witness: ProfileCustodyCapsuleSummaryWitnessPort, journals: ProfileCustodyTransactionRepository
) -> ProfileSummary:
    """Project one already-coherent witness, plus two presence checks on its create's records."""
    transaction_id = witness.commit.transaction_id
    return ProfileSummary(
        profile_id=str(witness.profile_id),
        label=witness.label.label,
        label_revision=witness.label.label_revision,
        published_at=parse_iso_datetime(witness.commit.published_at).astimezone(UTC),
        publication_kind=witness.commit.publication_kind,
        publication_unconfirmed=witness.publication_unconfirmed,
        creation_unresolved=os.path.lexists(journals.journal_path(transaction_id))
        and not os.path.lexists(journals.receipt_path(transaction_id)),
    )


__all__ = [
    "ProfileListing",
    "ProfileListingResult",
    "ProfileListingRow",
    "ProfileSummary",
    "ProfileSummaryInventory",
    "profile_listing",
    "require_summaries",
    "selected_profile_id",
    "summary_inventory",
    "summary_inventory_snapshot",
]
