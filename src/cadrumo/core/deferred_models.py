"""Build named Pydantic models whose validators were deferred to their first use.

Most models are defined before the types they refer to, so Pydantic defers
building their validators until one is first needed. A process that serves a
person pays each of those builds inside the request that first touches the
model. Building every model up front would cost hundreds of megabytes per
process; building only the ones a known first request touches moves their cost
to a moment nobody waits on.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module

from pydantic import BaseModel


def build_deferred_models(models: Mapping[str, tuple[str, ...]]) -> int:
    """Build every named model, keyed by defining module, that is still deferred; return how many were built.

    Raises:
        TypeError: A name does not name a Pydantic model in its module.
    """
    built = 0
    for module_name, names in models.items():
        module = import_module(module_name)
        for name in names:
            model = getattr(module, name)
            if not (isinstance(model, type) and issubclass(model, BaseModel)):
                raise TypeError(f"{module_name}.{name} is not a Pydantic model")
            if not model.__pydantic_complete__ and model.model_rebuild(raise_errors=False):
                built += 1
    return built


__all__ = ["build_deferred_models"]
