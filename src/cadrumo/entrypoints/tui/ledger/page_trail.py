"""The pages a screen read on its way to the one it shows, so it can turn back to them."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PageTrailV1:
    """The pages read before the one on screen, oldest first.

    A listing is read forward by cursor and cannot be read backward, so a
    screen that offers the page before keeps, for each page it passed, the
    cursor that reads it (``None`` for the first page) and how many rows it
    held. It holds no row.
    """

    pages: tuple[tuple[str | None, int], ...] = ()

    @property
    def rows_before(self) -> int:
        """How many rows the pages before the one on screen held when they were read."""
        return sum(count for _cursor, count in self.pages)

    def forward(self, cursor: str | None, shown: int) -> PageTrailV1:
        """Return the trail once the page ``cursor`` read, holding ``shown`` rows, is left for the next one."""
        return PageTrailV1((*self.pages, (cursor, shown)))

    def back(self) -> tuple[PageTrailV1, str | None] | None:
        """Return the trail of the page before and the cursor that reads it, or ``None`` on the first page."""
        if not self.pages:
            return None
        return PageTrailV1(self.pages[:-1]), self.pages[-1][0]


__all__ = ["PageTrailV1"]
