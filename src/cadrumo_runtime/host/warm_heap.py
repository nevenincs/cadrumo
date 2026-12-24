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

The first reads and writes of a session load more that lives as long: registry
content read when first needed and what the session keeps for reuse. A frozen
heap that grew this way is walked whole again by every full pass, with every
thread of the process stopped meanwhile. Such a pass is recognised by its
length, and its owner freezes what it left alive at the next moment nothing
runs, so the heap is frozen again only when it grew, not after every act.
"""

from __future__ import annotations

import gc
from threading import Lock
from time import perf_counter
from typing import Final

__all__ = ["WarmHeapFreeze"]

# A full pass shorter than this is not worth freezing its survivors for.
_LONG_FULL_PASS_SECONDS: Final = 0.05
_OLDEST_GENERATION: Final = 2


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
        self._watching = False
        self._pass_started = 0.0
        self._grown = False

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
            self._freeze_all()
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
            self._freeze_all()
            self._public = True

    def freeze_grown(self) -> None:
        """Freeze what a long full pass left alive since the last freeze, while the heap is held frozen.

        Called when nothing runs, so what is frozen is what the process keeps
        and not an act's working objects. The young generations are collected
        first; the old one was walked by the pass that showed the growth.
        """
        with self._lock:
            if not self._grown or not (self._frozen or self._public):
                return
            gc.collect(_OLDEST_GENERATION - 1)
            gc.freeze()
            self._grown = False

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
            self._grown = False
            if self._watching:
                gc.callbacks.remove(self._full_pass)
                self._watching = False

    def _freeze_all(self) -> None:
        gc.collect()
        gc.freeze()
        if not self._watching:
            gc.callbacks.append(self._full_pass)
            self._watching = True
        self._grown = False

    def _full_pass(self, phase: str, info: dict[str, int]) -> None:
        """Note a full pass of the collector that stopped the process for long."""
        if info["generation"] != _OLDEST_GENERATION:
            return
        if phase == "start":
            self._pass_started = perf_counter()
        elif perf_counter() - self._pass_started >= _LONG_FULL_PASS_SECONDS:
            self._grown = True
