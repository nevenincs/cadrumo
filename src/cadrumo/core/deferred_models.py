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
from types import ModuleType

from pydantic import BaseModel


@dataclass(frozen=True, slots=True)
class DeferredModels:
    """The named models of one defining module.

    Each declaration names its module literally; the layer that declares it
    imports it, so this module depends on none of them.
    """

    module: str
    names: tuple[str, ...]


def named_models(loaded: Iterable[tuple[ModuleType, tuple[str, ...]]]) -> Iterator[type[BaseModel]]:
    """Yield each named model of each imported defining module, in order.

    Raises:
        TypeError: A name does not name a Pydantic model in its module.
    """
    for module, names in loaded:
        for name in names:
            model: object = getattr(module, name)
            if not (isinstance(model, type) and issubclass(model, BaseModel)):
                raise TypeError(f"{module.__name__}.{name} is not a Pydantic model")
            yield model


def build_deferred_models(loaded: Iterable[tuple[ModuleType, tuple[str, ...]]]) -> int:
    """Build every named model that is still deferred; return how many were built.

    Raises:
        TypeError: A name does not name a Pydantic model in its module.
    """
    return sum(
        1
        for model in named_models(loaded)
        if not model.__pydantic_complete__ and model.model_rebuild(raise_errors=False) is True
    )


__all__ = ["DeferredModels", "build_deferred_models", "named_models"]
