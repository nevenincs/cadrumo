"""Application service for current-format profile custody transactions."""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import ValidationError

from ...core.bucket_pointer import BucketPointer
from ...core.logging import get_logger
from ...core.paths import effective_storage_root
from ...core.profile_publication import ProfilePublicationKind, ProfilePublicationKindValue
from ...core.time.clock import now as clock_utc_now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from .custody_hold import ProfileCustodyHoldAuthority
from .custody_hold_models import ProfileCustodyRetentionOverride, hold_permits_local_deletion
from .custody_ports import ProfileCustodyPort, profile_custody_port
from .custody_publication_fence import publish_create_capsule, record_create_publication_fence
from .custody_record_ports import ProfileCustodyEnvelopePort, ProfileCustodySentinelPort
from .custody_repository import (
    ProfileCustodyTransactionRepository,
    profile_custody_transaction_lock,
    sweep_released_profile_custody_locks,
)
from .custody_transactions import (
    CUSTODY_RECEIPT_SCHEMA_VERSION,
    CustodyReceiptOwner,
    CustodyReceiptOwnerValue,
    ProfileCustodyDeleteConfirmation,
    ProfileCustodyDuplicateLabelError,
    ProfileCustodyInventoryWitness,
    ProfileCustodyOwnerReceipt,
    ProfileCustodyTransactionConflictError,
    ProfileCustodyTransactionCorruptError,
    ProfileCustodyTransactionJournal,
    ProfileCustodyTransactionOperation,
    ProfileCustodyTransactionReceipt,
    ProfileCustodyTransactionRefusalError,
    ProfileCustodyTransactionState,
)
from .login_session import (
    ProfileCustodySessionOwnerEffect,
    remove_profile_session_acceleration_for_custody_delete,
    revoke_live_profile_secret_for_custody_delete,
)
from .profile_pointer import active_profile_pointer_transaction

_log = get_logger(__name__)
_NOT_UNRESOLVED = "errors.refused.refused_profile_creation_not_unresolved"


def _staged[FieldT](value: FieldT | None, *, field: str) -> FieldT:
    """Return a journal field the current transaction step requires.

    ``ProfileCustodyTransactionJournal`` declares these optional because each is
    populated at a different step of the custody transaction. Reaching a step
    without its field is a broken transaction, so it is refused rather than
    asserted: an ``assert`` is stripped under ``python -O``, which would let a
    half-populated journal drive a custody write.
    """
    if value is None:
        raise ProfileCustodyTransactionRefusalError(
            f"custody transaction reached this step without its {field}",
        )
    return value


class ProfileCustodyDisplacedSessionRetirementError(ProfileCustodyTransactionConflictError):
    """The create transaction could not void the session of the profile it displaces.

    Distinct from the generic transaction conflict for one reason that is
    operator-facing rather than structural: creation refuses on this and on a
    label or UUID collision alike, and the collision message -- the profile
    already exists -- is a false account of this one.  The operator's own
    credentials and label are fine; a prior profile's session artefact could not
    be removed, so the creation door needs a refusal that says that.

    It subclasses the conflict deliberately.  Every existing handler treats a
    create conflict as a refusal that leaves the pointer where it was, and that
    is exactly the disposition wanted here; narrowing the message must not
    narrow which handlers catch it.

    Its registry entry is declared retryable, which is a considered value rather
    than an oversight to correct: the underlying removal fails when something
    else holds the receipt open -- another reader, a backup automation, a scanner --
    which clears on its own, so a second attempt is the right advice to give.
    """


class ProfileCreationNotUnresolvedError(ProfileCustodyTransactionRefusalError):
    """The operator asked to finish a profile creation that is not unfinished.

    Finishing is offered only for a profile whose published capsule has a create
    journal and no receipt.  A settled profile, or one whose create left no
    capsule to finish, is refused permanently rather than retried.
    """


class ProfileCreationSelectionChangedError(ProfileCustodyTransactionConflictError):
    """The profile selection changed between the operator's request and finishing it.

    Finishing selects the profile from the selection the operator acted on; a
    selection another process made in between is never replaced.  Running the
    action again acts on the new selection, so the code is retryable.
    """


class ProfileCustodyTransactionService:
    """Internal physical-custody capability owned by ``ProfileCapsuleLifecycle``.

    No application caller may use this capability directly.  The lifecycle is
    the only collaboration boundary entitled to prepare, publish, recover, or
    remove a current capsule; keeping the transaction mechanics here prevents
    a second public writer from materialising beside that boundary.
    """

    def __init__(self, *, root: Path | None = None) -> None:
        """Bind physical custody storage and transaction dependencies to the configured root."""
        self._root = effective_storage_root(root)
        self._adapters: ProfileCustodyPort = profile_custody_port()
        self._repository = ProfileCustodyTransactionRepository(root=self._root)
        self._holds = ProfileCustodyHoldAuthority(root=self._root)

    def _read_pointer(self) -> BucketPointer:
        """Consume one canonical lock-scoped pointer observation."""
        with active_profile_pointer_transaction(self._root) as transaction:
            return transaction.read()

    def prepare_delete(
        self,
        *,
        profile_id: UUID,
        transaction_id: UUID | None = None,
        retention_override: ProfileCustodyRetentionOverride | None = None,
        requires_inactive_target: bool = False,
        now: datetime | None = None,
        authority_operation: PinnedAuthorityOperation,
    ) -> ProfileCustodyTransactionJournal:
        """Record all local preflight evidence before any destructive action.

        The hold assessment, exact inventory, pointer snapshot, and confirmation
        challenge are written into one journal before the deletion marker exists.
        A later executor therefore either has the complete authorization record
        or cannot begin the destructive sequence.

        ``retention_override`` is an operator authorisation to proceed past an
        asserted FILING hold -- the statutory retention floor. It is recorded
        into the journal so the executor re-validates against the same
        authorisation this preparation weighed, and it is refused outright when
        no filing hold blocks the deletion: an override answers an assessed
        block, and one carried where nothing blocks is a free pass.
        """
        transaction = transaction_id or uuid4()
        instant = (now or clock_utc_now()).astimezone(UTC)
        with profile_custody_transaction_lock(self._root, profile_id):
            self._refuse_active_target_when_required(
                profile_id=profile_id,
                requires_inactive_target=requires_inactive_target,
            )
            hold_assessment = self._holds.assess(profile_id, now=instant, operation=authority_operation)
            if retention_override is not None and not hold_assessment.filing_hold:
                raise ProfileCustodyTransactionRefusalError(
                    "retention override presented where no filing hold blocks deletion"
                )
            if not hold_permits_local_deletion(hold_assessment, retention_override=retention_override):
                raise ProfileCustodyTransactionRefusalError("a legal or filing hold blocks local profile deletion")
            inventory = self._adapters.inventory_committed(profile_id, root=self._root)
            journal = ProfileCustodyTransactionJournal.create(
                transaction_id=transaction,
                operation=ProfileCustodyTransactionOperation.DELETE,
                profile_id=profile_id,
                state=ProfileCustodyTransactionState.DELETE_PREPARED,
                started_at=instant,
                updated_at=instant,
                pointer_before=self._read_pointer(),
                expected_custody_digest=inventory.digest,
                inventory=ProfileCustodyInventoryWitness.from_inventory(inventory),
                hold_assessment=hold_assessment,
                retention_override=retention_override,
                requires_inactive_target=requires_inactive_target,
                confirmation_challenge=secrets.token_hex(32),
            )
            self._repository.create_journal(journal)
            return journal

    def create_capsule(
        self,
        *,
        profile_id: UUID,
        password_envelope: ProfileCustodyEnvelopePort,
        sentinel: ProfileCustodySentinelPort,
        data_files: Mapping[str, bytes],
        label: str,
        publication_kind: ProfilePublicationKindValue = ProfilePublicationKind.ENROLL,
        stage_initializer: Callable[[Path], None] | None = None,
        transaction_id: UUID | None = None,
        now: datetime | None = None,
    ) -> ProfileCustodyTransactionReceipt:
        """Journal, stage, verify, publish, then point at one new custody capsule.

        The stage is inventory-bound before publication, and the pointer changes
        only after the committed capsule is visible.  Every intermediate state
        is durable so recovery can resume at the last verified boundary.
        """
        if password_envelope.profile_id != profile_id or sentinel.profile_id != profile_id:
            raise ProfileCustodyTransactionRefusalError("create custody material does not bind its target profile")
        try:
            label_record = self._adapters.create_capsule_label(
                profile_id=profile_id,
                label=label,
            )
            canonical_label = label_record.label
        except (ValidationError, ValueError, TypeError) as exc:
            raise ProfileCustodyTransactionRefusalError("profile capsule label is invalid") from exc
        transaction = transaction_id or uuid4()
        instant = (now or clock_utc_now()).astimezone(UTC)
        staged_relative_path = self._adapters.staging_path(
            profile_id=profile_id,
            transaction_id=transaction,
            root=self._root,
        ).name
        with profile_custody_transaction_lock(self._root, profile_id):
            self._refuse_duplicate_label_under_root_lock(profile_id=profile_id, label=canonical_label)
            journal = ProfileCustodyTransactionJournal.create(
                transaction_id=transaction,
                operation=ProfileCustodyTransactionOperation.CREATE,
                profile_id=profile_id,
                state=ProfileCustodyTransactionState.PREPARED,
                started_at=instant,
                updated_at=instant,
                pointer_before=self._read_pointer(),
                proposed_generation=password_envelope.password_generation,
                label=canonical_label,
                label_revision=label_record.label_revision,
                label_content_digest=label_record.content_digest,
                label_self_digest=label_record.self_digest,
                staged_relative_path=staged_relative_path,
            )
            self._repository.create_journal(journal)
            self._adapters.stage_capsule(
                profile_id=profile_id,
                transaction_id=transaction,
                publication_kind=publication_kind,
                password_envelope=password_envelope,
                sentinel=sentinel,
                data_files=data_files,
                label_record=label_record,
                root=self._root,
                published_at=instant,
                stage_initializer=stage_initializer,
            )
            inventory = ProfileCustodyInventoryWitness.from_inventory(
                self._adapters.inventory_staged(profile_id=profile_id, transaction_id=transaction, root=self._root)
            )
            verified = journal.with_update(
                state=ProfileCustodyTransactionState.STAGE_VERIFIED,
                proposed_custody_digest=inventory.digest,
                updated_at=instant,
            )
            self._repository.save_journal(verified)
            # The label scan above ran under this same root-lock span, so no
            # capsule can have been committed since; publication need not repeat it.
            pointed = self._publish_verified_create(verified, instant, label_checked_under_lock=True)
            return self._finish_create_recovery(pointed, instant)

    def _refuse_duplicate_label_under_root_lock(
        self,
        *,
        profile_id: UUID,
        label: str,
        transaction_id: UUID | None = None,
        allow_existing_profile: bool = False,
    ) -> None:
        """Reject a label collision while the custody-root lock is held.

        The same scan serves initial creation and recovery publication.  In the
        recovery form, a matching profile is accepted only when its durable
        commit names this transaction; an unrelated commit is a conflict.
        """
        for existing_profile_id in self._adapters.list_committed_profile_ids(root=self._root):
            if existing_profile_id == profile_id:
                if allow_existing_profile:
                    continue
                if transaction_id is None:
                    # Reached when restoring an archive into a store that already
                    # holds its capsule. Permanent rather than a stale witness, so
                    # the operator is told what to do instead of retrying.
                    raise ProfileCustodyTransactionConflictError(
                        translated_message="application.user_profile.errors.custody_profile_already_present",
                    )
                material = self._adapters.load_password_material(existing_profile_id, root=self._root)
                if material.commit.transaction_id != transaction_id:
                    raise ProfileCustodyTransactionConflictError(
                        "profile UUID is now committed by another custody transaction"
                    )
                continue
            try:
                existing_label = self._adapters.load_committed_capsule_label(existing_profile_id, root=self._root)
            except Exception as exc:
                raise ProfileCustodyTransactionCorruptError(
                    "committed profile capsule has no valid label projection"
                ) from exc
            if existing_label.label.casefold() == label.casefold():
                raise ProfileCustodyDuplicateLabelError("profile label is already bound to a committed capsule")

    def _refuse_duplicate_label_publication_under_root_lock(
        self,
        journal: ProfileCustodyTransactionJournal,
    ) -> None:
        label_value = _staged(journal.label, field="label")
        self._refuse_duplicate_label_under_root_lock(
            profile_id=journal.profile_id,
            label=label_value,
            transaction_id=journal.transaction_id,
        )

    def _verify_staged_create_label(self, journal: ProfileCustodyTransactionJournal) -> None:
        """Bind journal intent to the exact label covered by the stage inventory."""
        label_value = _staged(journal.label, field="label")
        staged_label = self._adapters.load_staged_capsule_label(
            journal.profile_id,
            journal.transaction_id,
            root=self._root,
        )
        if staged_label.label != label_value:
            raise ProfileCustodyTransactionConflictError("verified create stage label differs from its journal")

    def settle_interrupted_create(
        self,
        profile_id: UUID,
        *,
        now: datetime | None = None,
    ) -> ProfileCustodyTransactionReceipt | None:
        """Finish the create that published this profile's capsule, when a crash left it unfinished.

        The probe reads the committed capsule's transaction and its journal
        without the profile lock, so a settled profile costs two bounded reads
        and nothing is written.  An unfinished create is recovered under the
        lock by :meth:`recover_create`.  A create recovery cannot settle raises,
        and its journal is left as it was, for the listing to report.
        """
        transaction_id = self._adapters.load_password_material(profile_id, root=self._root).commit.transaction_id
        if not os.path.lexists(self._repository.journal_path(transaction_id)):
            return None
        journal = self._repository.load_journal(transaction_id)
        if (
            journal.operation is not ProfileCustodyTransactionOperation.CREATE
            or journal.state is ProfileCustodyTransactionState.COMPLETE
        ):
            return None
        return self.recover_create(transaction_id, now=now)

    def finish_unresolved_create(
        self,
        profile_id: UUID,
        *,
        observed_pointer: BucketPointer,
        now: datetime | None = None,
    ) -> ProfileCustodyTransactionReceipt:
        """Finish an unresolved create because the operator chose this profile.

        Automatic recovery never moves a selection that changed since the create
        began, so such a create stays unresolved.  This is the operator's own
        act of choosing the profile: it publishes the selection from
        ``observed_pointer`` -- the selection the operator acted on, whatever it
        names -- to this profile, then writes the create's normal receipt.  The
        create is bound to the committed capsule's own transaction; a pointer
        changed since ``observed_pointer`` is refused, never replaced.
        """
        instant = (now or clock_utc_now()).astimezone(UTC)
        with profile_custody_transaction_lock(self._root, profile_id):
            journal = self._unresolved_create_journal(profile_id)
            if journal.state is not ProfileCustodyTransactionState.POINTER_PUBLISHED:
                journal = self._publish_verified_create(journal, instant, operator_selection=observed_pointer)
            return self._finish_create_recovery(journal, instant)

    def _unresolved_create_journal(self, profile_id: UUID) -> ProfileCustodyTransactionJournal:
        """Return the create journal of this profile's committed capsule, when it has no receipt."""
        if profile_id not in self._adapters.list_committed_profile_ids(root=self._root):
            raise ProfileCreationNotUnresolvedError(translated_message=_NOT_UNRESOLVED)
        transaction_id = self._adapters.load_password_material(profile_id, root=self._root).commit.transaction_id
        if not os.path.lexists(self._repository.journal_path(transaction_id)) or os.path.lexists(
            self._repository.receipt_path(transaction_id)
        ):
            raise ProfileCreationNotUnresolvedError(translated_message=_NOT_UNRESOLVED)
        journal = self._repository.load_journal(transaction_id)
        if (
            journal.operation is not ProfileCustodyTransactionOperation.CREATE
            or journal.profile_id != profile_id
            or journal.transaction_id != transaction_id
            or journal.state
            not in {
                ProfileCustodyTransactionState.STAGE_VERIFIED,
                ProfileCustodyTransactionState.CAPSULE_PUBLISHED,
                ProfileCustodyTransactionState.POINTER_PUBLISHED,
            }
        ):
            raise ProfileCreationNotUnresolvedError(translated_message=_NOT_UNRESOLVED)
        return journal

    def recover_create(
        self,
        transaction_id: UUID,
        *,
        now: datetime | None = None,
    ) -> ProfileCustodyTransactionReceipt | None:
        """Recover a create journal without replacing an independently changed pointer.

        Recovery reloads the journal while holding the profile lock, then checks
        the captured pointer witness again immediately before publication.  A
        receipt makes the operation idempotent without replaying adapter effects.
        """
        instant = (now or clock_utc_now()).astimezone(UTC)
        journal = self._repository.load_journal(transaction_id)
        if journal.operation is not ProfileCustodyTransactionOperation.CREATE:
            raise ProfileCustodyTransactionRefusalError("journal does not name a custody create transaction")
        with profile_custody_transaction_lock(self._root, journal.profile_id):
            journal = self._repository.load_journal(transaction_id)
            receipt = self._repository.load_receipt(transaction_id)
            if receipt is not None:
                self._mark_create_complete(journal, instant)
                return receipt
            journal = self._recover_prepared_create(journal, instant)
            if journal is None:
                return None
            if journal.state is ProfileCustodyTransactionState.ROLLED_BACK:
                return None
            return self._finish_create_recovery(journal, instant)

    def _mark_create_complete(self, journal: ProfileCustodyTransactionJournal, instant: datetime) -> None:
        if journal.state is not ProfileCustodyTransactionState.COMPLETE:
            self._repository.save_journal(
                journal.with_update(state=ProfileCustodyTransactionState.COMPLETE, updated_at=instant)
            )

    def _recover_prepared_create(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
    ) -> ProfileCustodyTransactionJournal | None:
        """Resolve the durable create state into publishable or rolled-back work.

        Verified stages go directly through publication; a prepared stage must
        be inventoried and label-checked again.  Unknown states remain visible
        to the caller instead of being silently interpreted as success.
        """
        if journal.state in {
            ProfileCustodyTransactionState.STAGE_VERIFIED,
            ProfileCustodyTransactionState.CAPSULE_PUBLISHED,
        }:
            return self._publish_verified_create(journal, instant)
        if journal.state is not ProfileCustodyTransactionState.PREPARED:
            return journal
        return self._recover_prepared_create_stage(journal, instant)

    def _recover_prepared_create_stage(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
    ) -> ProfileCustodyTransactionJournal | None:
        """Reconcile a prepared stage against the pointer and final capsule.

        Both stage and final presence is corruption, while neither is a safe
        rollback only when the pointer still equals the original witness.  A
        surviving stage is promoted to ``STAGE_VERIFIED`` before publication.
        """
        current = self._read_pointer()
        stage = self._create_stage_path(journal)
        final = self._adapters.committed_capsule_path(journal.profile_id, root=self._root)
        if os.path.lexists(stage) and final is not None:
            raise ProfileCustodyTransactionConflictError("create recovery found both its stage and final capsule")
        if final is None and not os.path.lexists(stage):
            if current != journal.pointer_before:
                raise ProfileCustodyTransactionConflictError(
                    "create recovery will not overwrite an independently changed pointer"
                )
            rolled_back = journal.with_update(state=ProfileCustodyTransactionState.ROLLED_BACK, updated_at=instant)
            self._repository.save_journal(rolled_back)
            return None
        if final is not None:
            raise ProfileCustodyTransactionConflictError("create final capsule lacks its verified journal state")
        try:
            inventory = ProfileCustodyInventoryWitness.from_inventory(
                self._adapters.inventory_staged(
                    profile_id=journal.profile_id, transaction_id=journal.transaction_id, root=self._root
                )
            )
        except Exception as exc:
            raise ProfileCustodyTransactionConflictError("create stage cannot be verified for recovery") from exc
        self._verify_staged_create_label(journal)
        verified = journal.with_update(
            state=ProfileCustodyTransactionState.STAGE_VERIFIED,
            proposed_custody_digest=inventory.digest,
            updated_at=instant,
        )
        self._repository.save_journal(verified)
        return self._publish_verified_create(verified, instant)

    def _publish_verified_create(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
        *,
        label_checked_under_lock: bool = False,
        operator_selection: BucketPointer | None = None,
    ) -> ProfileCustodyTransactionJournal:
        """Publish a verified stage and compare-and-swap the active pointer.

        A final capsule may already exist after a crash, but it must carry this
        transaction's commit and exact inventory.  The pointer is never replaced
        when another operation has changed it since the journal was prepared.
        ``label_checked_under_lock`` is passed only by a caller that scanned the
        committed labels earlier in the same uninterrupted root-lock span;
        recovery always scans again here.

        Selecting another capsule does not revoke its runtime-owned sign-in.
        Local key handover is settled by the session publication owner.

        A published capsule whose durability fence failed is kept and the
        create completes: the journal and the receipt carry
        ``publication_unconfirmed`` until a later access fences it again.

        ``operator_selection`` is passed only by the operator's explicit act of
        finishing this create: the swap then starts from that observed
        selection instead of the one the create captured, and any other value
        is refused.  Automatic recovery never passes it.
        """
        proposed_custody_digest_value = _staged(journal.proposed_custody_digest, field="proposed_custody_digest")
        if not label_checked_under_lock:
            self._refuse_duplicate_label_publication_under_root_lock(journal)
        stage = self._create_stage_path(journal)
        final = self._adapters.committed_capsule_path(journal.profile_id, root=self._root)
        if os.path.lexists(stage) and final is None:
            inventory = ProfileCustodyInventoryWitness.from_inventory(
                self._adapters.inventory_staged(
                    profile_id=journal.profile_id, transaction_id=journal.transaction_id, root=self._root
                )
            )
            if inventory.digest != proposed_custody_digest_value:
                raise ProfileCustodyTransactionConflictError("verified create stage differs from its journal")
            self._verify_staged_create_label(journal)
            journal = publish_create_capsule(custody=self._adapters, root=self._root, journal=journal, instant=instant)
            self._repository.save_journal(journal)
        elif final is not None:
            inventory = self._current_create_inventory(journal)
            if inventory is None:
                raise ProfileCustodyTransactionConflictError("verified create final capsule is absent")
            # Renamed under this journal but perhaps never confirmed durable: a
            # failed fence, or a crash between the rename and the journal.
            journal = record_create_publication_fence(
                custody=self._adapters,
                repository=self._repository,
                root=self._root,
                journal=journal,
                instant=instant,
            )
            if journal.state is not ProfileCustodyTransactionState.CAPSULE_PUBLISHED:
                journal = journal.with_update(
                    state=ProfileCustodyTransactionState.CAPSULE_PUBLISHED, updated_at=instant
                )
                self._repository.save_journal(journal)
        else:
            raise ProfileCustodyTransactionConflictError("verified create stage disappeared before publication")
        replacement_bucket_id = str(journal.profile_id)
        published_record = journal.pointer_before.selected(
            bucket_id=replacement_bucket_id,
            transition_revision=journal.pointer_before.transition_revision + 1,
        )
        with active_profile_pointer_transaction(self._root) as pointer_transaction:
            current = pointer_transaction.read()
            if operator_selection is not None:
                if current != operator_selection:
                    raise ProfileCreationSelectionChangedError(
                        translated_message="errors.refused.refused_profile_creation_selection_changed"
                    )
                pointer_transaction.compare_and_select(expected=operator_selection, bucket_id=replacement_bucket_id)
            elif current == journal.pointer_before:
                pointer_transaction.compare_and_select(
                    expected=journal.pointer_before,
                    bucket_id=replacement_bucket_id,
                )
            elif current != published_record:
                raise ProfileCustodyTransactionConflictError(
                    "create recovery will not overwrite an independently changed pointer"
                )
        published = journal.with_update(
            state=ProfileCustodyTransactionState.POINTER_PUBLISHED,
            updated_at=instant,
        )
        self._repository.save_journal(published)
        return published

    @staticmethod
    def _selected_profile_before(snapshot: BucketPointer) -> str | None:
        """Return the profile the captured pointer named, or ``None`` when unselected."""
        return snapshot.bucket_id

    def _finish_create_recovery(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
    ) -> ProfileCustodyTransactionReceipt:
        """Write the create receipt only after the pointer is durably published.

        The receipt records the final inventory and is itself idempotent through
        the repository.  The journal reaches ``COMPLETE`` last, so recovery can
        distinguish publication from receipt persistence.
        """
        if journal.state is not ProfileCustodyTransactionState.POINTER_PUBLISHED:
            raise ProfileCustodyTransactionConflictError("create journal has an unexplained recovery state")
        inventory = self._current_create_inventory(journal)
        if inventory is None:
            raise ProfileCustodyTransactionConflictError("published create capsule disappeared before receipt")
        receipt = ProfileCustodyTransactionReceipt.create(
            transaction_id=journal.transaction_id,
            profile_id=journal.profile_id,
            operation=ProfileCustodyTransactionOperation.CREATE,
            completed_at=instant,
            inventory=inventory,
            pointer_cleared=False,
            pointer_published=True,
            publication_unconfirmed=journal.publication_unconfirmed,
        )
        receipt = self._repository.write_receipt(receipt)
        self._repository.save_journal(
            journal.with_update(state=ProfileCustodyTransactionState.COMPLETE, updated_at=instant)
        )
        return receipt

    def confirmation_for(self, journal: ProfileCustodyTransactionJournal) -> ProfileCustodyDeleteConfirmation:
        """Return the exact target-bound confirmation object an operator must echo."""
        if journal.operation is not ProfileCustodyTransactionOperation.DELETE or journal.inventory is None:
            raise ProfileCustodyTransactionRefusalError("only a prepared delete journal can be confirmed")
        confirmation_challenge_value = _staged(journal.confirmation_challenge, field="confirmation_challenge")
        return ProfileCustodyDeleteConfirmation(
            transaction_id=journal.transaction_id,
            profile_id=journal.profile_id,
            inventory_digest=journal.inventory.digest,
            challenge=confirmation_challenge_value,
        )

    def execute_delete(
        self,
        confirmation: ProfileCustodyDeleteConfirmation,
        *,
        now: datetime | None = None,
        authority_operation: PinnedAuthorityOperation,
    ) -> ProfileCustodyTransactionReceipt:
        """Execute or resume one fully confirmed local deletion; never touch external state.

        The confirmation is checked before and inside the profile lock.  Each
        owner step persists its receipt and next journal state, allowing a crash
        to resume without repeating a completed local effect.
        """
        instant = (now or clock_utc_now()).astimezone(UTC)
        journal = self._repository.load_journal(confirmation.transaction_id)
        if journal.operation is not ProfileCustodyTransactionOperation.DELETE:
            raise ProfileCustodyTransactionRefusalError("confirmation does not name a local delete transaction")
        self._validate_confirmation(journal, confirmation)
        # The root lock spans the profile lock's release, so the deleted
        # profile's lock leaf is removed before any other custody work can
        # take it.
        with active_profile_pointer_transaction(self._root):
            with profile_custody_transaction_lock(self._root, journal.profile_id):
                journal = self._repository.load_journal(journal.transaction_id)
                self._validate_confirmation(journal, confirmation)
                receipt = self._repository.load_receipt(journal.transaction_id)
                if receipt is None:
                    receipt = self._resume_delete(journal, instant, authority_operation=authority_operation)
                elif journal.state is not ProfileCustodyTransactionState.COMPLETE:
                    self._repository.save_journal(
                        journal.with_update(state=ProfileCustodyTransactionState.COMPLETE, updated_at=instant)
                    )
            self._sweep_released_profile_locks()
        return receipt

    def _sweep_released_profile_locks(self) -> None:
        """Remove lock leaves left by deleted profiles; the deletion itself is already complete.

        A leaf that cannot be removed costs one stale file, not the deletion,
        so the failure is logged and the completed receipt still returns.
        """
        try:
            sweep_released_profile_custody_locks(self._root)
        except Exception:
            _log.warning("profile custody lock sweep did not complete after a profile deletion", exc_info=True)

    def _resume_delete(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
        *,
        authority_operation: PinnedAuthorityOperation,
    ) -> ProfileCustodyTransactionReceipt:
        """Advance the ordered local-delete owners from the prepared journal.

        Hold evidence is re-read before any effect.  The state sequence is
        intentionally linear: secrets, session acceleration, pointer, tombstone
        rename, local removal, and final receipt.
        """
        self._refuse_active_target_when_required(
            profile_id=journal.profile_id,
            requires_inactive_target=journal.requires_inactive_target,
        )
        self._validate_current_delete_hold(journal, instant, authority_operation=authority_operation)
        inventory_value = _staged(journal.inventory, field="inventory")
        inventory_digest = inventory_value.digest
        journal = self._mark_delete_prepared(journal, instant)
        journal = self._advance_delete_state(
            journal,
            instant,
            expected=ProfileCustodyTransactionState.DELETE_MARKED,
            next_state=ProfileCustodyTransactionState.PROCESS_SECRETS_REVOKED,
            action=self._revoke_process_secrets,
        )
        journal = self._advance_delete_state(
            journal,
            instant,
            expected=ProfileCustodyTransactionState.PROCESS_SECRETS_REVOKED,
            next_state=ProfileCustodyTransactionState.SESSION_ACCELERATION_DELETED,
            action=self._delete_local_session_acceleration,
        )
        journal = self._clear_delete_pointer(journal, instant)
        journal = self._rename_delete_capsule(journal, inventory_digest, instant)
        journal = self._remove_delete_capsule(journal, inventory_digest, instant)
        return self._complete_delete(journal, instant)

    def _refuse_active_target_when_required(
        self,
        *,
        profile_id: UUID,
        requires_inactive_target: bool,
    ) -> None:
        """Bind and revalidate the single-target inactive-delete policy."""
        if not requires_inactive_target:
            return
        from .profile_pointer import active_profile_pointer_transaction

        with active_profile_pointer_transaction(self._root) as pointer_transaction:
            pointer = pointer_transaction.read()
        if pointer.bucket_id == str(profile_id):
            raise ProfileCustodyTransactionRefusalError("single-target profile deletion refuses the active profile")

    def _validate_current_delete_hold(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
        *,
        authority_operation: PinnedAuthorityOperation,
    ) -> None:
        """Require the original hold assessment to remain current at execution.

        A changed legal or filing owner DISPOSITION invalidates the old
        confirmation, even when the old assessment had permitted deletion. This
        closes the time-of-check/time-of-use gap between preflight and
        execution.

        Compared on the dispositions rather than on the whole assessment, and
        the distinction is the difference between a guard and a wall. An
        assessment carries ``assessed_at`` and an ``evidence_digest`` computed
        over it, so re-assessing unchanged owner facts one second later yields
        an unequal object. Whole-object equality therefore refused EVERY
        deletion whose preflight and execution fell at different instants --
        which is every real one, because the operator echoes a confirmation
        between them. The criterion the paragraph above states is owner facts;
        the observation instant is when we looked, not what we found.

        What still invalidates a confirmation: either owner flipping between
        cleared and held, in either direction, and any state in which the
        current assessment does not permit deletion. The dangerous transition
        -- cleared at preflight, held at execution -- is refused by both the
        disposition comparison and the permission check independently.

        What no longer invalidates it: a re-observation of unchanged
        dispositions. One residual gap is worth naming rather than leaving for
        someone to discover: a change of SOURCE RECORD under an unchanged
        disposition -- one legal case closing as another opens, both held --
        is not detected here, because the assessment carries only the
        dispositions and a time-varying digest, not the source-record
        identities. Closing that needs the per-owner ``source_record_digest``
        carried in the journal, which is a persisted-shape change and is not
        made here. It is not a safety hole at present: an unchanged ``held``
        still refuses, and an unchanged ``cleared`` is a state deletion is
        legitimately permitted in.
        """
        override = journal.retention_override
        if journal.hold_assessment is None or not hold_permits_local_deletion(
            journal.hold_assessment,
            retention_override=override,
        ):
            raise ProfileCustodyTransactionRefusalError("a legal or filing hold blocks local profile deletion")
        current_hold = self._holds.assess(journal.profile_id, now=instant, operation=authority_operation)
        recorded = journal.hold_assessment
        dispositions_changed = (
            current_hold.profile_id != recorded.profile_id
            or current_hold.legal_hold != recorded.legal_hold
            or current_hold.filing_hold != recorded.filing_hold
        )
        if dispositions_changed or not hold_permits_local_deletion(current_hold, retention_override=override):
            raise ProfileCustodyTransactionRefusalError(
                "canonical legal or filing hold evidence changed after delete preflight"
            )

    def _mark_delete_prepared(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
    ) -> ProfileCustodyTransactionJournal:
        """Re-inventory the committed capsule before writing its deletion marker.

        The marker binds the exact non-secret inventory captured at preflight;
        any change is a conflict rather than an invitation to delete new data.
        """
        if journal.state is not ProfileCustodyTransactionState.DELETE_PREPARED:
            return journal
        inventory_value = _staged(journal.inventory, field="inventory")
        inventory = ProfileCustodyInventoryWitness.from_inventory(
            self._adapters.inventory_committed(journal.profile_id, root=self._root)
        )
        if inventory != inventory_value:
            raise ProfileCustodyTransactionConflictError("profile capsule inventory changed after delete preflight")
        self._adapters.write_deletion_marker(
            profile_id=journal.profile_id,
            transaction_id=journal.transaction_id,
            inventory_digest=inventory_value.digest,
            root=self._root,
        )
        marked = journal.with_update(state=ProfileCustodyTransactionState.DELETE_MARKED, updated_at=instant)
        self._repository.save_journal(marked)
        return marked

    def _advance_delete_state(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
        *,
        expected: ProfileCustodyTransactionState,
        next_state: ProfileCustodyTransactionState,
        action: Callable[[ProfileCustodyTransactionJournal, datetime], None],
    ) -> ProfileCustodyTransactionJournal:
        """Clear the pointer only after the two owner effects are durable.

        Compare-and-swap accepts the already-cleared target produced by a prior
        attempt, but refuses any unrelated pointer value.
        """
        """Run one idempotent owner step and persist its next journal state."""
        if journal.state is not expected:
            return journal
        self._verify_source_delete_marker(journal)
        action(journal, instant)
        advanced = journal.with_update(state=next_state, updated_at=instant)
        self._repository.save_journal(advanced)
        return advanced

    def _clear_delete_pointer(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
    ) -> ProfileCustodyTransactionJournal:
        """Rename the committed capsule to its transaction-owned tombstone.

        An existing tombstone is verified instead of recreated, preserving
        idempotence after a crash between rename and journal persistence.
        """
        if journal.state is not ProfileCustodyTransactionState.SESSION_ACCELERATION_DELETED:
            return journal
        self._verify_source_delete_marker(journal)
        replacement_bucket_id = self._pointer_replacement(journal.pointer_before, journal.profile_id)
        replacement_record = (
            journal.pointer_before.absent(
                transition_revision=journal.pointer_before.transition_revision + 1,
            )
            if replacement_bucket_id is None
            else journal.pointer_before.selected(
                bucket_id=replacement_bucket_id,
                transition_revision=journal.pointer_before.transition_revision + 1,
            )
        )
        with active_profile_pointer_transaction(self._root) as pointer_transaction:
            current = pointer_transaction.read()
            if current == journal.pointer_before:
                if replacement_bucket_id is None:
                    pointer_transaction.clear()
                else:
                    pointer_transaction.compare_and_select(
                        expected=journal.pointer_before,
                        bucket_id=replacement_bucket_id,
                    )
            elif current != replacement_record:
                raise ProfileCustodyTransactionConflictError("active profile pointer changed after delete preflight")
        cleared = journal.with_update(state=ProfileCustodyTransactionState.POINTER_CLEARED, updated_at=instant)
        self._repository.save_journal(cleared)
        return cleared

    def _rename_delete_capsule(
        self,
        journal: ProfileCustodyTransactionJournal,
        inventory_digest: str,
        instant: datetime,
    ) -> ProfileCustodyTransactionJournal:
        """Verify and remove the tombstone, then persist ``LOCAL_REMOVED``."""
        if journal.state is not ProfileCustodyTransactionState.POINTER_CLEARED:
            return journal
        tombstone = self._adapters.deletion_path(
            profile_id=journal.profile_id,
            transaction_id=journal.transaction_id,
            root=self._root,
        )
        if os.path.lexists(tombstone):
            self._adapters.verify_deletion_tombstone(
                profile_id=journal.profile_id,
                transaction_id=journal.transaction_id,
                inventory_digest=inventory_digest,
                root=self._root,
            )
        else:
            self._verify_source_delete_marker(journal)
            tombstone = self._adapters.rename_capsule_for_deletion(
                profile_id=journal.profile_id,
                transaction_id=journal.transaction_id,
                root=self._root,
            )
        renamed = journal.with_update(
            state=ProfileCustodyTransactionState.CAPSULE_RENAMED,
            updated_at=instant,
            tombstone_relative_path=tombstone.name,
        )
        self._repository.save_journal(renamed)
        return renamed

    def _remove_delete_capsule(
        self,
        journal: ProfileCustodyTransactionJournal,
        inventory_digest: str,
        instant: datetime,
    ) -> ProfileCustodyTransactionJournal:
        if journal.state is not ProfileCustodyTransactionState.CAPSULE_RENAMED:
            return journal
        self._adapters.verify_deletion_tombstone(
            profile_id=journal.profile_id,
            transaction_id=journal.transaction_id,
            inventory_digest=inventory_digest,
            root=self._root,
        )
        self._adapters.remove_deletion_tombstone(
            profile_id=journal.profile_id,
            transaction_id=journal.transaction_id,
            root=self._root,
        )
        removed = journal.with_update(state=ProfileCustodyTransactionState.LOCAL_REMOVED, updated_at=instant)
        self._repository.save_journal(removed)
        return removed

    def _complete_delete(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
    ) -> ProfileCustodyTransactionReceipt:
        """Write the final receipt and mark the local deletion complete."""
        if journal.state is not ProfileCustodyTransactionState.LOCAL_REMOVED:
            raise ProfileCustodyTransactionConflictError("delete journal has an unexplained recovery state")
        inventory_value = _staged(journal.inventory, field="inventory")
        receipt = ProfileCustodyTransactionReceipt.create(
            transaction_id=journal.transaction_id,
            profile_id=journal.profile_id,
            completed_at=instant,
            inventory=inventory_value,
            pointer_cleared=self._pointer_replacement(journal.pointer_before, journal.profile_id) is None,
        )
        receipt = self._repository.write_receipt(receipt)
        self._repository.save_journal(
            journal.with_update(state=ProfileCustodyTransactionState.COMPLETE, updated_at=instant)
        )
        return receipt

    def _current_create_inventory(
        self,
        journal: ProfileCustodyTransactionJournal,
    ) -> ProfileCustodyInventoryWitness | None:
        """Return the current committed inventory when it still belongs here.

        Stage and final capsule presence cannot coexist.  A final capsule must
        match the journal's transaction, generation, label, and custody digest.
        """
        stage = self._create_stage_path(journal)
        committed = self._adapters.committed_capsule_path(journal.profile_id, root=self._root)
        if os.path.lexists(stage) and committed is not None:
            raise ProfileCustodyTransactionConflictError("create recovery found both its stage and final capsule")
        if committed is None:
            return None
        self._validate_current_create_material(journal)
        inventory = ProfileCustodyInventoryWitness.from_inventory(
            self._adapters.inventory_committed(journal.profile_id, root=self._root)
        )
        if inventory.digest != journal.proposed_custody_digest:
            raise ProfileCustodyTransactionConflictError("published create custody digest differs from its journal")
        return inventory

    def _validate_current_create_material(self, journal: ProfileCustodyTransactionJournal) -> None:
        """Check the commit, password generation, and label against the journal."""
        material = self._adapters.load_password_material(journal.profile_id, root=self._root)
        if material.commit.transaction_id != journal.transaction_id:
            raise ProfileCustodyTransactionConflictError("final capsule was not published by this create transaction")
        if material.envelope.password_generation != journal.proposed_generation:
            raise ProfileCustodyTransactionConflictError(
                "final capsule password generation differs from create journal"
            )
        label_value = _staged(journal.label, field="label")
        if self._adapters.load_committed_capsule_label(journal.profile_id, root=self._root).label != label_value:
            raise ProfileCustodyTransactionConflictError("published create label differs from its journal")

    def _create_stage_path(self, journal: ProfileCustodyTransactionJournal) -> Path:
        staged_relative_path_value = _staged(journal.staged_relative_path, field="staged_relative_path")
        expected = self._adapters.staging_path(
            profile_id=journal.profile_id,
            transaction_id=journal.transaction_id,
            root=self._root,
        )
        if staged_relative_path_value != expected.name:
            raise ProfileCustodyTransactionConflictError(
                "create journal stage is not the transaction-owned custody stage"
            )
        return expected

    def _verify_source_delete_marker(self, journal: ProfileCustodyTransactionJournal) -> None:
        """Authenticate the prepared deletion marker before each destructive step."""
        inventory_value = _staged(journal.inventory, field="inventory")
        try:
            self._adapters.verify_deletion_marker(
                profile_id=journal.profile_id,
                transaction_id=journal.transaction_id,
                inventory_digest=inventory_value.digest,
                root=self._root,
            )
        except Exception as exc:
            raise ProfileCustodyTransactionConflictError(
                "prepared local deletion marker no longer matches source custody"
            ) from exc

    def _record_owner_effect(
        self,
        journal: ProfileCustodyTransactionJournal,
        instant: datetime,
        *,
        owner: CustodyReceiptOwnerValue,
        error_message: str,
        produce: Callable[[], ProfileCustodySessionOwnerEffect],
    ) -> None:
        """Persist one idempotent owner effect after its real adapter succeeds."""
        if self._repository.load_owner_receipt(journal.transaction_id, owner) is not None:
            return
        try:
            effect = produce()
        except Exception as exc:
            raise ProfileCustodyTransactionConflictError(error_message) from exc
        self._repository.write_owner_receipt(
            ProfileCustodyOwnerReceipt.create(
                schema_version=CUSTODY_RECEIPT_SCHEMA_VERSION,
                transaction_id=journal.transaction_id,
                profile_id=journal.profile_id,
                owner=owner,
                effect=effect.value,
                completed_at=instant,
            )
        )

    def _revoke_process_secrets(self, journal: ProfileCustodyTransactionJournal, instant: datetime) -> None:
        self._adapters.fence_human_sign_in(profile_id=journal.profile_id, root=self._root)
        self._adapters.retire_automation(profile_id=journal.profile_id, root=self._root)
        self._record_owner_effect(
            journal,
            instant,
            owner=CustodyReceiptOwner.PROCESS_SECRET_REVOCATION,
            error_message="current process-secret owner could not be revoked",
            produce=lambda: revoke_live_profile_secret_for_custody_delete(bucket_id=str(journal.profile_id)),
        )

    def _delete_local_session_acceleration(self, journal: ProfileCustodyTransactionJournal, instant: datetime) -> None:
        self._record_owner_effect(
            journal,
            instant,
            owner=CustodyReceiptOwner.LOCAL_SESSION_ACCELERATION,
            error_message="current local-session acceleration owner could not be removed",
            produce=lambda: remove_profile_session_acceleration_for_custody_delete(
                storage_root=self._root,
                bucket_id=str(journal.profile_id),
            ),
        )

    @classmethod
    def _pointer_replacement(cls, snapshot: BucketPointer, profile_id: UUID) -> str | None:
        """Return the selected id after removing this profile, if needed."""
        selected = cls._selected_profile_before(snapshot)
        if selected is None:
            return None
        return None if selected == str(profile_id) else selected

    @staticmethod
    def _validate_confirmation(
        journal: ProfileCustodyTransactionJournal,
        confirmation: ProfileCustodyDeleteConfirmation,
    ) -> None:
        """Require confirmation identity, inventory, and challenge to match exactly."""
        if journal.inventory is None or journal.confirmation_challenge is None:
            raise ProfileCustodyTransactionCorruptError("delete journal lacks confirmation evidence")
        if (
            confirmation.transaction_id != journal.transaction_id
            or confirmation.profile_id != journal.profile_id
            or confirmation.inventory_digest != journal.inventory.digest
            or confirmation.challenge != journal.confirmation_challenge
        ):
            raise ProfileCustodyTransactionRefusalError("delete confirmation is not bound to the prepared local target")


__all__ = [
    "ProfileCreationNotUnresolvedError",
    "ProfileCreationSelectionChangedError",
    "ProfileCustodyDisplacedSessionRetirementError",
    "ProfileCustodyTransactionService",
]
