"""Explicit-authority create, load, validate, serialize, and cache boundaries.

Models enforce structural invariants inside Pydantic or dataclass construction
without reaching for ambient governed-fact state. Governed-fact validation,
normalization, defaults, coded-token serialization, and projection caching
happen at explicit boundaries that take a required :class:`GovernedFactSource`
(such as :class:`~cadrumo.domain.calculations.registry.authority.PinnedAuthorityOperation`
or :class:`~cadrumo.domain.calculations.registry.governed_fact_scope.CandidateFactAuthority`).

This module provides the shared base primitives for those boundaries:

- :func:`create_governed_model`, :func:`create_governed_dataclass`,
  :func:`load_governed_model`, :func:`load_governed_model_json`, and
  :func:`validate_governed_model`: explicit entry points that fill governed
  defaults, perform structural parsing, recursively validate nested governed
  models/dataclasses, and run model-level governed-fact checks.
- :func:`authority_context`, :func:`authority_from_context`, and
  :func:`dump_governed_model_json`: explicit-authority serialization context
  helpers for coded enums and tokens.
- :class:`GovernedProjectionCache`, :func:`cache_for_authority`,
  :class:`GovernedValidationMemo`, and :func:`answer_for_authority_edition`:
  explicit-authority caches that never read ambient ``ContextVar`` state.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Callable, Hashable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import Field, dataclass, is_dataclass, replace
from dataclasses import fields as dataclass_fields
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from functools import partial, wraps
from threading import RLock
from types import NoneType, UnionType
from typing import (
    TYPE_CHECKING,
    Annotated,
    ClassVar,
    Concatenate,
    Final,
    Literal,
    Protocol,
    TypeAliasType,
    TypeIs,
    Union,
    cast,
    get_args,
    get_origin,
)
from weakref import ReferenceType, ref

from pydantic import BaseModel

from ....core.errors.hierarchy import InternalInvariantError
from ....core.time.clock import MADRID_TZ, now
from .governed_fact_editions import answer_per_edition, governed_fact_edition_span

if TYPE_CHECKING:
    from .authority import PinnedAuthorityOperation
    from .governed_fact_scope import GovernedFactSource

AUTHORITY_CONTEXT_KEY: Final[str] = "governed_fact_authority"
"""Canonical Pydantic context dictionary key carrying an explicit authority."""

_PRIMITIVE_EXACT_TYPES: Final[frozenset[type[object]]] = frozenset(
    {
        NoneType,
        str,
        bytes,
        int,
        float,
        bool,
        Decimal,
        date,
        datetime,
    }
)
_SCALAR_ANNOTATION_TYPES: Final[frozenset[object]] = frozenset(
    {
        NoneType,
        str,
        bytes,
        int,
        float,
        bool,
        Decimal,
        date,
        datetime,
    }
)
_CLASS_PLAN_LIMIT: Final[int] = 1024
_ANNOTATION_PROOF_DEPTH: Final[int] = 16
# Containers whose items the walk would visit one by one; the annotation proves every item.
_PROVABLE_CONTAINER_ORIGINS: Final[frozenset[object]] = frozenset(
    {tuple, list, set, frozenset, dict, Mapping, Sequence, AbstractSet}
)


type GovernedDefaultsProvider = Callable[[GovernedFactSource], Mapping[str, object]]
"""Callable deriving default field values from an explicit authority."""

type GovernedModelValidator[ModelT] = Callable[[ModelT, GovernedFactSource], ModelT | None]
"""Callable validating (and optionally normalizing) a constructed model."""

type GovernedTokenCoercer[TokenT] = Callable[[object, GovernedFactSource], TokenT]
"""Callable coercing or validating one raw token against an explicit authority."""

type _ValidateMethod = Callable[[object, GovernedFactSource], object]


class _DataclassInstance(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field[object]]]


@dataclass(frozen=True, slots=True)
class _ModelPlan:
    """Cached per-class traversal plan avoiding repeated reflection and Protocol checks."""

    kind: Literal["noop", "pydantic", "dataclass", "leaf_validated"]
    fields: tuple[str, ...]
    validate_method: _ValidateMethod | None


_CLASS_PLANS: dict[type[object], _ModelPlan] = {}
_pinned_op_type: type[PinnedAuthorityOperation] | None = None


def _pinned_operation_type() -> type[PinnedAuthorityOperation]:
    global _pinned_op_type
    resolved = _pinned_op_type
    if resolved is None:
        from .authority import PinnedAuthorityOperation

        resolved = PinnedAuthorityOperation
        _pinned_op_type = resolved
    return resolved


def _is_scalar_only_annotation(annotation: object) -> bool:
    """Return True only when ``annotation`` provably holds nothing the governed walk validates.

    That is a primitive scalar, an enumeration whose members fix its class and which declares no
    governed validation, a ``Literal``, or a union, ``Annotated``, ``NewType``, type alias or
    tuple, set, list or mapping built only of those. A model or dataclass annotation is never
    proven: an instance may be a subclass that declares its own validation, so the walk visits it.
    """
    return _holds_no_governed_value(annotation, depth=0)


def _holds_no_governed_value(annotation: object, *, depth: int) -> bool:
    if depth > _ANNOTATION_PROOF_DEPTH:
        return False
    try:
        if annotation in _SCALAR_ANNOTATION_TYPES:
            return True
    except TypeError:
        return False
    if isinstance(annotation, type):
        return (
            issubclass(annotation, Enum)
            and len(annotation.__members__) > 0
            and _extract_validate_method(annotation) is None
        )
    if isinstance(annotation, TypeAliasType):
        return _holds_no_governed_value(annotation.__value__, depth=depth + 1)
    supertype: object = getattr(annotation, "__supertype__", None)
    if supertype is not None:
        return _holds_no_governed_value(supertype, depth=depth + 1)
    origin = get_origin(annotation)
    if origin is Literal:
        return True
    args = get_args(annotation)
    if origin is Annotated:
        return bool(args) and _holds_no_governed_value(args[0], depth=depth + 1)
    if origin is UnionType or origin is Union or origin in _PROVABLE_CONTAINER_ORIGINS:
        return bool(args) and all(arg is Ellipsis or _holds_no_governed_value(arg, depth=depth + 1) for arg in args)
    return False


def _extract_validate_method(cls: type[object]) -> _ValidateMethod | None:
    method: object = getattr(cls, "validate_governed_facts", None)
    if callable(method):
        # Cast rationale: governed models expose (self, authority) -> Self.
        return cast("_ValidateMethod", method)  # nosemgrep: no-cast-in-domain-application
    return None


def _build_class_plan(cls: type[object]) -> _ModelPlan:
    validate_method = _extract_validate_method(cls)
    if issubclass(cls, BaseModel):
        traversable = tuple(
            name
            for name, field_info in cls.model_fields.items()
            if not _is_scalar_only_annotation(field_info.annotation)
        )
        return _ModelPlan(kind="pydantic", fields=traversable, validate_method=validate_method)
    if is_dataclass(cls):
        init_fields = tuple(dc_field.name for dc_field in dataclass_fields(cls) if dc_field.init)
        return _ModelPlan(kind="dataclass", fields=init_fields, validate_method=validate_method)
    if issubclass(cls, Enum):
        if validate_method is None:
            return _ModelPlan(kind="noop", fields=(), validate_method=None)
        return _ModelPlan(kind="leaf_validated", fields=(), validate_method=validate_method)
    if validate_method is not None:
        return _ModelPlan(kind="leaf_validated", fields=(), validate_method=validate_method)
    return _ModelPlan(kind="noop", fields=(), validate_method=None)


def _class_plan_for(cls: type[object]) -> _ModelPlan:
    plan = _CLASS_PLANS.get(cls)
    if plan is not None:
        return plan
    plan = _build_class_plan(cls)
    if len(_CLASS_PLANS) >= _CLASS_PLAN_LIMIT:
        _CLASS_PLANS.clear()
    _CLASS_PLANS[cls] = plan
    return plan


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
    if extra is None:
        return {AUTHORITY_CONTEXT_KEY: selected}
    context: dict[str, object] = dict(extra)
    context[AUTHORITY_CONTEXT_KEY] = selected
    return context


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
    if not value:
        return value, False
    rebuilt: dict[object, object] | None = None
    for key, item in value.items():
        new_key, key_changed = _validate_value_recursive(key, authority=authority)
        new_item, item_changed = _validate_value_recursive(item, authority=authority)
        if rebuilt is not None:
            rebuilt[new_key] = new_item
        elif key_changed or item_changed:
            rebuilt = {}
            for prev_k, prev_v in value.items():
                if prev_k is key:
                    break
                rebuilt[prev_k] = prev_v
            rebuilt[new_key] = new_item
    if rebuilt is None:
        return value, False
    return rebuilt, True


def _validate_sequence_children(
    value: tuple[object, ...] | list[object] | frozenset[object] | set[object],
    *,
    authority: GovernedFactSource,
) -> tuple[object, bool]:
    if not value:
        return value, False
    if isinstance(value, (tuple, list)):
        rebuilt: list[object] | None = None
        for idx, item in enumerate(value):
            new_item, item_changed = _validate_value_recursive(item, authority=authority)
            if rebuilt is not None:
                rebuilt.append(new_item)
            elif item_changed:
                rebuilt = list(value[:idx])
                rebuilt.append(new_item)
        if rebuilt is None:
            return value, False
        return (tuple(rebuilt), True) if isinstance(value, tuple) else (rebuilt, True)
    changed = False
    items: list[object] = []
    for item in value:
        new_item, item_changed = _validate_value_recursive(item, authority=authority)
        if item_changed:
            changed = True
        items.append(new_item)
    if not changed:
        return value, False
    return (frozenset(items), True) if isinstance(value, frozenset) else (set(items), True)


def _validated_child_updates(
    value: object,
    *,
    fields: tuple[str, ...],
    authority: GovernedFactSource,
) -> dict[str, object] | None:
    updates: dict[str, object] | None = None
    for field_name in fields:
        current: object = getattr(value, field_name)
        current_type = type(current)
        # An empty tuple holds nothing to walk; a stored row carries several, and
        # each otherwise took the whole recursive dispatch to come back unchanged.
        if current_type in _PRIMITIVE_EXACT_TYPES or (current_type is tuple and not current):
            continue
        updated, child_changed = _validate_value_recursive(current, authority=authority)
        if child_changed:
            if updates is None:
                updates = {}
            updates[field_name] = updated
    return updates


def _validate_pydantic_children(
    value: BaseModel,
    *,
    fields: tuple[str, ...],
    authority: GovernedFactSource,
) -> tuple[BaseModel, bool]:
    if not fields:
        return value, False
    updates = _validated_child_updates(value, fields=fields, authority=authority)
    if updates is None:
        return value, False
    return value.model_copy(update=updates), True


def _validate_dataclass_children(
    value: _DataclassInstance,
    *,
    fields: tuple[str, ...],
    authority: GovernedFactSource,
) -> tuple[_DataclassInstance, bool]:
    if not fields:
        return value, False
    updates = _validated_child_updates(value, fields=fields, authority=authority)
    if updates is None:
        return value, False
    return replace(value, **updates), True


@dataclass(slots=True, eq=False)
class _PublicWalk:
    """One admitted public object, held so its identity stays its own, and whether a walk of it passed."""

    value: object
    clean: bool = False


class PublicWalkMemo:
    """Public registry objects whose governed walk under one governed-fact owner is not repeated once passed.

    The validated members of saved registry snapshots are shared objects: every
    stored body and revision of one registry revision holds the same member,
    and the recursive walk visited each of them again for every holder. Only
    an object a holder of public registry content admits is remembered, by
    identity, and only for the owner it was admitted under; taxpayer data is
    never admitted. The memo holds each admitted object, so its identity
    cannot pass to another object while it is remembered, and releases
    everything held for an owner with that owner.

    An object counts as walked once a walk of it under its owner returned the
    very object unchanged. A refusal or a replacement is never remembered, so
    it is walked again; an equal object that is not the very same is walked as
    any other. Registry content is validated against the owner's governed
    facts alone, never the run date, so a passed walk holds for the owner's
    lifetime.
    """

    __slots__ = ("_lock", "owners")

    def __init__(self) -> None:
        """Start with nothing admitted."""
        self.owners: dict[int, tuple[ReferenceType[GovernedFactSource], dict[int, _PublicWalk]]] = {}
        self._lock = RLock()

    def admit(self, authority: GovernedFactSource, value: object) -> None:
        """Remember the walk of the public object ``value`` under ``authority`` once it passes."""
        key = id(authority)
        with self._lock:
            held = self.owners.get(key)
            if held is None or held[0]() is not authority:
                try:
                    reference = ref(authority, partial(self._release, key))
                except TypeError:
                    return
                walks: dict[int, _PublicWalk] = {}
                held = (reference, walks)
                self.owners[key] = held
            held[1].setdefault(id(value), _PublicWalk(value=value))

    def admitted(self, value: object, authority: GovernedFactSource) -> _PublicWalk | None:
        """The admission of the very object ``value`` under ``authority``, if any."""
        held = self.owners.get(id(authority))
        if held is None or held[0]() is not authority:
            return None
        walk = held[1].get(id(value))
        return walk if walk is not None and walk.value is value else None

    def _release(self, key: int, reference: ReferenceType[GovernedFactSource]) -> None:
        # Runs inside garbage collection on any thread, so it must not wait for the lock.
        held = self.owners.get(key)
        if held is not None and held[0] is reference:
            self.owners.pop(key, None)


PUBLIC_WALKS = PublicWalkMemo()


def _validate_value_recursive(
    value: object,
    *,
    authority: GovernedFactSource,
) -> tuple[object, bool]:
    if type(value) in _PRIMITIVE_EXACT_TYPES:
        return value, False
    if PUBLIC_WALKS.owners:
        walk = PUBLIC_WALKS.admitted(value, authority)
        if walk is not None:
            if walk.clean:
                return value, False
            walked = _walked_value(value, authority=authority)
            if walked[0] is value and not walked[1]:
                walk.clean = True
            return walked
    return _walked_value(value, authority=authority)


def _walked_value(
    value: object,
    *,
    authority: GovernedFactSource,
) -> tuple[object, bool]:
    val_type = type(value)
    if val_type is tuple or val_type is list or val_type is frozenset or val_type is set:
        if _is_object_sequence(value):
            return _validate_sequence_children(value, authority=authority)
        return value, False
    if val_type is dict:
        if _is_object_mapping(value):
            return _validate_mapping_children(value, authority=authority)
        return value, False
    plan = _class_plan_for(val_type)
    if plan.kind == "noop":
        if _is_object_sequence(value):
            return _validate_sequence_children(value, authority=authority)
        if _is_object_mapping(value):
            return _validate_mapping_children(value, authority=authority)
        return value, False
    if plan.kind == "pydantic" and isinstance(value, BaseModel):
        current_model, changed = _validate_pydantic_children(value, fields=plan.fields, authority=authority)
        if plan.validate_method is not None:
            validated = plan.validate_method(current_model, authority)
            if validated is not current_model:
                return validated, True
        return current_model, changed
    if plan.kind == "dataclass" and _is_dataclass_instance(value):
        current_dc, changed = _validate_dataclass_children(value, fields=plan.fields, authority=authority)
        if plan.validate_method is not None:
            validated_dc = plan.validate_method(current_dc, authority)
            if validated_dc is not current_dc:
                return validated_dc, True
        return current_dc, changed
    if plan.validate_method is not None:
        validated_leaf = plan.validate_method(value, authority)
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
    ``instance``'s own ``validate_governed_facts``
    and ``validator`` run.
    """
    selected = require_explicit_authority(authority, subject="validate_governed_model")
    current: ModelT = instance
    if recursive:
        validated_obj, _changed = _validate_value_recursive(current, authority=selected)
        # Cast rationale: recursive validation preserves the root model/dataclass type.
        current = cast("ModelT", validated_obj)  # nosemgrep: no-cast-in-domain-application
    else:
        plan = _class_plan_for(type(current))
        if plan.validate_method is not None:
            # Cast rationale: validate_governed_facts returns Self, preserving ModelT.
            current = cast(
                "ModelT", plan.validate_method(current, selected)
            )  # nosemgrep: no-cast-in-domain-application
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
    extra_context: Mapping[str, object] | None = None,
    **fields: object,
) -> ModelT:
    """Construct ``model_type`` structurally, then validate it against ``authority``."""
    selected = require_explicit_authority(authority, subject=f"create_governed_model({model_type.__name__})")
    merged = fill_governed_defaults(fields, authority=selected, defaults=defaults)
    instance = model_type.model_validate(merged, context=authority_context(selected, extra=extra_context))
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
    extra_context: Mapping[str, object] | None = None,
) -> ModelT:
    """Load ``model_type`` from a Python object/mapping and validate against ``authority``."""
    selected = require_explicit_authority(authority, subject=f"load_governed_model({model_type.__name__})")
    payload = (
        fill_governed_defaults(data, authority=selected, defaults=defaults)
        if defaults is not None and _is_string_mapping(data)
        else data
    )
    instance = model_type.model_validate(
        payload, strict=strict, context=authority_context(selected, extra=extra_context)
    )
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
    extra_context: Mapping[str, object] | None = None,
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
            extra_context=extra_context,
        )
    instance = model_type.model_validate_json(
        payload,
        strict=strict,
        context=authority_context(selected, extra=extra_context),
    )
    return validate_governed_model(instance, authority=selected, validator=validator, recursive=recursive)


def dump_governed_model_json(
    model: BaseModel,
    *,
    authority: GovernedFactSource,
    by_alias: bool = False,
    exclude_none: bool = False,
    indent: int | None = None,
    extra_context: Mapping[str, object] | None = None,
) -> str:
    """Serialize ``model`` to JSON with ``authority`` supplied explicitly in serialization context."""
    selected = require_explicit_authority(authority, subject=f"dump_governed_model_json({type(model).__name__})")
    return model.model_dump_json(
        by_alias=by_alias,
        exclude_none=exclude_none,
        indent=indent,
        context=authority_context(selected, extra=extra_context),
    )


def authority_cache_key(authority: GovernedFactSource) -> tuple[str, object]:
    """Return a stable cache partition key for ``authority``.

    Published :class:`PinnedAuthorityOperation` leases share one key per
    logical generation. Unpublished candidates and test fakes partition by
    object identity (paired with weakref liveness checks by cache holders).
    """
    selected = require_explicit_authority(authority, subject="authority_cache_key")
    if isinstance(selected, _pinned_operation_type()):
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
        if isinstance(selected, _pinned_operation_type()):
            return selected.remembered_answer((self, key), lambda: self._get_or_compute(selected, key, compute))
        return self._get_or_compute(selected, key, compute)

    def _get_or_compute(
        self,
        selected: GovernedFactSource,
        key: KeyT,
        compute: Callable[[], ValueT],
    ) -> ValueT:
        is_pinned = isinstance(selected, _pinned_operation_type())
        owner_key: object = selected.generation.logical_generation if is_pinned else id(selected)
        full_key: tuple[object, ...] = (owner_key, key)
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
        if not is_pinned:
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
        subject = getattr(function, "__qualname__", type(function).__name__)

        @wraps(function)
        def projected(authority: GovernedFactSource, *args: P.args, **kwargs: P.kwargs) -> R:
            selected = require_explicit_authority(authority, subject=subject)
            call_key: tuple[object, ...] = (args, tuple(sorted(kwargs.items()))) if kwargs else args
            return cache.get_or_compute(selected, call_key, lambda: function(selected, *args, **kwargs))

        return projected

    return decorate


def _find_single_date(args: tuple[object, ...], kwargs: Mapping[str, object]) -> date | None:
    """Return the sole ``date`` argument across ``args``/``kwargs``, or ``None`` if 0 or >1."""
    found: date | None = None
    for value in args:
        if isinstance(value, date):
            if found is not None:
                return None
            found = value
    if kwargs:
        for value in kwargs.values():
            if isinstance(value, date):
                if found is not None:
                    return None
                found = value
    return found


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
        self._span_cache: dict[tuple[tuple[str, ...], date], date | None] = {}
        self._civil_day: tuple[datetime, datetime, date] | None = None

    @property
    def authority(self) -> GovernedFactSource:
        """Return the pinned authority backing this validation memo."""
        return self._authority

    def _today(self) -> date:
        # Every question of a pass asks the Madrid civil date; the instants that
        # open and close the date last asked answer most of them without a
        # time-zone conversion, and any instant outside them asks afresh.
        instant = now()
        held = self._civil_day
        if held is not None and held[0] <= instant < held[1]:
            return held[2]
        day = instant.astimezone(MADRID_TZ).date()
        self._civil_day = (
            datetime.combine(day, time(), MADRID_TZ).astimezone(UTC),
            datetime.combine(day + timedelta(days=1), time(), MADRID_TZ).astimezone(UTC),
            day,
        )
        return day

    def _span_first(self, facts: tuple[str, ...], coordinate: date) -> date | None:
        span_key = (facts, coordinate)
        if span_key in self._span_cache:
            return self._span_cache[span_key]
        span = governed_fact_edition_span(self._authority, facts, coordinate)
        first = None if span is None else span.first
        self._span_cache[span_key] = first
        return first

    def answer_once[**P, R](self, projection: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
        """Return ``projection(*args, **kwargs)``, computed once per memo and civil day."""
        today = self._today()
        key: tuple[object, ...] = (
            (projection, today, args, tuple(sorted(kwargs.items()))) if kwargs else (projection, today, args)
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
        coordinate = _find_single_date(args, kwargs)
        if coordinate is None:
            return self.answer_once(projection, *args, **kwargs)
        span_first = self._span_first(facts, coordinate)
        if span_first is None:
            return self.answer_once(projection, *args, **kwargs)
        today = self._today()
        norm_args = tuple(span_first if isinstance(value, date) else value for value in args)
        key: tuple[object, ...] = (
            (
                projection,
                today,
                facts,
                span_first,
                norm_args,
                tuple(
                    sorted((name, span_first if isinstance(value, date) else value) for name, value in kwargs.items())
                ),
            )
            if kwargs
            else (projection, today, facts, span_first, norm_args)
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
        self._span_cache.clear()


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
    "dump_governed_model_json",
    "fill_governed_defaults",
    "load_governed_model",
    "load_governed_model_json",
    "require_explicit_authority",
    "validate_governed_model",
]
