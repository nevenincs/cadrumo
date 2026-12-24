"""The one turn in which this process may be inside PDFium.

PDFium keeps process-wide state and is not safe to enter from two threads at
once, even for two different documents. Every caller opens, reads and closes
its document inside this turn, so no document or page handle outlives it. The
lock is not re-entrant: a caller holding the turn must not call another reader
that takes it.
"""

from __future__ import annotations

import threading
from typing import Final

PDFIUM_TURN: Final = threading.Lock()

__all__ = ["PDFIUM_TURN"]
