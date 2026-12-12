"""Remember public operation descriptions for the process; serve each only to a session that may see it."""

from __future__ import annotations

import threading
from collections.abc import Iterable
from uuid import UUID

from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1
from cadrumo_client.contracts.operation_access import OperationContractHeld
from cadrumo_client.transport.frontend_client import FrontendClient


class PublicOperationDescriptions:
    """The public descriptions read so far, one per definition at the contract digest last read.

    A description is the registry's public contract and request schema, the
    same for every session that may see it, and its contract digest names its
    content, so it is kept across sessions. Keeping it grants nothing: a
    session is served one only after its own runtime session described it or
    confirmed that digest.
    """

    def __init__(self) -> None:
        """Start with no description."""
        self._lock = threading.Lock()
        self._entries: dict[str, OperationPublicDefinitionDescriptionV1] = {}

    def get(self, definition_id: str) -> OperationPublicDefinitionDescriptionV1 | None:
        """Return the description last read for ``definition_id``, or ``None``."""
        with self._lock:
            return self._entries.get(definition_id)

    def put(self, description: OperationPublicDefinitionDescriptionV1) -> None:
        """Keep ``description`` in place of any earlier one of its definition."""
        with self._lock:
            self._entries[description.contract.definition_id] = description


PROCESS_DESCRIPTIONS = PublicOperationDescriptions()
"""The descriptions every session of this process shares."""


class OperationContractCache:
    """Serve descriptions by definition ID to the one admitted session that confirmed them.

    The descriptions themselves are kept in a :class:`PublicOperationDescriptions`
    shared by the process. What this session may be served is its own: the
    definitions its runtime session described, or confirmed unchanged at the
    digest held. The first use by a different admitted identity forgets those
    confirmations. A definition is no longer served when the runtime reports
    another contract digest for it, or refuses it on a fresh read.
    """

    def __init__(self, descriptions: PublicOperationDescriptions | None = None) -> None:
        """Start with no confirmed definition, over ``descriptions`` or else the process's own."""
        self._descriptions = PROCESS_DESCRIPTIONS if descriptions is None else descriptions
        self._owner: tuple[UUID, UUID] | None = None
        self._confirmed: dict[str, str] = {}

    def clear(self) -> None:
        """Forget every confirmation and the session that owned them."""
        self._owner = None
        self._confirmed.clear()

    def description(
        self,
        client: FrontendClient,
        definition_id: str,
        *,
        deadline: float,
        digest: str | None = None,
        fresh: bool = False,
    ) -> OperationPublicDefinitionDescriptionV1:
        """Return a confirmed description, or read it from the runtime and remember it.

        ``fresh`` always reads. ``digest`` is the contract digest the caller has
        just seen the runtime report; a remembered description with another
        digest is stale and is read again.
        """
        self._bind(client)
        if not fresh:
            remembered = self._served(definition_id)
            if remembered is not None and (digest is None or remembered.contract.definition_contract_digest == digest):
                return remembered
        try:
            description = client.describe(definition_id, deadline=deadline)
        except Exception:
            self._confirmed.pop(definition_id, None)
            raise
        self._keep(description)
        return description

    def remembered(self, client: FrontendClient, definition_id: str) -> OperationPublicDefinitionDescriptionV1 | None:
        """Return the description this session confirmed, or ``None``."""
        self._bind(client)
        return self._served(definition_id)

    def remember(self, client: FrontendClient, description: OperationPublicDefinitionDescriptionV1) -> None:
        """Remember a description the runtime just returned to this session."""
        self._bind(client)
        self._keep(description)

    def held(self, client: FrontendClient, definition_ids: Iterable[str]) -> tuple[OperationContractHeld, ...]:
        """Name the descriptions kept for ``definition_ids`` that this session has not yet confirmed."""
        self._bind(client)
        held = []
        for definition_id in definition_ids:
            kept = self._descriptions.get(definition_id)
            if kept is not None and self._served(definition_id) is None:
                held.append(
                    OperationContractHeld(
                        definition_id=definition_id,
                        definition_contract_digest=kept.contract.definition_contract_digest,
                    )
                )
        return tuple(held)

    def confirm(self, client: FrontendClient, held: Iterable[OperationContractHeld], unchanged: Iterable[str]) -> None:
        """Serve this session the held descriptions its runtime session answered as unchanged."""
        self._bind(client)
        digests = {item.definition_id: item.definition_contract_digest for item in held}
        for definition_id in unchanged:
            kept = self._descriptions.get(definition_id)
            # Another session may have read a newer digest meanwhile; that one is read again.
            if kept is not None and kept.contract.definition_contract_digest == digests.get(definition_id):
                self._confirmed[definition_id] = kept.contract.definition_contract_digest

    def _served(self, definition_id: str) -> OperationPublicDefinitionDescriptionV1 | None:
        digest = self._confirmed.get(definition_id)
        kept = None if digest is None else self._descriptions.get(definition_id)
        # Only the digest this session confirmed is served, whatever another session read since.
        if kept is None or kept.contract.definition_contract_digest != digest:
            return None
        return kept

    def _keep(self, description: OperationPublicDefinitionDescriptionV1) -> None:
        self._descriptions.put(description)
        self._confirmed[description.contract.definition_id] = description.contract.definition_contract_digest

    def _bind(self, client: FrontendClient) -> None:
        owner = (client.profile_id, client.session_id)
        if owner != self._owner:
            self._confirmed.clear()
            self._owner = owner
