"""Build named Pydantic models whose validators were deferred to their first use.

Most models are defined before the types they refer to, so Pydantic defers
building their validators until one is first needed. A process that serves a
person pays each of those builds inside the request that first touches the
model. Building every model up front would cost hundreds of megabytes per
process; building only the ones a known first request touches moves their cost
to a moment nobody waits on.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from importlib import import_module

from pydantic import BaseModel


@dataclass(frozen=True, slots=True)
class DeferredModels:
    """The named models of one defining module.

    Each declaration names its module literally, so the modules a caller can
    have imported form a finite set its source declares.
    """

    module: str
    names: tuple[str, ...]


def named_models(declarations: Iterable[DeferredModels]) -> Iterator[type[BaseModel]]:
    """Yield each declared model, in order.

    Raises:
        TypeError: A name does not name a Pydantic model in its module.
    """
    for declaration in declarations:
        module = import_module(declaration.module)
        for name in declaration.names:
            model: object = getattr(module, name)
            if not (isinstance(model, type) and issubclass(model, BaseModel)):
                raise TypeError(f"{declaration.module}.{name} is not a Pydantic model")
            yield model


def build_deferred_models(declarations: Iterable[DeferredModels]) -> int:
    """Build every declared model that is still deferred; return how many were built.

    Raises:
        TypeError: A name does not name a Pydantic model in its module.
    """
    return sum(
        1
        for model in named_models(declarations)
        if not model.__pydantic_complete__ and model.model_rebuild(raise_errors=False) is True
    )


__all__ = ["DeferredModels", "build_deferred_models", "named_models"]
