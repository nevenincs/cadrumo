"""In-memory persistence support for application-owned verify tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import override

from ..verify import VerifyObservation, VerifySurface
from ..verify_ports import VerifyObservationPersistencePort


@dataclass
class InMemoryVerifyObservationPersistence(VerifyObservationPersistencePort):
    """Store application observations by bucket and content id.

    The fake models only the application persistence contract. It deliberately
    has no knowledge of secure-object records, envelopes, namespaces, or
    encryption; those concerns belong to the concrete adapter's tests.
    """

    _observations: dict[tuple[str, str], VerifyObservation] = field(default_factory=dict)

    @override
    def load(self, *, bucket_id: str, observation_id: str) -> VerifyObservation | None:
        """Return the observation addressed by its bucket and content id."""
        return self._observations.get((bucket_id, observation_id))

    @override
    def list_observations(self, *, bucket_id: str) -> tuple[VerifyObservation, ...]:
        """Return bucket observations in deterministic capture order."""
        observations = [
            observation
            for (stored_bucket_id, _), observation in self._observations.items()
            if stored_bucket_id == bucket_id
        ]
        return tuple(sorted(observations, key=lambda item: (item.checked_at, item.observation_id)))

    def _matching(
        self, *, bucket_id: str, surface: VerifySurface | None, nif: str | None
    ) -> list[tuple[int, VerifyObservation]]:
        # Positions follow first storage, as the store keeps a rewritten observation's route.
        return [
            (position, observation)
            for position, ((stored_bucket_id, _), observation) in enumerate(self._observations.items(), start=1)
            if stored_bucket_id == bucket_id
            and (surface is None or observation.surface is surface)
            and (nif is None or observation.nif == nif)
        ]

    @override
    def page_observations(
        self,
        *,
        bucket_id: str,
        surface: VerifySurface | None,
        nif: str | None,
        before_route_id: int | None,
        limit: int,
    ) -> tuple[tuple[int, VerifyObservation], ...]:
        """Return the matching observations stored before a position, newest first."""
        return tuple(
            (position, observation)
            for position, observation in reversed(self._matching(bucket_id=bucket_id, surface=surface, nif=nif))
            if before_route_id is None or position < before_route_id
        )[:limit]

    @override
    def observation_count(self, *, bucket_id: str, surface: VerifySurface | None, nif: str | None) -> int:
        """Return how many observations match."""
        return len(self._matching(bucket_id=bucket_id, surface=surface, nif=nif))

    @override
    def save(self, observation: VerifyObservation) -> None:
        """Store one application observation under its bucket and content id."""
        self._observations[(observation.bucket_id, observation.observation_id)] = observation


__all__ = ["InMemoryVerifyObservationPersistence"]
