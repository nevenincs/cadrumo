"""Domain errors for the :mod:`cadrumo.domain.renta` subpackage."""

from __future__ import annotations

from ...core.errors.hierarchy import CadrumoError


class RentaError(CadrumoError):
    """Base error for every :mod:`cadrumo.domain.renta` failure mode."""


class RentaValidationError(RentaError):
    """Raised on invalid Renta field values."""


class RentaDateRequiredError(RentaValidationError):
    """Raised when a dated tax fact has no date to be read at.

    A calculation that reads a fact in force on a date refuses rather than
    reading it on the run date; the context names the command that supplies it.
    """


class RentaRegularizationUnroutedError(RentaValidationError):
    """Raised when the selected edition gives no box to a regularisation of an earlier year's charge.

    The movement is not placed as an ordinary charge instead: the edition that
    would receive it has no text placing it, so it stays refused with its cause.
    """


__all__ = [
    "RentaDateRequiredError",
    "RentaError",
    "RentaRegularizationUnroutedError",
    "RentaValidationError",
]
