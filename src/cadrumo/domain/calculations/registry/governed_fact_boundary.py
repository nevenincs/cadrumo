"""Explicit-authority create, load, validate, serialize, and cache boundaries.

Models enforce structural invariants inside Pydantic or dataclass construction
without reaching for ambient governed-fact state. Governed-fact validation,
normalization, defaults, coded-token serialization, and projection caching
happen at explicit boundaries that take a required :class:`GovernedFactSource`
(such as :class:`~cadrumo.domain.calculations.registry.authority.PinnedAuthorityOperation`
or :class:`~cadrumo.domain.calculations.registry.governed_fact_scope.CandidateFactAuthority`).

This module provides the shared base primitives for those boundaries:

- :class:`GovernedFactValidated`: structural protocol for Pydantic models and
  dataclasses that validate or normalize themselves against an explicit
  authority.
- :func:`create_governed_model`, :func:`create_governed_dataclass`,
  :func:`load_governed_model`, :func:`load_governed_model_json`, and
  :func:`validate_governed_model`: explicit entry points that fill governed
  defaults, perform structural parsing, recursively validate nested governed
  models/dataclasses, and run model-level governed-fact checks.
- :func:`authority_context`, :func:`authority_from_context`,
  :func:`require_authority_from_context`, :func:`dump_governed_model`, and
  :func:`dump_governed_model_json`: explicit-authority serialization context
  helpers for coded enums and tokens.
- :class:`GovernedProjectionCache`, :func:`cache_for_authority`,
  :class:`GovernedValidationMemo`, and :func:`answer_for_authority_edition`:
  explicit-authority caches that never read ambient ``ContextVar`` state.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Callable, Hashable, Mapping
from dataclasses import Field, is_dataclass, replace
from dataclasses import fields as dataclass_fields
from datetime import date
from functools import wraps
from threading import RLock
from typing import ClassVar, Concatenate, Final, Literal, Protocol, Self, TypeIs, cast, runtime_checkable
from weakref import ReferenceType, ref

from pydantic import BaseModel

from ....core.errors.hierarchy import InternalInvariantError
from ....core.time.clock import today_madrid
from .facts.resolution import dated_facts_read_below_support
from .governed_fact_editions import answer_per_edition, governed_fact_edition_span
from .governed_fact_scope import GovernedFactSource

AUTHORITY_CONTEXT_KEY: Final[str] = "governed_fact_authority"
"""Canonical Pydantic context dictionary key carrying an explicit authority."""


type GovernedDefaultsProvider = Callable[[GovernedFactSource], Mapping[str, object]]
"""Callable deriving default field values from an explicit authority."""

type GovernedModelValidator[ModelT] = Callable[[ModelT, GovernedFactSource], ModelT | None]
"""Callable validating (and optionally normalizing) a constructed model."""

type GovernedTokenCoercer[TokenT] = Callable[[object, GovernedFactSource], TokenT]
"""Callable coercing or validating one raw token against an explicit authority."""


@runtime_checkable
class GovernedFactValidated(Protocol):
    """A model or dataclass that validates its governed facts against an explicit authority.

    Implementations return ``self`` when unchanged, or a normalized copy
    (e.g. via ``model_copy(update=...)`` or ``dataclasses.replace(...)``) when
    fields were projected or normalized against the authority.
    """

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate and optionally normalize governed-fact fields against ``authority``."""
        ...


def require_explicit_authority(authority: GovernedFactSource | None, *, subject: str) -> GovernedFactSource:
    """Return ``authority`` or fail closed when no explicit authority was supplied.

    Unlike ambient scope helpers, this function never reads ``ContextVar``
    state; a missing authority always raises :class:`InternalInvariantError`.
    """
    if authority is None:
        raise InternalInvariantError(f"{subject} requires an explicit GovernedFactSource")
    return authority


def authority_context(
    authority: GovernedFactSource,
    *,
    extra: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build a Pydantic validation/serialization context carrying ``authority``."""
    selected = require_explicit_authority(authority, subject="authority_context")
    context: dict[str, object] = dict(extra) if extra is not None else {}
    context[AUTHORITY_CONTEXT_KEY] = selected
    return context


class _DataclassInstance(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field[object]]]


def _is_dataclass_instance(candidate: object) -> TypeIs[_DataclassInstance]:
    return is_dataclass(candidate) and not isinstance(candidate, type)


def _is_governed_fact_source(candidate: object) -> TypeIs[GovernedFactSource]:
    """Return whether ``candidate`` satisfies the runtime ``GovernedFactSource`` surface."""
    return callable(getattr(candidate, "resolve_governed_fact", None)) and callable(
        getattr(candidate, "supported_filing_years", None)
    )


def _is_object_mapping(candidate: object) -> TypeIs[Mapping[object, object]]:
    return isinstance(candidate, Mapping)


def _is_string_mapping(candidate: object) -> TypeIs[Mapping[str, object]]:
    return _is_object_mapping(candidate) and all(isinstance(k, str) for k in candidate)


def _is_object_sequence(
    candidate: object,
) -> TypeIs[tuple[object, ...] | list[object] | frozenset[object] | set[object]]:
    return isinstance(candidate, (tuple, list, frozenset, set))


def authority_from_context(context: object) -> GovernedFactSource | None:
    """Extract an explicit :class:`GovernedFactSource` from Pydantic info context, or ``None``."""
    if context is None:
        return None
    if _is_object_mapping(context):
        candidate: object = context.get(AUTHORITY_CONTEXT_KEY)
        if _is_governed_fact_source(candidate):
            return candidate
        return None
    if _is_governed_fact_source(context):
        return context
    return None


def require_authority_from_context(context: object, *, subject: str) -> GovernedFactSource:
    """Extract an explicit :class:`GovernedFactSource` from Pydantic context, failing closed if absent."""
    found = authority_from_context(context)
    if found is None:
        raise InternalInvariantError(f"{subject} requires an explicit GovernedFactSource in Pydantic context")
    return found


def fill_governed_defaults(
    raw_fields: Mapping[str, object],
    *,
    authority: GovernedFactSource,
    defaults: GovernedDefaultsProvider | None,
) -> dict[str, object]:
    """Return a shallow copy of ``raw_fields`` with omitted keys filled from ``defaults(authority)``."""
    selected = require_explicit_authority(authority, subject="fill_governed_defaults")
    merged = dict(raw_fields)
    if defaults is None:
        return merged
    for key, value in defaults(selected).items():
        if key not in merged:
            merged[key] = value
    return merged


def _validate_mapping_children(
    value: Mapping[object, object],
    *,
    authority: GovernedFactSource,
) -> tuple[object, bool]:
    changed = False
    rebuilt: dict[object, object] = {}
    for key, item in value.items():
        new_key, key_changed = _validate_value_recursive(key, authority=authority)
        new_item, item_changed = _validate_value_recursive(item, authority=authority)
        if key_changed or item_changed:
            changed = True
        rebuilt[new_key] = new_item
    if not changed:
        return value, False
    return rebuilt, True


def _validate_sequence_children(
    value: tuple[object, ...] | list[object] | frozenset[object] | set[object],
    *,
    authority: GovernedFactSource,
) -> tuple[object, bool]:
    changed = False
    items: list[object] = []
    for item in value:
        new_item, item_changed = _validate_value_recursive(item, authority=authority)
        if item_changed:
            changed = True
        items.append(new_item)
    if not changed:
        return value, False
    if isinstance(value, tuple):
        return tuple(items), True
    if isinstance(value, list):
        return items, True
    if isinstance(value, frozenset):
        return frozenset(items), True
    return set(items), True


def _validate_pydantic_children(
    value: BaseModel,
    *,
    authority: GovernedFactSource,
) -> tuple[BaseModel, bool]:
    updates: dict[str, object] = {}
    for field_name in type(value).model_fields:
        current = getattr(value, field_name)
        updated, child_changed = _validate_value_recursive(current, authority=authority)
        if child_changed:
            updates[field_name] = updated
    if not updates:
        return value, False
    return value.model_copy(update=updates), True


def _validate_dataclass_children(
    value: _DataclassInstance,
    *,
    authority: GovernedFactSource,
) -> tuple[_DataclassInstance, bool]:
    updates: dict[str, object] = {}
    for dc_field in dataclass_fields(value):
        if not dc_field.init:
            continue
        current = getattr(value, dc_field.name)
        updated, child_changed = _validate_value_recursive(current, authority=authority)
        if child_changed:
            updates[dc_field.name] = updated
    if not updates:
        return value, False
    return replace(value, **updates), True


def _validate_value_recursive(
    value: object,
    *,
    authority: GovernedFactSource,
) -> tuple[object, bool]:
    if value is None or isinstance(value, (str, bytes, int, float, bool)):
        return value, False
    if isinstance(value, BaseModel):
        current_model, changed = _validate_pydantic_children(value, authority=authority)
        if isinstance(current_model, GovernedFactValidated):
            validated = current_model.validate_governed_facts(authority)
            if validated is not current_model:
                return validated, True
        return current_model, changed
    if _is_dataclass_instance(value):
        current_dc, changed = _validate_dataclass_children(value, authority=authority)
        if isinstance(current_dc, GovernedFactValidated):
            validated_dc = current_dc.validate_governed_facts(authority)
            if validated_dc is not current_dc:
                return validated_dc, True
        return current_dc, changed
    if _is_object_sequence(value):
        return _validate_sequence_children(value, authority=authority)
    if _is_object_mapping(value):
        return _validate_mapping_children(value, authority=authority)
    if isinstance(value, GovernedFactValidated):
        validated_leaf = value.validate_governed_facts(authority)
        return validated_leaf, validated_leaf is not value
    return value, False


def validate_governed_model[ModelT](
    instance: ModelT,
    *,
    authority: GovernedFactSource,
    validator: GovernedModelValidator[ModelT] | None = None,
    recursive: bool = True,
) -> ModelT:
    """Validate (and optionally normalize) ``instance`` against an explicit ``authority``.

    When ``recursive`` is true, nested :class:`pydantic.BaseModel` instances,
    dataclasses, and standard containers are validated bottom-up before
    ``instance``'s own :meth:`GovernedFactValidated.validate_governed_facts`
    and ``validator`` run.
    """
    selected = require_explicit_authority(authority, subject="validate_governed_model")
    current: ModelT = instance
    if recursive:
        validated_obj, _changed = _validate_value_recursive(current, authority=selected)
        # Cast rationale: recursive validation preserves the root model/dataclass type.
        current = cast("ModelT", validated_obj)  # nosemgrep: no-cast-in-domain-application
    elif isinstance(current, GovernedFactValidated):
        # Cast rationale: validate_governed_facts returns Self, preserving ModelT.
        current = cast("ModelT", current.validate_governed_facts(selected))  # nosemgrep: no-cast-in-domain-application
    if validator is not None:
        result = validator(current, selected)
        if result is not None:
            current = result
    return current


def create_governed_model[ModelT: BaseModel](
    model_type: type[ModelT],
    /,
    *,
    authority: GovernedFactSource,
    defaults: GovernedDefaultsProvider | None = None,
    validator: GovernedModelValidator[ModelT] | None = None,
    recursive: bool = True,
    **fields: object,
) -> ModelT:
    """Construct ``model_type`` structurally, then validate it against ``authority``."""
    selected = require_explicit_authority(authority, subject=f"create_governed_model({model_type.__name__})")
    merged = fill_governed_defaults(fields, authority=selected, defaults=defaults)
    instance = model_type.model_validate(merged)
    return validate_governed_model(instance, authority=selected, validator=validator, recursive=recursive)


def create_governed_dataclass[DataT](
    dataclass_type: type[DataT],
    /,
    *,
    authority: GovernedFactSource,
    defaults: GovernedDefaultsProvider | None = None,
    validator: GovernedModelValidator[DataT] | None = None,
    recursive: bool = True,
    **fields: object,
) -> DataT:
    """Construct a stdlib dataclass structurally, then validate it against ``authority``."""
    selected = require_explicit_authority(authority, subject=f"create_governed_dataclass({dataclass_type.__name__})")
    if not is_dataclass(dataclass_type):
        raise TypeError(f"{dataclass_type.__name__} is not a dataclass type")
    merged = fill_governed_defaults(fields, authority=selected, defaults=defaults)
    instance = dataclass_type(**merged)
    return validate_governed_model(instance, authority=selected, validator=validator, recursive=recursive)


def load_governed_model[ModelT: BaseModel](
    model_type: type[ModelT],
    data: object,
    *,
    authority: GovernedFactSource,
    defaults: GovernedDefaultsProvider | None = None,
    validator: GovernedModelValidator[ModelT] | None = None,
    recursive: bool = True,
    strict: bool | None = None,
) -> ModelT:
    """Load ``model_type`` from a Python object/mapping and validate against ``authority``."""
    selected = require_explicit_authority(authority, subject=f"load_governed_model({model_type.__name__})")
    payload = (
        fill_governed_defaults(data, authority=selected, defaults=defaults)
        if defaults is not None and _is_string_mapping(data)
        else data
    )
    instance = model_type.model_validate(payload, strict=strict)
    return validate_governed_model(instance, authority=selected, validator=validator, recursive=recursive)


def load_governed_model_json[ModelT: BaseModel](
    model_type: type[ModelT],
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    defaults: GovernedDefaultsProvider | None = None,
    validator: GovernedModelValidator[ModelT] | None = None,
    recursive: bool = True,
    strict: bool | None = None,
) -> ModelT:
    """Load ``model_type`` from JSON text/bytes and validate against ``authority``."""
    selected = require_explicit_authority(authority, subject=f"load_governed_model_json({model_type.__name__})")
    if defaults is not None:
        raw_obj: object = json.loads(payload)
        return load_governed_model(
            model_type,
            raw_obj,
            authority=selected,
            defaults=defaults,
            validator=validator,
            recursive=recursive,
            strict=strict,
        )
    instance = model_type.model_validate_json(payload, strict=strict)
    return validate_governed_model(instance, authority=selected, validator=validator, recursive=recursive)


def dump_governed_model(
    model: BaseModel,
    *,
    authority: GovernedFactSource,
    mode: Literal["python", "json"] = "python",
    by_alias: bool = False,
    exclude_none: bool = False,
) -> dict[str, object]:
    """Dump ``model`` with ``authority`` supplied explicitly in Pydantic serialization context."""
    selected = require_explicit_authority(authority, subject=f"dump_governed_model({type(model).__name__})")
    dumped = model.model_dump(
        mode=mode,
        by_alias=by_alias,
        exclude_none=exclude_none,
        context=authority_context(selected),
    )
    return {key: value for key, value in dumped.items()}


def dump_governed_model_json(
    model: BaseModel,
    *,
    authority: GovernedFactSource,
    by_alias: bool = False,
    exclude_none: bool = False,
    indent: int | None = None,
) -> str:
    """Serialize ``model`` to JSON with ``authority`` supplied explicitly in serialization context."""
    selected = require_explicit_authority(authority, subject=f"dump_governed_model_json({type(model).__name__})")
    return model.model_dump_json(
        by_alias=by_alias,
        exclude_none=exclude_none,
        indent=indent,
        context=authority_context(selected),
    )


def authority_cache_key(authority: GovernedFactSource) -> tuple[str, object]:
    """Return a stable cache partition key for ``authority``.

    Published :class:`PinnedAuthorityOperation` leases share one key per
    logical generation. Unpublished candidates and test fakes partition by
    object identity (paired with weakref liveness checks by cache holders).
    """
    from .authority import PinnedAuthorityOperation

    selected = require_explicit_authority(authority, subject="authority_cache_key")
    if isinstance(selected, PinnedAuthorityOperation):
        return ("generation", selected.generation.logical_generation)
    return ("instance", id(selected))


class GovernedProjectionCache[KeyT: Hashable, ValueT]:
    """Thread-safe bounded LRU cache partitioned by an explicit :class:`GovernedFactSource`.

    Published generations share immutable projections by logical generation.
    Unpublished candidates and custom sources are held weakly so completed
    generations are never retained and distinct candidates with identical
    unpublished digests never alias. Refusals are never cached.
    """

    def __init__(self, *, maxsize: int = 64) -> None:
        """Create a bounded LRU cache with at most ``maxsize`` entries."""
        if maxsize < 1:
            raise ValueError("projection cache size must be positive")
        self._maxsize = maxsize
        self._lock = RLock()
        self._entries: OrderedDict[tuple[object, ...], tuple[ReferenceType[GovernedFactSource] | None, ValueT]] = (
            OrderedDict()
        )

    def get_or_compute(
        self,
        authority: GovernedFactSource,
        key: KeyT,
        compute: Callable[[], ValueT],
    ) -> ValueT:
        """Return the cached projection for ``(authority, key)`` or compute and store it."""
        selected = require_explicit_authority(authority, subject="GovernedProjectionCache.get_or_compute")
        partition = authority_cache_key(selected)
        full_key: tuple[object, ...] = (partition, dated_facts_read_below_support(), key)
        with self._lock:
            cached = self._entries.get(full_key)
            if cached is not None:
                owner_ref, value = cached
                if owner_ref is None or owner_ref() is selected:
                    self._entries.move_to_end(full_key)
                    return value
                del self._entries[full_key]
        result = compute()
        owner_ref_to_store: ReferenceType[GovernedFactSource] | None = None
        if partition[0] == "instance":
            try:
                owner_ref_to_store = ref(selected)
            except TypeError:
                return result
        with self._lock:
            self._entries[full_key] = (owner_ref_to_store, result)
            self._entries.move_to_end(full_key)
            while len(self._entries) > self._maxsize:
                self._entries.popitem(last=False)
        return result

    def clear(self) -> None:
        """Drop every cached entry."""
        with self._lock:
            self._entries.clear()


def cache_for_authority[**P, R](
    *,
    maxsize: int = 64,
) -> Callable[[Callable[Concatenate[GovernedFactSource, P], R]], Callable[Concatenate[GovernedFactSource, P], R]]:
    """Decorate a projection whose first argument is an explicit :class:`GovernedFactSource`."""
    if maxsize < 1:
        raise ValueError("projection cache size must be positive")

    def decorate(
        function: Callable[Concatenate[GovernedFactSource, P], R],
    ) -> Callable[Concatenate[GovernedFactSource, P], R]:
        cache: GovernedProjectionCache[tuple[object, ...], R] = GovernedProjectionCache(maxsize=maxsize)

        @wraps(function)
        def projected(authority: GovernedFactSource, *args: P.args, **kwargs: P.kwargs) -> R:
            selected = require_explicit_authority(
                authority,
                subject=getattr(function, "__qualname__", type(function).__name__),
            )
            call_key: tuple[object, ...] = (args, tuple(sorted(kwargs.items())))
            return cache.get_or_compute(selected, call_key, lambda: function(selected, *args, **kwargs))

        return projected

    return decorate


class GovernedValidationMemo:
    """Explicit-authority per-pass memo for batch model/catalogue validation.

    Replaces ambient ``ContextVar`` validation passes: callers create one memo
    bound to a concrete :class:`GovernedFactSource`, pass it through a batch
    validation pass, and discard it when the pass finishes.
    """

    def __init__(self, authority: GovernedFactSource) -> None:
        """Bind a new validation memo to one explicit ``authority``."""
        self._authority = require_explicit_authority(authority, subject="GovernedValidationMemo")
        self._answers: dict[tuple[object, ...], object] = {}

    @property
    def authority(self) -> GovernedFactSource:
        """Return the pinned authority backing this validation memo."""
        return self._authority

    def answer_once[**P, R](self, projection: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
        """Return ``projection(*args, **kwargs)``, computed once per memo and civil day."""
        key: tuple[object, ...] = (
            projection,
            today_madrid(),
            args,
            tuple(sorted(kwargs.items())),
        )
        if key in self._answers:
            # Cast rationale: memo key includes the exact projection and arguments, preserving R.
            return cast("R", self._answers[key])  # nosemgrep: no-cast-in-domain-application
        answer = projection(*args, **kwargs)
        self._answers[key] = answer
        return answer

    def answer_once_per_edition[**P, R](
        self,
        facts: tuple[str, ...],
        projection: Callable[P, R],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """Return ``projection(*args, **kwargs)``, computed once per edition span of ``facts``."""
        dated = [value for value in (*args, *kwargs.values()) if isinstance(value, date)]
        span = governed_fact_edition_span(self._authority, facts, dated[0]) if len(dated) == 1 else None
        if span is None:
            return self.answer_once(projection, *args, **kwargs)
        key: tuple[object, ...] = (
            projection,
            today_madrid(),
            facts,
            span.first,
            tuple(span.first if isinstance(value, date) else value for value in args),
            tuple(sorted((name, span.first if isinstance(value, date) else value) for name, value in kwargs.items())),
        )
        if key in self._answers:
            # Cast rationale: memo key includes the exact projection and arguments, preserving R.
            return cast("R", self._answers[key])  # nosemgrep: no-cast-in-domain-application
        answer = projection(*args, **kwargs)
        self._answers[key] = answer
        return answer

    def clear(self) -> None:
        """Drop every memoized answer held by this pass."""
        self._answers.clear()


def answer_for_authority_edition[T](
    fact_ids: tuple[str, ...],
    projection: Callable[..., T],
    *args: Hashable,
    effective_date: date | None,
    authority: GovernedFactSource,
) -> T:
    """Explicit-authority sibling of :func:`answer_per_edition`.

    Requires a concrete ``authority`` and never reads ambient ``ContextVar`` state.
    """
    selected = require_explicit_authority(authority, subject="answer_for_authority_edition")
    return answer_per_edition(
        fact_ids,
        projection,
        *args,
        effective_date=effective_date,
        authority=selected,
    )


__all__ = [
    "AUTHORITY_CONTEXT_KEY",
    "GovernedDefaultsProvider",
    "GovernedFactValidated",
    "GovernedModelValidator",
    "GovernedProjectionCache",
    "GovernedTokenCoercer",
    "GovernedValidationMemo",
    "answer_for_authority_edition",
    "authority_cache_key",
    "authority_context",
    "authority_from_context",
    "cache_for_authority",
    "create_governed_dataclass",
    "create_governed_model",
    "dump_governed_model",
    "dump_governed_model_json",
    "fill_governed_defaults",
    "load_governed_model",
    "load_governed_model_json",
    "require_authority_from_context",
    "require_explicit_authority",
    "validate_governed_model",
]
