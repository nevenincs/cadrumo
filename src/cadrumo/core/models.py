"""Shared pydantic model configuration constants and field annotations.

Provides the canonical :data:`STRICT_FROZEN_CONFIG` used across domain,
application, and adapter pydantic models that require strict-mode, frozen,
no-extra-fields configuration. It is a :class:`pydantic.ConfigDict` value shared
by records that need immutable boundary contracts, including
:class:`domain.calculations.registry.schema_base.RegistryModel`,
:class:`core.optional_extras.OptionalExtra`, and encrypted-storage
envelope records.

The constant is intentionally only a config value, not a base class or a
validation policy. Domain modules still own field validators, serializers,
model rebuilds, and any richer invariants on their own records. These constants
centralise the common ``strict=True``, ``frozen=True``, ``extra="forbid"`` and
``validate_default=True`` baseline. Checked field annotations describe who supplies
a request field without changing its validation.

``validate_default=True`` belongs here rather than on each embedding module.
Without it a default value is trusted unread, so a default that its own field
would reject is accepted silently and only surfaces where something else
happens to re-validate it. Declaring it once at the shared constant means a
field's constraint governs its default everywhere the constant is used; adding
it per module as the gap resurfaces is how one omission becomes hundreds of
files of drift.

Modules with intentionally divergent ``ConfigDict`` values (e.g.
``arbitrary_types_allowed=True`` in storage adapter models, or
``validate_assignment=True`` in JSON contract models) must keep their own
module-local config constant and must NOT import :data:`STRICT_FROZEN_CONFIG`
from here. The CLI JSON contract is such an exception:
:class:`core.json_contract.OutputSchema` and
:class:`core.json_contract.SchemaEnvelope` add assignment validation for
machine-output conformance.
"""

from __future__ import annotations

from typing import Final

from pydantic import ConfigDict, JsonValue

#: Canonical pydantic ConfigDict for strict-mode, frozen, no-extra-fields models.
#:
#: Modules that require a different config (e.g. ``arbitrary_types_allowed=True``
#: for ORM-mapped types, or ``validate_assignment=True`` for mutable contract
#: types) must declare a module-local constant instead. This constant deliberately
#: does not set ``validate_assignment``; it is the default for frozen value
#: objects, not for settings models, mutable accumulators, or the CLI JSON schema
#: registry. Schema construction is deferred to first use so importing a module of
#: value objects does not pay for validators the process never runs.
STRICT_FROZEN_CONFIG: ConfigDict = ConfigDict(
    strict=True, frozen=True, extra="forbid", validate_default=True, defer_build=True
)

#: Canonical strict, frozen, no-extra-fields configuration that also prevents
#: Pydantic from echoing rejected input in validation errors. Use it for models
#: whose values can contain opaque or sensitive source identifiers. Like
#: :data:`STRICT_FROZEN_CONFIG` it defers schema construction to first use, so a
#: process pays for the validators it actually runs rather than for every
#: record it imports.
STRICT_FROZEN_HIDDEN_INPUT_CONFIG: ConfigDict = ConfigDict(
    strict=True,
    frozen=True,
    extra="forbid",
    validate_default=True,
    hide_input_in_errors=True,
    defer_build=True,
)

OPERATION_FILLED_BY_SCHEMA_KEY: Final = "x-cadrumo-filled-by"

SOURCE_DIRECTORY_DESCRIPTION: Final = (
    "The absolute folder a relative file path is read from. Leave it out when the path is absolute."
)
"""What the folder beside a document path is for, on every request that takes one."""


def host_filled_schema() -> dict[str, JsonValue]:
    """Mark a request field the desktop host supplies before submission."""
    return {OPERATION_FILLED_BY_SCHEMA_KEY: "host"}


def require_filled_by_annotation(value: object) -> None:
    """Refuse an unrecognised supplier rather than silently exposing its field."""
    if value != "host":
        raise ValueError(f"malformed {OPERATION_FILLED_BY_SCHEMA_KEY} annotation: expected 'host'")


__all__ = [
    "OPERATION_FILLED_BY_SCHEMA_KEY",
    "SOURCE_DIRECTORY_DESCRIPTION",
    "STRICT_FROZEN_CONFIG",
    "STRICT_FROZEN_HIDDEN_INPUT_CONFIG",
    "host_filled_schema",
    "require_filled_by_annotation",
]
