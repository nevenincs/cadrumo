"""What refused a request before it became an operation, in the words the command line shows.

A request that fails its model fails for stated reasons: a field is missing, a
field is unknown, a value breaks a rule. A caller in another process can only
correct the request when those reasons reach it, and it is told what a person
at the command line is told, including any guidance the validator wrote.

A fault therefore repeats what the validator chose to say, as the command line
does: where, what kind, and the validator's own message. It never attaches the
refused object: the input, the error context and the documentation link of the
model's report stay behind, because an input can be a whole nested payload and
none of it is wording anyone chose.

Request decimal text is the one shape said in words of its own: the model's
report for it quotes a regular expression, which tells a person nothing about
the decimal comma they typed, and a point that may separate thousands is
refused with the forms that read one way only.

A field that only another operation takes is refused by a rule over the whole
model, so the model reports one error for all of them. It becomes one fault per
field, each naming the field and the operations it belongs to.

A registered error that refuses a request, or stops a read, without a model
report is one fault of the same shape: its code and the message the command
line prints for it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from itertools import islice
from typing import TYPE_CHECKING, Annotated, Final

from pydantic import BaseModel, Field, StringConstraints, ValidationError

from .decimal.request_text import DECIMAL_TEXT_PATTERN, ThousandsReadingError
from .errors.error_codes import get_registered_error_code, resolve_error_message
from .errors.hierarchy import CadrumoError
from .i18n.render import tr
from .models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG

if TYPE_CHECKING:
    from pydantic_core import ErrorDetails

MAX_REQUEST_FAULTS: Final = 32
"""How many faults one refusal carries; a request with more is told the first of them."""

_MAX_LOCATION_ITEMS: Final = 32
_MAX_LOCATION_ITEM_CHARACTERS: Final = 256
_MAX_MESSAGE_CHARACTERS: Final = 1024
_MAX_TYPE_CHARACTERS: Final = 128

_DECIMAL_COMMA: Final = re.compile(r"\s*[+-]?(\d+|\d{1,3}(\.\d{3})+),\d+\s*")
"""A number whose fraction follows a comma, with or without points between its thousands."""

FIELD_OF_ANOTHER_OPERATION: Final = "field_of_another_operation"
"""The kind of the fault that names a field another operation takes and the refused one does not."""

type _LocationItem = Annotated[str, StringConstraints(max_length=_MAX_LOCATION_ITEM_CHARACTERS)] | int


class FieldsOfAnotherOperationError(ValueError):
    """A request states fields that its model shares with other operations and its own operation does not take.

    ``owners`` maps each such field to the ids of the operations that take it.
    """

    def __init__(self, operation: str, owners: Mapping[str, Sequence[str]]) -> None:
        """Keep the refused operation's id and the operations each field belongs to."""
        self.operation = operation
        self.owners = {field: tuple(ids) for field, ids in owners.items()}
        named = "; ".join(f"{field} belongs to {', '.join(ids)}" for field, ids in self.owners.items())
        super().__init__(f"{operation} does not take {', '.join(self.owners)}: {named}")


class RequestFault(BaseModel):
    """One reason a request was refused: where, what kind, and the validator's own message."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    location: Annotated[tuple[_LocationItem, ...], Field(max_length=_MAX_LOCATION_ITEMS)]
    """The path to the faulted member: field names, and positions within a sequence."""
    type: Annotated[str, StringConstraints(min_length=1, max_length=_MAX_TYPE_CHARACTERS)]
    """The request model's fault name or a registered error's code."""
    message: Annotated[str, StringConstraints(min_length=1, max_length=_MAX_MESSAGE_CHARACTERS)]
    """What the validator said, as the command line shows it."""


def _location(path: Sequence[object]) -> tuple[str | int, ...]:
    return tuple(
        item if isinstance(item, int) and not isinstance(item, bool) else str(item)[:_MAX_LOCATION_ITEM_CHARACTERS]
        for item in path[:_MAX_LOCATION_ITEMS]
    )


def _message(detail: ErrorDetails) -> str:
    """Return the validator's message, or the words for decimal text the request's grammar refused."""
    context = detail.get("ctx", {})
    refusal = context.get("error")
    if isinstance(refusal, ThousandsReadingError):
        if refusal.takes_three_decimals:
            return tr("errors.request.decimal_thousands_or_three")
        return tr("errors.request.decimal_thousands")
    if context.get("pattern") != DECIMAL_TEXT_PATTERN:
        return detail["msg"]
    text = detail["input"]
    if isinstance(text, str) and _DECIMAL_COMMA.fullmatch(text):
        return tr("errors.request.decimal_comma")
    return tr("errors.request.decimal_text")


def _faults(detail: ErrorDetails) -> tuple[RequestFault, ...]:
    """Return the faults of one reported error: one, or one per field that belongs to another operation."""
    refusal = detail.get("ctx", {}).get("error")
    if isinstance(refusal, FieldsOfAnotherOperationError):
        return tuple(
            RequestFault(
                location=_location((*detail["loc"], field)),
                type=FIELD_OF_ANOTHER_OPERATION,
                message=tr(
                    "errors.request.field_of_another_operation",
                    field=field,
                    operation=refusal.operation,
                    owners=", ".join(owners),
                )[:_MAX_MESSAGE_CHARACTERS],
            )
            for field, owners in refusal.owners.items()
        )
    nested = refusal.path if isinstance(refusal, ThousandsReadingError) else ()
    return (
        RequestFault(
            location=_location((*detail["loc"], *nested)),
            type=detail["type"][:_MAX_TYPE_CHARACTERS],
            message=_message(detail)[:_MAX_MESSAGE_CHARACTERS],
        ),
    )


def request_faults(error: ValidationError) -> tuple[RequestFault, ...]:
    """Return the faults a request model reported, each with its location, kind and message as reported.

    No fault holds the refused input, the model's error context or its
    documentation link; the input is looked at only to tell a decimal comma
    from other text that is not a number.
    """
    reported = (fault for detail in error.errors(include_url=False) for fault in _faults(detail))
    return tuple(islice(reported, MAX_REQUEST_FAULTS))


def registered_error_fault(error: CadrumoError) -> RequestFault:
    """Return the one fault of a registered error that no request model reported.

    A validator can raise one the model does not wrap, and so can the
    resolution of what a request names or the serving of a read. It is about
    the whole request, so the fault has no location. Its kind is the error's
    registered code and its message is the one the command line prints for
    the same error.
    """
    code = get_registered_error_code(error)
    return RequestFault(
        location=(),
        type=code.code[:_MAX_TYPE_CHARACTERS],
        message=resolve_error_message(error, code)[:_MAX_MESSAGE_CHARACTERS],
    )


def request_fault_line(fault: RequestFault) -> str:
    """Spell one fault for a person: the member it is about, then the rule, or the rule alone for the whole request."""
    location = ".".join(str(part) for part in fault.location)
    return f"{location}: {fault.message}" if location else fault.message


def request_faults_text(faults: Sequence[RequestFault]) -> str:
    """Spell several faults as one line of text, for a record that holds text and not a list."""
    return "; ".join(request_fault_line(fault) for fault in faults)


__all__ = [
    "FIELD_OF_ANOTHER_OPERATION",
    "MAX_REQUEST_FAULTS",
    "FieldsOfAnotherOperationError",
    "RequestFault",
    "registered_error_fault",
    "request_fault_line",
    "request_faults",
    "request_faults_text",
]
