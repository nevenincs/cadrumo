"""Bounded operator note written into an export archive's summary."""

from __future__ import annotations

from typing import Annotated

from pydantic import StringConstraints

ExportArchiveNote = Annotated[str, StringConstraints(max_length=2000)]
"""A remark the operator writes into the archive's summary.

Empty is a legitimate value: an archive with nothing to add is normal, and
refusing it would force operators to type filler.
"""

__all__ = ["ExportArchiveNote"]
