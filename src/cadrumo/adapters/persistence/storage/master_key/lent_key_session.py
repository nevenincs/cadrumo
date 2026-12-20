"""Lend a worker's live key session to the second process it owns, for one read at a time.

The worker keeps custody: it lends the key and the window its own session
carries, each time it hands a read over, and tells the second process to
return the loan when its own material is released. The second process holds
nothing the worker's session does not hold, and for no longer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .....application.user_profile.profile_record_repository import close_active_profile_record_session
from ..bucket.errors import BucketLockedError
from .active_session import (
    bind_active_bucket_session,
    current_active_bucket_session,
    seal_active_bucket_session,
    session_serves_bucket,
)
from .bucket_session import BucketSession


@dataclass(frozen=True, slots=True)
class KeySessionLoan:
    """The key and lifetime window of the lender's session at the moment of lending."""

    dek: bytes = field(repr=False)
    opened_at: datetime
    deadline: datetime


def lend_active_key_session(bucket_id: str) -> KeySessionLoan | None:
    """Return this process's live key session for ``bucket_id`` as a loan, or ``None`` when it holds none."""
    session = current_active_bucket_session()
    if not session_serves_bucket(session, bucket_id):
        return None
    try:
        return KeySessionLoan(dek=session.dek, opened_at=session.opened_at, deadline=session.absolute_deadline)
    except BucketLockedError:
        return None


def adopt_key_session_loan(loan: KeySessionLoan, *, bucket_id: str, storage_root: Path) -> None:
    """Hold exactly the lender's key and window in this process.

    A session already open for the same key and root takes the loan's window in
    place, keeping its engine; any other is sealed once the loan's session is
    bound.
    """
    whole_minutes, remainder = divmod(loan.deadline - loan.opened_at, timedelta(minutes=1))
    idle_minutes = max(1, whole_minutes + (1 if remainder else 0))
    root = storage_root.expanduser().resolve(strict=False)
    previous = current_active_bucket_session()
    if (
        previous is not None
        and not previous.sealed
        and previous.bucket_id == bucket_id
        and previous.storage_root == root
        and previous.dek == loan.dek
    ):
        previous.retarget_lifetime(opened_at=loan.opened_at, idle_minutes=idle_minutes, deadline=loan.deadline)
        return
    successor = BucketSession.open_resumed(
        bucket_id=bucket_id,
        dek=loan.dek,
        idle_minutes=idle_minutes,
        opened_at=loan.opened_at,
        idle_deadline=loan.deadline,
        absolute_deadline=loan.deadline,
        storage_root=storage_root,
    )
    bind_active_bucket_session(successor)
    if previous is not None:
        previous.close()


def return_key_session_loan() -> None:
    """Zeroise the lent key and whatever record authority was derived from it, and close its engines."""
    try:
        close_active_profile_record_session()
    finally:
        session = seal_active_bucket_session()
        if session is not None:
            session.dispose_engines()
