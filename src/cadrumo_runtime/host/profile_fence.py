"""One profile's admission fence: a mutex for every look and change, and a hold for commit bodies."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from threading import RLock, get_ident

from cadrumo.adapters.persistence.storage.master_key.timed_lock import TimedRLock


class ProfileAdmissionFence(TimedRLock):
    """Serialize a profile's admission, and order its commit bodies against revocation.

    The lock itself is held for one look at authority or one change of it, and
    is what every admission check takes. A commit body holds the commit hold
    instead, for as long as it runs, so checks are admitted beside it. An act
    that ends authority takes the hold first and then the lock: it waits for a
    running commit body, and no commit body starts while it works. The hold is
    always taken before the lock. A thread that already has the lock never
    waits for the hold; it is told whether it got it.
    """

    def __init__(self, *, slow_seconds: float | None = None, event: str = "profile_guard_slow") -> None:
        """Start with neither the lock nor the commit hold taken."""
        super().__init__(slow_seconds=slow_seconds, event=event)
        self._commit = RLock()
        # Written only by the thread holding the commit hold.
        self._commit_owner: int | None = None
        self._commit_depth = 0

    def _take_commit(self, blocking: bool) -> bool:
        if not self._commit.acquire(blocking):
            return False
        self._commit_owner = get_ident()
        self._commit_depth += 1
        return True

    def _drop_commit(self) -> None:
        self._commit_depth -= 1
        if not self._commit_depth:
            self._commit_owner = None
        self._commit.release()

    def commit_held(self) -> bool:
        """Whether the calling thread holds the commit hold."""
        return self._commit_owner == get_ident()

    @contextmanager
    def commit_body(self) -> Generator[None]:
        """Hold the commit hold for one commit body, waiting for another body or a revocation to end."""
        self._take_commit(True)
        try:
            yield
        finally:
            self._drop_commit()

    @contextmanager
    def revocation(self) -> Generator[None]:
        """Take the commit hold and then the lock, for an act that ends authority or administers it.

        A caller that already has the lock without the hold cannot wait for a
        commit body, which may need that lock to finish. It proceeds under the
        lock alone; custody is then released only through ``custody_release``.
        """
        held = self._take_commit(self.commit_held() or not self.owned())
        try:
            with self:
                yield
        finally:
            if held:
                self._drop_commit()

    def try_revocation(self) -> bool:
        """Take the commit hold and the lock without waiting for either; ``release_revocation`` undoes it."""
        if not self._take_commit(False):
            return False
        if self.acquire(blocking=False):
            return True
        self._drop_commit()
        return False

    def release_revocation(self) -> None:
        """Release what a successful ``try_revocation`` took."""
        self.release()
        self._drop_commit()

    @contextmanager
    def custody_release(self) -> Generator[bool]:
        """Say whether custody may be released now, and keep commit bodies from starting meanwhile.

        ``False`` means a commit body is running on another thread: its
        session's custody must stay until that body ends.
        """
        held = self._take_commit(False)
        try:
            yield held
        finally:
            if held:
                self._drop_commit()
