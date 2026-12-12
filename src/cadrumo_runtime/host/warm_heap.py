"""Keep a profile worker's warm public heap out of the cyclic collector's full passes.

Once a worker has composed its operation registry ahead of a person's first act
it holds a large set of long-lived objects: imported modules, composed services
and public registry content. Every full collection re-traverses all of them and
frees nothing. Frozen, they are skipped, and objects created afterwards are
collected exactly as before.

A freeze also covers whatever else is alive at that moment, including session
state, so it lasts only as long as the session: when a session ends, the heap is
unfrozen and every object again becomes collectable on the normal schedule. A
composition still running when its session ends must not freeze afterwards, so each
freeze names the epoch of the admission it serves and every release ends one.
Reference counting frees frozen objects regardless; only cyclic garbage waits.

Collecting before a freeze walks every object not yet frozen: the whole warm
heap took a third of a second, inside a person's first read. A worker idle
before any sign-in therefore freezes the public heap it holds then; the
admission's freeze afterwards walks only what was created since.
"""

from __future__ import annotations

import gc
from threading import Lock

__all__ = ["WarmHeapFreeze"]


class WarmHeapFreeze:
    """Freeze the process heap after a warm composition and unfreeze it when the session ends.

    The cyclic collector's permanent generation is process wide, so one worker
    process owns one instance, passed by its entry point.
    """

    def __init__(self) -> None:
        """Start unfrozen."""
        self._lock = Lock()
        self._frozen = False
        self._public = False
        self._epoch = 0

    @property
    def frozen(self) -> bool:
        """Whether this owner currently holds the heap frozen, for a session or before any."""
        return self._frozen or self._public

    @property
    def epoch(self) -> int:
        """The current session epoch; every release starts a new one."""
        return self._epoch

    def freeze(self, epoch: int) -> None:
        """Collect the garbage present now, then freeze every surviving object, unless a release ended ``epoch``.

        A second call within one epoch does nothing.
        """
        with self._lock:
            if self._frozen or epoch != self._epoch:
                return
            gc.collect()
            gc.freeze()
            self._frozen = True

    def freeze_public(self) -> None:
        """Collect and freeze the heap of a worker no person has reached; a session's freeze then walks less.

        It holds no session state, as no session has begun; a release returns it
        to the collector with everything else. Once a session froze the heap it
        does nothing.
        """
        with self._lock:
            if self._frozen or self._public:
                return
            gc.collect()
            gc.freeze()
            self._public = True

    def release(self) -> None:
        """End the epoch and return every frozen object to the collector.

        A composition admitted in the ended epoch then freezes nothing when it finishes.
        """
        with self._lock:
            self._epoch += 1
            if not (self._frozen or self._public):
                return
            gc.unfreeze()
            self._frozen = self._public = False
