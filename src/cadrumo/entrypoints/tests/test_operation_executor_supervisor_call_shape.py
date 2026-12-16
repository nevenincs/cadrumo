"""Every registered executor accepts exactly the call the operation supervisor makes.

The supervisor calls ``executor.execute(request, context)`` and, on owner
recovery, ``executor.resume(request, checkpoint, context)``. The executor
protocols are structural and the registry holds executors as their declared
types, so a type checker does not see an executor whose entry grew a required
parameter: every call to that operation then fails with a ``TypeError``. This
binds each production executor's entry to the supervisor's call shape.
"""

from __future__ import annotations

import inspect

import pytest

from cadrumo.application.operations.operation_definition import OperationDefinition
from cadrumo.application.operations.owner import OperationResumableExecutor

from ..operation_composition import build_production_operation_registry

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _call_shape_refusal(definition: OperationDefinition) -> str | None:
    executor_type = definition.executor_factory.executor_type
    request, checkpoint, context = object(), object(), object()
    entries = [("execute", (request, context))]
    if issubclass(executor_type, OperationResumableExecutor):
        entries.append(("resume", (request, checkpoint, context)))
    for name, arguments in entries:
        entry = inspect.getattr_static(executor_type, name)
        if not inspect.iscoroutinefunction(entry):
            return f"{executor_type.__qualname__}.{name} is not a coroutine function"
        try:
            inspect.signature(entry).bind(executor_type, *arguments)
        except TypeError as refused:
            return f"{executor_type.__qualname__}.{name}: {refused}"
    return None


def test_every_registered_executor_entry_binds_the_supervisor_call() -> None:
    definitions = build_production_operation_registry().definitions
    refusals = {
        definition.definition_id: refusal
        for definition in definitions
        if (refusal := _call_shape_refusal(definition)) is not None
    }

    assert definitions
    assert refusals == {}, refusals
