"""Closed, frontend-only navigation contracts for the TUI root.

The root owns route composition.  It receives truthful admission outcomes and
screen factories from its caller; this module does not read application state,
perform I/O, translate labels, or import a concrete destination screen.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal, Protocol, Self, cast, runtime_checkable

from pydantic import BaseModel, model_validator
from textual.screen import Screen

from ...application.operator_actions.projection import ActionArgumentSnapshot
from ...application.search.workbench import (
    WorkbenchDestinationAdmission,
    WorkbenchDestinationAdmissionState,
    WorkbenchSearchResult,
    require_admission_reason_matches_state,
)
from ...core.errors.hierarchy import CadrumoError, pydantic_validation_boundary
from ...core.hex import Hex64Str
from ...core.identifier_grammar import NamespacedId
from ...core.models import STRICT_FROZEN_CONFIG
from .destination_alias import closed_destination_ids

type TuiDestinationIdV1 = Literal[
    "workbench.home",
    "workbench.ledger",
    "workbench.withholding",
    "workbench.censo",
    "workbench.operaciones_vinculadas",
    "workbench.declarations",
    "workbench.aeat_sync",
    "workbench.operations",
    "workbench.installation",
    "workbench.reference",
    "workbench.profile",
]
"""The closed route identities admitted by the TUI shell."""

type TuiDestinationLabelKeyV1 = Literal[
    "tui.destination.home",
    "tui.destination.ledger",
    "tui.destination.withholding",
    "tui.destination.censo",
    "tui.destination.operaciones_vinculadas",
    "tui.destination.declarations",
    "tui.destination.aeat_sync",
    "tui.destination.operations",
    "tui.destination.installation",
    "tui.destination.reference",
    "tui.destination.profile",
]
"""Stable locale keys, not display strings."""

type TuiDestinationZoneV1 = Literal["primary", "account"]


class NavigationContractError(CadrumoError):
    """Base error for an invalid or non-admittable navigation contract."""


class UnknownDestinationError(NavigationContractError):
    """Raised when a destination is outside the closed catalogue."""


class DestinationAdmissionError(NavigationContractError):
    """Raised when an admission does not match the route it claims."""


class DestinationUnavailableError(NavigationContractError):
    """Raised when navigation tries to open a non-available route."""


class UnresolvedActionCandidateError(NavigationContractError):
    """Raised when a search action candidate has no catalogue declaration."""


class DestinationFactoryError(NavigationContractError):
    """Raised when a route cannot produce a valid Textual screen."""


class TuiDestinationDescriptorV1(BaseModel):
    """Static metadata for one shell destination."""

    model_config = STRICT_FROZEN_CONFIG

    destination: TuiDestinationIdV1
    label_key: TuiDestinationLabelKeyV1
    zone: TuiDestinationZoneV1


class TuiDestinationAdmissionV1(BaseModel):
    """Truthful, explicit admission for one closed destination.

    The state enum is owned by the S368 workbench projection.  Reusing it
    keeps search results and shell routing on one vocabulary for unavailable,
    stale, locked, and never-captured destinations.
    """

    model_config = STRICT_FROZEN_CONFIG

    destination: TuiDestinationIdV1
    state: WorkbenchDestinationAdmissionState
    reason_code: NamespacedId | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _reason_matches_state(self) -> Self:
        require_admission_reason_matches_state(self.state, self.reason_code)
        return self

    @classmethod
    def from_workbench(cls, admission: WorkbenchDestinationAdmission) -> Self:
        """Adapt the S368 search admission without widening its state set."""
        return cls(
            destination=cast(TuiDestinationIdV1, admission.destination),
            state=admission.state,
            reason_code=admission.reason_code,
        )


class TuiFocusIdentityV1(BaseModel):
    """A stable semantic focus address independent of rendered row position."""

    model_config = STRICT_FROZEN_CONFIG

    destination: TuiDestinationIdV1
    semantic_key: NamespacedId
    restore_token: Hex64Str | None = None


class TuiNavigationTargetV1(BaseModel):
    """A destination plus the semantic focus to restore after mounting it."""

    model_config = STRICT_FROZEN_CONFIG

    destination: TuiDestinationIdV1
    focus: TuiFocusIdentityV1
    action_candidate_id: NamespacedId | None = None
    #: Arguments a served way out already holds, for the form the destination opens on.
    request_prefill: tuple[ActionArgumentSnapshot, ...] = ()

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _focus_belongs_to_destination(self) -> Self:
        if self.focus.destination != self.destination:
            raise ValueError("navigation target focus must belong to its destination")
        return self


class TuiScreenContextV1(BaseModel):
    """Immutable context handed to an injected destination screen factory."""

    model_config = STRICT_FROZEN_CONFIG

    destination: TuiDestinationIdV1
    focus: TuiFocusIdentityV1 | None = None
    action_candidate_id: NamespacedId | None = None
    #: Arguments a served way out already holds, for the form the destination opens on.
    request_prefill: tuple[ActionArgumentSnapshot, ...] = ()

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _focus_belongs_to_destination(self) -> Self:
        if self.focus is not None and self.focus.destination != self.destination:
            raise ValueError("screen context focus must belong to its destination")
        return self


@runtime_checkable
class TuiScreenFactoryV1(Protocol):
    """Build one host-agnostic Textual screen from an admitted context."""

    def __call__(self, context: TuiScreenContextV1, /) -> Screen[None]:
        """Return the screen for the already-admitted route."""
        ...


@runtime_checkable
class TuiLeaveGuardV1(Protocol):
    """A mounted screen that can refuse to be removed while it awaits work it must not abandon.

    Removing a screen unmounts it, and unmounting cancels the workers it is
    awaiting. A write cancelled after submission still settles, but nobody sees
    how, and a retry may repeat it. So every root path that pops, replaces or
    swaps the destination, or ends the session at the operator's request, asks
    each screen it would remove first. Only an end the runtime forces, such as
    an expired or lost session, is not asked: it cannot be refused.
    """

    def refuse_leaving(self) -> bool:
        """Say on screen why it cannot be left yet and return ``True``, or return ``False`` when it can."""
        ...


def _validate_screen_factory(factory: object) -> TuiScreenFactoryV1:
    """Admit only callables that accept one positional screen context."""
    if not callable(factory):
        raise DestinationFactoryError("a screen factory must be callable")
    try:
        signature = inspect.signature(factory)
    except (TypeError, ValueError) as error:
        raise DestinationFactoryError("screen factory signature cannot be inspected") from error
    try:
        signature.bind(object())
    except TypeError as error:
        raise DestinationFactoryError("screen factory must accept one positional context") from error
    return cast(TuiScreenFactoryV1, factory)


class TuiActionCandidateV1(BaseModel):
    """A declared action candidate that a result may refer to."""

    model_config = STRICT_FROZEN_CONFIG

    action_candidate_id: NamespacedId
    destination: TuiDestinationIdV1
    #: The locale key of the name the palette lists the candidate under, when the destination names it.
    label_key: str | None = None


@dataclass(frozen=True, slots=True)
class TuiDestinationRouteV1:
    """One descriptor, admission, optional factory, and admitted actions."""

    descriptor: TuiDestinationDescriptorV1
    admission: TuiDestinationAdmissionV1
    factory: TuiScreenFactoryV1 | None = None
    action_candidates: tuple[TuiActionCandidateV1, ...] = ()

    def __post_init__(self) -> None:
        """Enforce route/admission/factory/action consistency."""
        _validate_canonical_route_descriptor(self.descriptor)
        _validate_route_admission_identity(self.descriptor, self.admission)
        _validate_route_factory_state(self.admission, self.factory)
        _validate_unavailable_route_state(self.admission, self.factory, self.action_candidates)
        _validate_route_action_candidates(self.descriptor, self.action_candidates)

    def action_candidate(self, action_candidate_id: str) -> TuiActionCandidateV1:
        """Resolve one action candidate declared by this route."""
        for candidate in self.action_candidates:
            if candidate.action_candidate_id == action_candidate_id:
                return candidate
        raise UnresolvedActionCandidateError(f"unknown action candidate: {action_candidate_id!r}")


def declared_destination_ids() -> frozenset[str]:
    """Return the destination set from the closed type alias."""
    return closed_destination_ids(TuiDestinationIdV1)


TUI_DESTINATION_CATALOGUE: Final[tuple[TuiDestinationDescriptorV1, ...]] = (
    TuiDestinationDescriptorV1(destination="workbench.home", label_key="tui.destination.home", zone="primary"),
    TuiDestinationDescriptorV1(destination="workbench.ledger", label_key="tui.destination.ledger", zone="primary"),
    TuiDestinationDescriptorV1(
        destination="workbench.withholding", label_key="tui.destination.withholding", zone="primary"
    ),
    TuiDestinationDescriptorV1(destination="workbench.censo", label_key="tui.destination.censo", zone="primary"),
    TuiDestinationDescriptorV1(
        destination="workbench.operaciones_vinculadas",
        label_key="tui.destination.operaciones_vinculadas",
        zone="primary",
    ),
    TuiDestinationDescriptorV1(
        destination="workbench.declarations",
        label_key="tui.destination.declarations",
        zone="primary",
    ),
    TuiDestinationDescriptorV1(
        destination="workbench.aeat_sync", label_key="tui.destination.aeat_sync", zone="primary"
    ),
    TuiDestinationDescriptorV1(
        destination="workbench.operations", label_key="tui.destination.operations", zone="primary"
    ),
    TuiDestinationDescriptorV1(
        destination="workbench.installation", label_key="tui.destination.installation", zone="primary"
    ),
    TuiDestinationDescriptorV1(
        destination="workbench.reference", label_key="tui.destination.reference", zone="primary"
    ),
    TuiDestinationDescriptorV1(destination="workbench.profile", label_key="tui.destination.profile", zone="account"),
)
"""The static, localized-key-only destination catalogue."""


_DESCRIPTORS_BY_ID: Mapping[str, TuiDestinationDescriptorV1] = MappingProxyType(
    {descriptor.destination: descriptor for descriptor in TUI_DESTINATION_CATALOGUE}
)


def _validate_canonical_route_descriptor(descriptor: TuiDestinationDescriptorV1) -> None:
    """Require route metadata to be one of the immutable catalogue entries."""
    canonical_descriptor = _DESCRIPTORS_BY_ID.get(descriptor.destination)
    if canonical_descriptor is None or descriptor != canonical_descriptor:
        raise NavigationContractError("route descriptor must match the canonical destination catalogue")


def _validate_route_admission_identity(
    descriptor: TuiDestinationDescriptorV1,
    admission: TuiDestinationAdmissionV1,
) -> None:
    """Require the route descriptor and admission to name one destination."""
    if descriptor.destination != admission.destination:
        raise DestinationAdmissionError("route descriptor and admission must name the same destination")


def _validate_route_factory_state(
    admission: TuiDestinationAdmissionV1,
    factory: TuiScreenFactoryV1 | None,
) -> None:
    """Require available routes to carry an inspectable screen factory."""
    if admission.state is WorkbenchDestinationAdmissionState.AVAILABLE and factory is None:
        raise DestinationFactoryError("an available destination requires an injected screen factory")
    if admission.state is WorkbenchDestinationAdmissionState.AVAILABLE and factory is not None:
        _validate_screen_factory(factory)


def _validate_unavailable_route_state(
    admission: TuiDestinationAdmissionV1,
    factory: TuiScreenFactoryV1 | None,
    action_candidates: tuple[TuiActionCandidateV1, ...],
) -> None:
    """Keep unavailable routes free of factories and admitted actions."""
    if admission.state is not WorkbenchDestinationAdmissionState.AVAILABLE:
        if factory is not None:
            raise DestinationFactoryError("a non-available destination cannot carry a screen factory")
        if action_candidates:
            raise DestinationAdmissionError("a non-available destination cannot admit action candidates")


def _validate_route_action_candidates(
    descriptor: TuiDestinationDescriptorV1,
    action_candidates: tuple[TuiActionCandidateV1, ...],
) -> None:
    """Require unique action identities and route-local ownership."""
    action_ids = tuple(item.action_candidate_id for item in action_candidates)
    if len(set(action_ids)) != len(action_ids):
        raise NavigationContractError("action candidate IDs must be unique within a destination")
    if any(item.destination != descriptor.destination for item in action_candidates):
        raise DestinationAdmissionError("an action candidate must belong to its destination")


def _require_closed_destination_keys(values: Mapping[str, object], *, field_name: str) -> None:
    declared = declared_destination_ids()
    actual = frozenset(values)
    if not actual <= declared:
        raise NavigationContractError(f"{field_name} contains unknown destination IDs: {sorted(actual - declared)!r}")


class TuiDestinationCatalogueV1:
    """Immutable runtime catalogue assembled from explicit admissions/factories."""

    __slots__ = ("_routes", "_routes_by_id")

    def __init__(self, routes: Iterable[TuiDestinationRouteV1]) -> None:
        """Bind exactly one route for every static catalogue destination."""
        ordered_routes = tuple(routes)
        expected = declared_destination_ids()
        actual = frozenset(route.descriptor.destination for route in ordered_routes)
        if actual != expected:
            raise NavigationContractError(
                f"destination routes must cover the closed catalogue exactly: missing={sorted(expected - actual)!r}, "
                f"extra={sorted(actual - expected)!r}"
            )
        if len(actual) != len(ordered_routes):
            raise NavigationContractError("destination route IDs must be unique")
        if tuple(route.descriptor for route in ordered_routes) != TUI_DESTINATION_CATALOGUE:
            raise NavigationContractError("destination routes must use the canonical catalogue order and metadata")
        self._routes = ordered_routes
        self._routes_by_id = MappingProxyType({route.descriptor.destination: route for route in ordered_routes})

    @property
    def routes(self) -> tuple[TuiDestinationRouteV1, ...]:
        """Return the immutable route sequence."""
        return self._routes

    def resolve(self, destination: str) -> TuiDestinationRouteV1:
        """Resolve one closed destination identity or fail closed."""
        try:
            return self._routes_by_id[cast(TuiDestinationIdV1, destination)]
        except KeyError as error:
            raise UnknownDestinationError(f"unknown TUI destination: {destination!r}") from error

    def target_for_search_result(self, result: WorkbenchSearchResult) -> TuiNavigationTargetV1:
        """Turn an S368 result into an admitted semantic navigation target."""
        route = self.resolve(result.admission.destination)
        result_admission = TuiDestinationAdmissionV1.from_workbench(result.admission)
        if result_admission != route.admission:
            raise DestinationAdmissionError("search result admission does not match the current route admission")
        if route.admission.state is not WorkbenchDestinationAdmissionState.AVAILABLE:
            raise DestinationUnavailableError(
                f"destination {route.descriptor.destination!r} is {route.admission.state.value!r}"
            )
        action_candidate_id = result.action_candidate_id
        if action_candidate_id is not None:
            route.action_candidate(action_candidate_id)
        focus = TuiFocusIdentityV1(
            destination=route.descriptor.destination,
            semantic_key=f"search.{result.kind.value}",
            restore_token=result.stable_id,
        )
        return TuiNavigationTargetV1(
            destination=route.descriptor.destination,
            focus=focus,
            action_candidate_id=action_candidate_id,
        )

    def create_screen(self, target: TuiNavigationTargetV1) -> Screen[None]:
        """Invoke the injected factory for an admitted target."""
        route = self.resolve(target.destination)
        if route.admission.state is not WorkbenchDestinationAdmissionState.AVAILABLE:
            raise DestinationUnavailableError(
                f"destination {route.descriptor.destination!r} is {route.admission.state.value!r}"
            )
        factory = route.factory
        if factory is None:  # pragma: no cover - route construction prevents this
            raise DestinationFactoryError("available destination has no screen factory")
        if target.action_candidate_id is not None:
            route.action_candidate(target.action_candidate_id)
        context = TuiScreenContextV1(
            destination=target.destination,
            focus=target.focus,
            action_candidate_id=target.action_candidate_id,
            request_prefill=target.request_prefill,
        )
        try:
            screen = factory(context)
        except TypeError as error:
            raise DestinationFactoryError("screen factory invocation failed") from error
        if not isinstance(screen, Screen):
            raise DestinationFactoryError("screen factory must return a Textual Screen")
        return screen


def build_destination_catalogue(
    *,
    admissions: Mapping[str, TuiDestinationAdmissionV1 | WorkbenchDestinationAdmission],
    factories: Mapping[str, TuiScreenFactoryV1] | None = None,
    action_candidates: Iterable[TuiActionCandidateV1] = (),
) -> TuiDestinationCatalogueV1:
    """Compose the closed catalogue from caller-supplied boundary values."""
    _require_closed_destination_keys(admissions, field_name="admissions")
    if frozenset(admissions) != declared_destination_ids():
        raise NavigationContractError("admissions must state every destination exactly once")
    if factories is not None:
        _require_closed_destination_keys(factories, field_name="factories")

    candidates_by_destination: dict[str, list[TuiActionCandidateV1]] = {}
    seen_action_ids: set[str] = set()
    for candidate in action_candidates:
        if candidate.action_candidate_id in seen_action_ids:
            raise NavigationContractError("action candidate IDs must be globally unique")
        seen_action_ids.add(candidate.action_candidate_id)
        candidates_by_destination.setdefault(candidate.destination, []).append(candidate)

    routes: list[TuiDestinationRouteV1] = []
    for descriptor in TUI_DESTINATION_CATALOGUE:
        raw_admission = admissions[descriptor.destination]
        admission = (
            TuiDestinationAdmissionV1.from_workbench(raw_admission)
            if isinstance(raw_admission, WorkbenchDestinationAdmission)
            else raw_admission
        )
        if admission.destination != descriptor.destination:
            raise DestinationAdmissionError("admission key and value must name the same destination")
        factory = factories.get(descriptor.destination) if factories is not None else None
        routes.append(
            TuiDestinationRouteV1(
                descriptor=descriptor,
                admission=admission,
                factory=factory,
                action_candidates=tuple(candidates_by_destination.get(descriptor.destination, ())),
            )
        )
    return TuiDestinationCatalogueV1(routes)


__all__ = [
    "TUI_DESTINATION_CATALOGUE",
    "DestinationAdmissionError",
    "DestinationFactoryError",
    "DestinationUnavailableError",
    "NavigationContractError",
    "TuiActionCandidateV1",
    "TuiDestinationAdmissionV1",
    "TuiDestinationCatalogueV1",
    "TuiDestinationDescriptorV1",
    "TuiDestinationIdV1",
    "TuiDestinationLabelKeyV1",
    "TuiDestinationRouteV1",
    "TuiDestinationZoneV1",
    "TuiFocusIdentityV1",
    "TuiLeaveGuardV1",
    "TuiNavigationTargetV1",
    "TuiScreenContextV1",
    "TuiScreenFactoryV1",
    "UnknownDestinationError",
    "UnresolvedActionCandidateError",
    "WorkbenchDestinationAdmissionState",
    "build_destination_catalogue",
    "declared_destination_ids",
]
