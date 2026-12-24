"""Encrypted SQL repository for the calculation-revision catalogue.

:class:`CalculationRevisionCatalogueRepository` persists and loads
:class:`~CalculationRevision` records in a
:class:`~CalculationRevisionCatalogue` via
:class:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository` at
``FINANCIAL`` :class:`~core.classification.policies.SensitivityClass`.
Each catalogue is wrapped in
:class:`~adapters.persistence.storage.envelope.contract.Envelope` before being written to
the encrypted BLOB per profile bucket.

A saved revision's rendering snapshot is stored once per profile, keyed by its
rendering digest, in the sibling rendering-snapshot namespace; the catalogue row
holds a discriminated reference to it. A catalogue written before that form
existed embeds each rendering whole and stays readable as it is until its next
ordinary write. Every read hydrates references from verified rows, so the
loaded :class:`~CalculationRevisionCatalogue` is the same in either form.

This concrete repository is the persistence adapter behind the read-side
:class:`~CalculationRevisionCatalogueRepositoryProtocol`. It
lives in the persistence adapter (not in :mod:`~domain.modelos`) because its
secure-object coupling is SQL/crypto-bound; the domain package owns only the
typed :class:`~CalculationRevisionCatalogue` model, the pure
:func:`~domain.modelos.calculation_repository.upsert_calculation_revision` mutator, and the
:class:`~CalculationRevisionPersistenceError` boundary error.
The namespace/version constants are redeclared here as the persisted-envelope
contract; the strings are preserved to avoid orphaning persisted envelopes.

See Also:
    ``adapters.persistence.profile._modelo_runtime``
        Bucket-id resolution and runtime secure-object factory shared by modelo
        persistence adapters.
    :class:`~CalculationRevisionCatalogue`
        Domain catalogue payload encrypted by this repository.
    :class:`~CalculationRevisionCatalogueRepositoryProtocol`
        Domain port this concrete persistence adapter implements.
    :data:`~adapters.persistence.storage.secure_object_namespaces.MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE`
        Central namespace, sensitivity, schema-version, and singleton-key
        contract for these secure objects.
    :class:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`
        Runtime-created encrypted storage boundary used for load/save.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
from collections import OrderedDict
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Set
from dataclasses import dataclass, replace
from datetime import date
from functools import cache, partial
from threading import Lock
from time import perf_counter
from types import MappingProxyType
from typing import TYPE_CHECKING, TypedDict
from weakref import ReferenceType, WeakKeyDictionary, ref

from pydantic import TypeAdapter, ValidationError

from cadrumo.domain.calculations.registry.tax_id_format import SubjectTaxId

from ....core.bucket_pointer import resolve_repository_bucket_id
from ....core.diagnostic_log import diagnostic_event, diagnostic_timing_event
from ....core.errors.hierarchy import CadrumoError
from ....core.hashing import sha256_hex
from ....core.logging import get_logger
from ....core.secure_object_write import (
    ABSENT_SECURE_OBJECT_REVISION_ID,
    SecureObjectRevisionAssertion,
    SecureObjectWrite,
    SecureObjectWriteUnit,
)
from ....core.time.clock import now, today_madrid
from ....core.type_guards import is_object_mapping
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.calculations.registry.governed_fact_boundary import authority_context, validate_governed_model
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.modelos.calculation_repository import CalculationRevisionPersistenceError
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    RevisionsValidatedOnFirstRead,
    assert_revision_snapshot_evidence_coverage,
)
from ....domain.modelos.calculation_revision_aggregate import (
    CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY,
    CalculationRevisionAggregateContext,
    m303_rectificativa_snapshots,
)
from ....domain.modelos.calculation_revision_invariants import revision_is_validated_against_its_aggregate
from ....domain.modelos.calculation_revision_rendering import (
    SAVED_REGISTRY_MEMBERS_CONTEXT,
    SAVED_RENDERING_BODIES_CONTEXT,
    SAVED_RENDERING_REFERENCE_SERIALIZATION,
    VERIFIED_REGISTRY,
    CalculationRenderingSnapshot,
    SavedRegistryMembers,
    SavedRenderingBody,
    saved_rendering_reference_digest,
)
from ....domain.modelos.errors import raise_catalogue_integrity_error
from ....domain.modelos.filing_record import ModeloRecordCatalogue
from ....domain.modelos.work_unit import WorkUnitCatalogue
from ..storage.crypto.encrypted_columns import secure_object_key_digest
from ..storage.envelope.governed_fact_codec import (
    decode_governed_envelope_payload,
    encode_governed_envelope_payload,
)
from ..storage.master_key.active_session import current_active_bucket_session
from ..storage.runtime_repository import secure_object_repository_for_bucket
from ..storage.secure_object_namespaces import (
    MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE,
    MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE,
)
from .secure_enveloped_document import ProfileEnvelopedModelSecurePersistence

if TYPE_CHECKING:  # pragma: no cover — import-cycle guard
    from sqlalchemy.engine import Engine

    from ..storage.master_key.bucket_session import BucketSession
    from ..storage.sql.secure_object_records import SecureObjectRecord
    from ..storage.sql.secure_objects import SecureObjectRepository

_LOGGER = get_logger(__name__)


def _catalogue_phase(stage: str) -> None:
    """Record bounded catalogue stages without coordinates or stored values."""
    diagnostic_timing_event(_LOGGER, "calculation_catalogue_phase", fields={"stage": stage})


_CALCULATION_PERSISTENCE_MESSAGE = "errors.fail.fail_modelo_calculation_revision_persistence"

_OVERRIDE_FREE_PAYLOADS_RETAINED = 64

#: The namespace's own serialization flags, which override any caller context on a catalogue write.
_CATALOGUE_SERIALIZATION_CONTEXT: Mapping[str, object] = MappingProxyType(
    {
        "secure_calculation_revision": True,
        SAVED_RENDERING_REFERENCE_SERIALIZATION: True,
    }
)
#: How an envelope holding no revision writes its catalogue; a stored catalogue holds its revisions there.
_EMPTY_CATALOGUE_JSON = '"payload":{"revisions":{}}'


class _OverrideFreePayloadDigests:
    """Bounded process memory of plaintext digests whose catalogue carries no relation override.

    Each entry is a fact about exact bytes, so it holds whichever store, profile,
    writer or authority generation meets those bytes later, and a write that never
    commits leaves a true entry no row matches. It keeps only the digest the row
    already stores beside its ciphertext.
    """

    def __init__(self) -> None:
        self._digests: OrderedDict[str, None] = OrderedDict()
        self._lock = Lock()

    def remember(self, payload: bytes, revisions: Iterable[CalculationRevision]) -> None:
        """Record ``payload`` when its decoded ``revisions``, every one it holds, carry no override at all."""
        if any(revision.relation_overrides for revision in revisions):
            return
        self.remember_override_free(payload)

    def remember_override_free(self, payload: bytes) -> None:
        """Record ``payload``, whose every decoded revision was found to carry no override."""
        self.remember_override_free_digest(sha256_hex(payload))

    def remember_override_free_digest(self, digest: str) -> None:
        """Record the payload of plaintext ``digest``, found to carry no override."""
        with self._lock:
            self._digests[digest] = None
            self._digests.move_to_end(digest)
            while len(self._digests) > _OVERRIDE_FREE_PAYLOADS_RETAINED:
                self._digests.popitem(last=False)

    def __contains__(self, digest: str) -> bool:
        with self._lock:
            return digest in self._digests


_OVERRIDE_FREE_PAYLOADS = _OverrideFreePayloadDigests()


@dataclass(frozen=True, slots=True, eq=False)
class _ValidationInputs:
    """Everything one catalogue validation reads, compared by identity or value.

    The pinned operation is compared by identity, so a validation is never
    reused under another operation, whatever scope encloses the read; the
    parent authorities by value, as read for this call. The result is held by
    one repository, which composition builds for each operation's ports, and by
    :class:`SessionValidatedCatalogues` for the later operations of the same
    bucket session.
    """

    revision_id: str
    payload_digest: str
    operation: PinnedAuthorityOperation
    validated_on: date
    aggregate_context: CalculationRevisionAggregateContext
    rendering_rows: tuple[tuple[str, str | None], ...]
    """Each referenced rendering digest with the revision of the row stored under it."""

    def matches(self, other: _ValidationInputs) -> bool:
        """Report whether ``other`` would validate exactly as these inputs did."""
        return (
            self.revision_id == other.revision_id
            and self.payload_digest == other.payload_digest
            and self.operation is other.operation
            and self.validated_on == other.validated_on
            and self.aggregate_context == other.aggregate_context
            and self.rendering_rows == other.rendering_rows
        )


@dataclass(frozen=True, slots=True)
class _FetchedRenderingRows:
    """The stored rows of rendering bodies as one storage access read them, not yet decoded."""

    rows: tuple[tuple[str, bytes, str], ...]
    """Each row read, by rendering digest, with the revision the store returned it at."""
    unreadable: tuple[str, ...]
    """The digests whose row the store refused to return when read alone."""
    unexplained: bool
    """Whether the store refused in a way no one row explains, which refuses every rendering."""


class _VerifiedRenderings:
    """The verified body of each rendering digest one validation read, with the revision of the row it was read at.

    A validation whose revisions are validated as they are read adds each body
    as a revision first needs it.
    """

    def __init__(self, held: Mapping[str, tuple[SavedRenderingBody, str | None]] | None = None) -> None:
        self._held: dict[str, tuple[SavedRenderingBody, str | None]] = dict(held or {})
        self._lock = Lock()

    def add(self, digest: str, body: SavedRenderingBody, row_revision: str | None) -> None:
        """Hold ``body``, verified from the row stored under ``digest`` at ``row_revision``."""
        with self._lock:
            self._held[digest] = (body, row_revision)

    def body(self, digest: str) -> SavedRenderingBody | None:
        """The verified body of ``digest``, if held."""
        with self._lock:
            held = self._held.get(digest)
        return None if held is None else held[0]

    def held(self) -> dict[str, tuple[SavedRenderingBody, str | None]]:
        """Every held body with the row revision it was verified at, as held now."""
        with self._lock:
            return dict(self._held)


@dataclass(frozen=True, slots=True, eq=False)
class _ValidatedCatalogue:
    """The immutable catalogue one repository last validated, with the inputs it was validated from.

    A catalogue read from a payload that splits into its revisions validates
    each revision the first time it is read; its renderings then grow as those
    reads verify them.
    """

    inputs: _ValidationInputs
    catalogue: CalculationRevisionCatalogue
    referenced_digests: tuple[str, ...] | None
    """Every rendering digest the payload refers to; ``None`` where revisions are validated as they are read."""
    renderings: _VerifiedRenderings
    layout: _RevisionLayout | None
    """Where each revision lies in the stored payload, with its fingerprint; ``None`` when not split."""
    serialized_as_stored: Set[str]
    """The keys whose stored JSON is exactly what the held revision serializes to under ``inputs.operation``."""

    def reusable_rendering_bodies(self, inputs: _ValidationInputs) -> dict[str, SavedRenderingBody]:
        """The verified bodies ``inputs`` may reuse without reading their rows again.

        A rendering row is content addressed: a body is reused only under the
        same pinned operation and day, and only for a digest whose row still has
        the revision it was verified at.
        """
        held = self.inputs
        if held.operation is not inputs.operation or held.validated_on != inputs.validated_on:
            return {}
        verified = self.renderings.held()
        reusable: dict[str, SavedRenderingBody] = {}
        for digest, revision in inputs.rendering_rows:
            body_at = verified.get(digest)
            if revision is not None and body_at is not None and body_at[1] == revision:
                reusable[digest] = body_at[0]
        return reusable


@dataclass(frozen=True, slots=True, eq=False)
class _WrittenCatalogue:
    """The layout of a catalogue payload this process encoded, for the read that finds those bytes stored.

    ``serialized_from`` names, by stored key, the revision object whose
    serialization under ``operation`` each stored revision is. It holds no
    revision: an object no one else holds any longer names nothing.
    """

    payload_digest: str
    layout: _RevisionLayout
    operation: PinnedAuthorityOperation
    serialized_from: Mapping[str, ReferenceType[CalculationRevision]]


@dataclass(frozen=True, slots=True, eq=False)
class _ReadRow:
    """The catalogue row as one read holds it: its stored revision, its decrypted bytes and their digest."""

    revision_id: str
    payload: bytes
    payload_digest: str
    split: _SplitCatalogue | None = None
    """The bytes split into their revisions, where an earlier read of this very row split them."""


@dataclass(frozen=True, slots=True, eq=False)
class _LoadedRow:
    """The catalogue row one repository last read, with the validation that vouches for its bytes.

    Kept by that repository alone, so a write it encodes next can copy the
    stored JSON of every revision it does not change.
    """

    revision_id: str
    payload: bytes
    payload_digest: str
    split: _SplitCatalogue | None
    validated: _ValidatedCatalogue


class SessionValidatedCatalogues:
    """The catalogue last validated under each open bucket session, for every operation it serves.

    Composition builds a repository for each operation's ports, so a
    repository's own memory never outlives one action, and every action of one
    command decoded the same row again. An entry here serves a later operation
    only while the same unsealed session is current and the store is the same
    engine, and only when every validation input matches as it does for a
    repository's own memory. It holds no more than the session's decrypted
    data and is released with the session object.
    """

    def __init__(self) -> None:
        self._held: WeakKeyDictionary[BucketSession, tuple[ReferenceType[Engine], _ValidatedCatalogue]] = (
            WeakKeyDictionary()
        )
        self._turns: WeakKeyDictionary[BucketSession, Lock] = WeakKeyDictionary()
        self._written: WeakKeyDictionary[BucketSession, tuple[ReferenceType[Engine], _WrittenCatalogue]] = (
            WeakKeyDictionary()
        )
        self._lock = Lock()

    @contextlib.contextmanager
    def validation_turn(self) -> Generator[None]:
        """Let one reader of the current session validate at a time.

        Readers that arrive together would otherwise each decode the same row,
        every one of them slowed by the others; the ones that wait find the
        first reader's result held when their turn comes.
        """
        session = current_active_bucket_session()
        if session is None or session.sealed:
            yield
            return
        with self._lock:
            turn = self._turns.get(session)
            if turn is None:
                turn = self._turns[session] = Lock()
        with turn:
            yield

    def held(self, engine: Engine) -> _ValidatedCatalogue | None:
        """Return the catalogue validated under the current session on ``engine``, if any."""
        session = current_active_bucket_session()
        if session is None or session.sealed:
            return None
        with self._lock:
            entry = self._held.get(session)
        if entry is None or entry[0]() is not engine:
            return None
        return entry[1]

    def remember(self, engine: Engine, validated: _ValidatedCatalogue) -> None:
        """Hold ``validated`` for the current session on ``engine``, replacing what it held."""
        session = current_active_bucket_session()
        if session is None or session.sealed:
            return
        with self._lock:
            self._held[session] = (ref(engine), validated)

    def written(self, engine: Engine, payload_digest: str) -> _WrittenCatalogue | None:
        """Return the layout of the payload with ``payload_digest`` last encoded under the current session."""
        session = current_active_bucket_session()
        if session is None or session.sealed:
            return None
        with self._lock:
            entry = self._written.get(session)
        if entry is None or entry[0]() is not engine or entry[1].payload_digest != payload_digest:
            return None
        return entry[1]

    def remember_written(self, engine: Engine, written: _WrittenCatalogue) -> None:
        """Hold the layout of a payload just encoded for the current session on ``engine``.

        The write may never commit: the layout then describes bytes no row holds.
        """
        session = current_active_bucket_session()
        if session is None or session.sealed:
            return
        with self._lock:
            self._written[session] = (ref(engine), written)


_SESSION_VALIDATED_CATALOGUES = SessionValidatedCatalogues()


class _StoredRendering(TypedDict, total=False):
    """The two fields of a stored rendering that tell its form, read without decoding the rest."""

    form: object
    rendering_digest: object


class _StoredRevision(TypedDict, total=False):
    rendering_snapshot: _StoredRendering | None


class _StoredRevisions(TypedDict):
    revisions: dict[str, _StoredRevision]


class _StoredCatalogueEnvelope(TypedDict):
    payload: _StoredRevisions


@cache
def _stored_catalogue_renderings() -> TypeAdapter[_StoredCatalogueEnvelope]:
    return TypeAdapter(_StoredCatalogueEnvelope)


@dataclass(frozen=True, slots=True)
class _MemberSpan:
    """Where one member of a JSON object lies in the stored text, a revision in a catalogue payload among them."""

    member_start: int
    """The index of the opening quote of the member's key."""
    value_start: int
    value_end: int


@dataclass(frozen=True, slots=True)
class _RevisionLayout:
    """Where each revision's JSON lies in the text of one stored payload, and the fingerprint of its bytes.

    It holds offsets and digests only, never the text, so it may outlive the
    payload it describes; it applies to a payload only through the digest of
    the exact bytes it was taken from.
    """

    members_start: int
    """The index just after the brace that opens the revisions object."""
    members_end: int
    """The index of the brace that closes it."""
    spans: Mapping[str, _MemberSpan]
    """Each revision by its stored key, in stored order."""
    fingerprints: Mapping[str, str]
    """The SHA-256 of each revision's stored JSON bytes, by stored key."""
    work_units: Mapping[str, str]
    """The work unit each revision's stored JSON names, by stored key; a revision naming none as a string has none."""
    renderings: Mapping[str, str]
    """The digest of the stored rendering body each revision's JSON refers to, by stored key.

    A revision whose rendering is embedded, absent or of a storage form this
    reader does not know has none; its own read refuses an unknown form.
    """
    identities: Mapping[str, str]
    """The calculation revision id each revision's stored JSON names, by stored key; one naming none is left out."""
    coordinates: Mapping[str, str]
    """The JSON of the registry coordinate each revision's stored JSON names, by stored key, when it names one."""
    amended: frozenset[str]
    """The stored keys whose revision's JSON states an amendment identity; only these can be rectificativas."""
    relation_override_keys: Mapping[str, frozenset[str] | None]
    """The relation override keys each revision's stored JSON holds, by stored key, for those holding any.

    A revision whose ``relation_overrides`` member is absent or the empty
    object holds none, as it validates to none; one whose member is not an
    object maps to ``None``, left to its own read to refuse.
    """

    @property
    def names_every_work_unit(self) -> bool:
        """Whether every stored revision names its work unit, so one unit's revisions are known undecoded."""
        return len(self.work_units) == len(self.spans)


@dataclass(frozen=True, slots=True)
class _SplitCatalogue:
    """A stored catalogue payload's text with the layout of its revisions."""

    text: str
    layout: _RevisionLayout

    @property
    def fingerprints(self) -> Mapping[str, str]:
        """The fingerprint of each revision's stored JSON, by stored key."""
        return self.layout.fingerprints

    @property
    def keys(self) -> tuple[str, ...]:
        """Every stored key in stored order."""
        return tuple(self.layout.spans)

    def revision_json(self, key: str) -> str:
        """The stored JSON of the revision under ``key``, exactly as stored."""
        span = self.layout.spans[key]
        return self.text[span.value_start : span.value_end]

    def only(self, key: str) -> bytes:
        """The stored payload holding the revision under ``key`` alone, all other bytes kept as stored."""
        layout = self.layout
        span = layout.spans[key]
        return (
            self.text[: layout.members_start]
            + self.text[span.member_start : span.value_end]
            + self.text[layout.members_end :]
        ).encode()

    def without(self, revision_ids: Collection[str]) -> bytes:
        """The stored payload with every revision except ``revision_ids``, all other bytes kept as stored."""
        layout = self.layout
        kept = ",".join(
            self.text[span.member_start : span.value_end]
            for key, span in layout.spans.items()
            if key not in revision_ids
        )
        return (self.text[: layout.members_start] + kept + self.text[layout.members_end :]).encode()


_JSON_DECODER = json.JSONDecoder()
_JSON_WHITESPACE = re.compile(r"[ \t\n\r]*")


def _split_catalogue(payload: bytes) -> _SplitCatalogue | None:
    """Locate each revision in ``payload`` without re-encoding it, or ``None`` for any unexpected shape.

    Each revision's fingerprint is the digest of its stored bytes, so equal
    fingerprints mean equal bytes. A payload this reader cannot locate every
    revision in, a repeated key included, is not split: the caller validates
    it whole.
    """
    try:
        text = payload.decode()
    except UnicodeDecodeError:
        return None
    try:
        located = _located_revisions(text)
    except (ValueError, IndexError):
        return None
    spans = located.spans
    return _SplitCatalogue(
        text=text,
        layout=_RevisionLayout(
            members_start=located.members_start,
            members_end=located.members_end,
            spans=spans,
            fingerprints={
                key: sha256_hex(text[span.value_start : span.value_end].encode()) for key, span in spans.items()
            },
            work_units=located.work_units,
            renderings=located.renderings,
            identities=located.identities,
            coordinates=located.coordinates,
            amended=frozenset(located.amended),
            relation_override_keys=located.relation_override_keys,
        ),
    )


def _skip_whitespace(text: str, index: int) -> int:
    matched = _JSON_WHITESPACE.match(text, index)
    return index if matched is None else matched.end()


def _member_value_end(text: str, value_start: int) -> int:
    _value, end = _JSON_DECODER.raw_decode(text, value_start)
    return end


class _UnexpectedShapeError(ValueError):
    """The stored text is well-formed where read but not in the shape a split reads."""


def _object_members(
    text: str, start: int, value_end: Callable[[str, int], int]
) -> tuple[dict[str, _MemberSpan], int, int]:
    """Each member of the object at ``start`` by key, with the bounds of its members and where it ends.

    ``value_end`` is given each key and where its value starts, and returns
    where that value ends. A repeated key is refused, since a JSON reader
    keeps only one of them.

    Raises:
        ValueError: ``text`` is not an object at ``start``, repeats a key or is
            not well-formed JSON where it is read.
        IndexError: ``text`` ends inside a value.
    """
    if text[start] != "{":
        raise _UnexpectedShapeError("expected an object")
    members_start = start + 1
    spans: dict[str, _MemberSpan] = {}
    index = _skip_whitespace(text, members_start)
    while text[index] != "}":
        member_start = index
        key, value_start = _member_key(text, index)
        if key in spans:
            raise _UnexpectedShapeError("repeated key")
        end = value_end(key, value_start)
        spans[key] = _MemberSpan(member_start=member_start, value_start=value_start, value_end=end)
        index = _skip_whitespace(text, end)
        if text[index] == ",":
            index = _skip_whitespace(text, index + 1)
            if text[index] == "}":
                raise _UnexpectedShapeError("trailing comma")
        elif text[index] != "}":
            raise _UnexpectedShapeError("expected a member separator")
    return spans, members_start, index


def _located_envelope_payload(text: str, payload_end: Callable[[int], int]) -> None:
    """Read the stored envelope in ``text``, handing where its one ``payload`` member starts to ``payload_end``.

    Raises:
        ValueError: ``text`` is not one envelope object with a ``payload``
            member, followed by nothing but whitespace.
        IndexError: ``text`` ends inside a value.
    """
    payload_seen = False

    def value_end(key: str, value_start: int) -> int:
        nonlocal payload_seen
        if key != "payload":
            return _member_value_end(text, value_start)
        payload_seen = True
        return payload_end(value_start)

    _spans, _members_start, closing = _object_members(text, _skip_whitespace(text, 0), value_end)
    if not payload_seen or _skip_whitespace(text, closing + 1) != len(text):
        raise _UnexpectedShapeError("expected one envelope with a payload")


@dataclass(frozen=True, slots=True)
class _LocatedRevisions:
    """The bounds of a stored envelope's revisions object and what each revision's JSON names."""

    members_start: int
    members_end: int
    spans: dict[str, _MemberSpan]
    work_units: dict[str, str]
    renderings: dict[str, str]
    identities: dict[str, str]
    coordinates: dict[str, str]
    amended: set[str]
    relation_override_keys: dict[str, frozenset[str] | None]


def _located_revisions(text: str) -> _LocatedRevisions:
    """The bounds of a stored envelope's revisions object, each revision's span and what its JSON names.

    The envelope must be one object whose single ``payload`` member is an
    object holding only ``revisions``, an object of objects with distinct keys.
    A revision's work unit is the string its stored ``work_unit_id`` holds, read
    as the revision's JSON is read to its end; one holding none is left out,
    and so is the rendering digest of a revision that refers to no stored body,
    the id of one naming none as a string and the coordinate of one naming none.

    Raises:
        ValueError: ``text`` is not in that shape or not well-formed JSON where it is read.
        IndexError: ``text`` ends inside a value.
    """
    located: list[tuple[int, int, dict[str, _MemberSpan]]] = []
    work_units: dict[str, str] = {}
    renderings: dict[str, str] = {}
    identities: dict[str, str] = {}
    coordinates: dict[str, str] = {}
    amended: set[str] = set()
    relation_override_keys: dict[str, frozenset[str] | None] = {}

    def revision_end(key: str, value_start: int) -> int:
        if text[value_start] != "{":
            raise _UnexpectedShapeError("expected a revision object")
        revision, end = _JSON_DECODER.raw_decode(text, value_start)
        if isinstance(revision, dict):
            work_unit_id = revision.get("work_unit_id")
            if isinstance(work_unit_id, str):
                work_units[key] = work_unit_id
            revision_id = revision.get("calculation_revision_id")
            if isinstance(revision_id, str):
                identities[key] = revision_id
            coordinate = revision.get("registry_snapshot_ref")
            if coordinate is not None:
                coordinates[key] = json.dumps(coordinate)
            if revision.get("amendment_identity") is not None:
                amended.add(key)
            overrides: object = revision.get("relation_overrides", {})
            if overrides != {}:
                relation_override_keys[key] = (
                    frozenset(str(name) for name in overrides) if isinstance(overrides, dict) else None
                )
            with contextlib.suppress(ValueError):
                digest = saved_rendering_reference_digest(revision.get("rendering_snapshot"))
                if digest is not None:
                    renderings[key] = digest
        return end

    def revisions_end(key: str, value_start: int) -> int:
        if key != "revisions":
            raise _UnexpectedShapeError("expected only revisions")
        spans, members_start, members_end = _object_members(text, value_start, revision_end)
        located.append((members_start, members_end, spans))
        return members_end + 1

    def payload_end(value_start: int) -> int:
        _spans, _members_start, closing = _object_members(text, value_start, revisions_end)
        return closing + 1

    _located_envelope_payload(text, payload_end)
    if len(located) != 1:
        raise _UnexpectedShapeError("expected one revisions object")
    members_start, members_end, spans = located[0]
    return _LocatedRevisions(
        members_start=members_start,
        members_end=members_end,
        spans=spans,
        work_units=work_units,
        renderings=renderings,
        identities=identities,
        coordinates=coordinates,
        amended=amended,
        relation_override_keys=relation_override_keys,
    )


def _member_key(text: str, index: int) -> tuple[str, int]:
    """Read the key of the member at ``index`` and return it with where its value starts."""
    if text[index] != '"':
        raise ValueError("expected an object key")
    key, key_end = _JSON_DECODER.raw_decode(text, index)
    if not isinstance(key, str):
        raise ValueError("expected an object key")
    colon = _skip_whitespace(text, key_end)
    if text[colon] != ":":
        raise ValueError("expected a key separator")
    return key, _skip_whitespace(text, colon + 1)


def _cut_rendering_body(payload: bytes, *, authority: GovernedFactSource) -> tuple[bytes, SavedRegistryMembers] | None:
    """A stored rendering body with its registry snapshot stored as ``null``, and that snapshot cut into members.

    Every byte but the snapshot's is kept, so the envelope and the rest of the
    body validate exactly as stored. A member equal to one the memo holds for
    ``authority`` is found by comparing its characters, so nothing of it is
    parsed; any other member is read to its end. ``None`` for any shape this
    reader does not cut, a repeated key at any level it reads included: the
    caller then validates the stored bytes as they are.
    """
    try:
        text = payload.decode()
    except UnicodeDecodeError:
        return None
    cut: list[tuple[int, int, dict[str, str]]] = []
    digests: dict[str, str] = {}

    def snapshot_member_end(key: str, value_start: int) -> int:
        held = VERIFIED_REGISTRY.located_member(authority, key, text, value_start)
        if held is not None and text[_skip_whitespace(text, held[0])] in ",}":
            digests[key] = held[1]
            return held[0]
        return _member_value_end(text, value_start)

    def body_member_end(key: str, value_start: int) -> int:
        if key != "registry_snapshot":
            return _member_value_end(text, value_start)
        spans, _members_start, closing = _object_members(text, value_start, snapshot_member_end)
        members = {name: text[span.value_start : span.value_end] for name, span in spans.items()}
        cut.append((value_start, closing + 1, members))
        return closing + 1

    def payload_end(value_start: int) -> int:
        _spans, _members_start, closing = _object_members(text, value_start, body_member_end)
        return closing + 1

    try:
        _located_envelope_payload(text, payload_end)
    except (ValueError, IndexError):
        return None
    if len(cut) != 1:
        return None
    start, end, members = cut[0]
    return (
        (text[:start] + "null" + text[end:]).encode(),
        SavedRegistryMembers(text=text[start:end], members=members, digests=digests),
    )


def _stored_revision_objects(catalogue: object) -> dict[str, dict[str, object]] | None:
    """The revision objects of a stored catalogue's JSON by id, or ``None`` for any other shape."""
    if not isinstance(catalogue, dict) or set(catalogue) != {"revisions"}:
        return None
    revisions = catalogue["revisions"]
    if not isinstance(revisions, dict):
        return None
    split: dict[str, dict[str, object]] = {}
    for key, value in revisions.items():
        if not isinstance(value, dict):
            return None
        split[str(key)] = {str(field): item for field, item in value.items()}
    return split


def _rendering_was_reused(revision: CalculationRevision, verified_digests: Collection[str]) -> bool:
    rendering = revision.rendering_snapshot
    return rendering is None or rendering.rendering_digest in verified_digests


def _stored_split(
    payload: bytes,
    payload_digest: str,
    *,
    held: _ValidatedCatalogue | None,
    written: _WrittenCatalogue | None,
) -> _SplitCatalogue | None:
    """``payload`` split into its revisions, by a layout already taken of these exact bytes where one is known.

    ``held`` and ``written`` apply only when found by the digest of these
    bytes, so their offsets hold; otherwise the payload is read.
    """
    if held is not None and held.layout is not None and held.inputs.payload_digest == payload_digest:
        layout = held.layout
    elif written is not None:
        layout = written.layout
    else:
        return _split_catalogue(payload)
    try:
        text = payload.decode()
    except UnicodeDecodeError:
        return None
    return _SplitCatalogue(text=text, layout=layout)


class _RevisionsReadOnDemand:
    """The decoder of one stored payload's revisions, each validated the first time it is read.

    Once every stored revision has been validated, the payload is remembered
    as holding no relation override when none of them carries one.
    """

    def __init__(
        self,
        validate: Callable[[str], CalculationRevision],
        *,
        payload: bytes,
        stored: int,
        validated: Iterable[CalculationRevision],
    ) -> None:
        self._validate = validate
        self._payload = payload
        self._stored = stored
        self._validated: set[str] = set()
        self._overrides_seen = False
        self._lock = Lock()
        for revision in validated:
            self._count(revision.calculation_revision_id, revision)

    def decode(self, key: str) -> CalculationRevision:
        """Decode and validate the revision stored under ``key``, refusing as a whole read refuses it."""
        revision = self._validate(key)
        self._count(key, revision)
        return revision

    def _count(self, key: str, revision: CalculationRevision) -> None:
        # Mappings derived from one read share this decoder, so one key can be decoded more than once.
        with self._lock:
            self._validated.add(key)
            self._overrides_seen = self._overrides_seen or bool(revision.relation_overrides)
            complete = len(self._validated) == self._stored and not self._overrides_seen
        if complete:
            _OVERRIDE_FREE_PAYLOADS.remember_override_free(self._payload)


def _is_plain_json_key(key: str) -> bool:
    """Whether JSON writes ``key`` as exactly its characters between quotes, escaping none."""
    return key.isascii() and key.isprintable() and '"' not in key and "\\" not in key


def _revision_json(
    key: str,
    revision: CalculationRevision,
    *,
    base: tuple[_SplitCatalogue, _ValidatedCatalogue] | None,
    context: Mapping[str, object],
) -> tuple[str, str]:
    """One revision's JSON for a catalogue write, with the fingerprint of its bytes.

    The JSON is copied from ``base``, the row being replaced, only for the very
    revision object it was validated as and only when that stored JSON is known
    to be the object's serialization; otherwise the revision is serialized. A
    serialization equal to what the row stores keeps that row's fingerprint, so
    a later read sees the same bytes it validated.
    """
    stored: str | None = None
    if base is not None and key in base[0].layout.spans:
        split, validated = base
        if validated.catalogue.already_validated(key) is revision and key in validated.serialized_as_stored:
            return split.revision_json(key), split.fingerprints[key]
        stored = split.revision_json(key)
    text = revision.model_dump_json(context=dict(context))
    if base is not None and text == stored:
        return text, base[0].fingerprints[key]
    return text, sha256_hex(text.encode())


def _serialized_as_stored(
    reused: Mapping[str, CalculationRevision],
    *,
    held: _ValidatedCatalogue,
    written: _WrittenCatalogue | None,
    operation: PinnedAuthorityOperation,
) -> frozenset[str]:
    """The keys of ``reused`` whose stored JSON is exactly what their revision serializes to.

    A reused revision keeps what was known of the same bytes; a revision whose
    stored JSON this process wrote from that very object under the same
    operation is known from the write. A revision decoded afresh is a new
    object, so nothing is known of it.
    """
    known: set[str] = set()
    for key, revision in reused.items():
        if key in held.serialized_as_stored:
            known.add(key)
            continue
        written_from = (
            None if written is None or written.operation is not operation else written.serialized_from.get(key)
        )
        if written_from is not None and written_from() is revision:
            known.add(key)
    return frozenset(known)


def _catalogue_validation_context(
    aggregate_context: CalculationRevisionAggregateContext,
    rendering_bodies: Mapping[str, SavedRenderingBody],
    *,
    authority: GovernedFactSource,
) -> dict[str, object]:
    """The validation context a stored catalogue is decoded under, whole or merged from reused revisions."""
    return authority_context(
        authority,
        extra={
            CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: aggregate_context,
            "secure_calculation_revision": True,
            SAVED_RENDERING_BODIES_CONTEXT: rendering_bodies,
        },
    )


def _persistence_refusal(
    message: str, reason: str, *, named: Mapping[str, str] | None = None
) -> CalculationRevisionPersistenceError:
    return CalculationRevisionPersistenceError(
        message,
        translated_message=_CALCULATION_PERSISTENCE_MESSAGE,
        context={"reason": reason, **(named or {})},
    )


def _named_revisions(
    payload: bytes,
    *,
    rendering_digest: str | None = None,
    revision_key: str | None = None,
) -> dict[str, str]:
    """Name the stored revisions a failed read concerns: their work units and calculation revisions.

    A revision is named when it refers to ``rendering_digest`` or is stored
    under ``revision_key``. Only identifiers are read, never a stored value; a
    payload that is not plain JSON names nothing.
    """
    try:
        decoded: object = json.loads(payload)
    except ValueError:
        return {}
    revisions = _stored_revision_objects(decoded.get("payload")) if is_object_mapping(decoded) else None
    if revisions is None:
        return {}
    named: list[tuple[str, str]] = []
    for key, revision in revisions.items():
        if revision_key is not None and key != revision_key:
            continue
        if rendering_digest is not None:
            rendering = revision.get("rendering_snapshot")
            if not is_object_mapping(rendering) or rendering.get("rendering_digest") != rendering_digest:
                continue
        work_unit_id = revision.get("work_unit_id")
        revision_id = revision.get("calculation_revision_id", key)
        named.append((str(work_unit_id), str(revision_id)))
    if not named:
        return {}
    context = {"work_unit_id": named[0][0], "calculation_revision_id": named[0][1]}
    if len(named) > 1:
        context["work_unit_ids"] = ",".join(sorted({work_unit for work_unit, _ in named}))
        context["revision_count"] = str(len(named))
    return context


def _failed_revision_key(error: ValidationError) -> str | None:
    """The stored key of the first revision a catalogue validation error lies in, read from its location."""
    for detail in error.errors(include_url=False, include_context=False, include_input=False):
        location = detail.get("loc", ())
        for index in range(len(location) - 1):
            key = location[index + 1]
            if location[index] == "revisions" and isinstance(key, str):
                return key
    return None


def _referenced_rendering_digests(payload: bytes) -> tuple[str, ...]:
    """Return the distinct rendering digests a stored catalogue refers to, in sorted order.

    Raises:
        CalculationRevisionPersistenceError: The payload is not a catalogue
            envelope, or a rendering names a storage form this reader does
            not know.
    """
    # Each refusal is raised outside its handler so the decoder failure, which
    # can quote stored bytes, is not chained onto the redacted error.
    stored: _StoredCatalogueEnvelope | None = None
    with contextlib.suppress(ValidationError):
        stored = _stored_catalogue_renderings().validate_json(payload)
    if stored is None:
        raise _persistence_refusal("calculation-revision catalogue payload is invalid", "invalid_payload")
    digests: set[str] = set()
    for revision in stored["payload"]["revisions"].values():
        known_form = True
        digest: str | None = None
        try:
            digest = saved_rendering_reference_digest(revision.get("rendering_snapshot"))
        except ValueError:
            known_form = False
        if not known_form:
            raise _persistence_refusal(
                "calculation revision names an unknown rendering storage form", "unknown_rendering_form"
            )
        if digest is not None:
            digests.add(digest)
    return tuple(sorted(digests))


def _governed_failure_named(
    catalogue: CalculationRevisionCatalogue, *, authority: GovernedFactSource
) -> dict[str, str] | None:
    """Name the first revision that does not validate under ``authority`` on its own."""
    for revision in catalogue.values():
        failed = False
        try:
            validate_governed_model(revision, authority=authority)
        except (ValidationError, CadrumoError, ValueError):
            failed = True
        if failed:
            return {"work_unit_id": revision.work_unit_id, "calculation_revision_id": revision.calculation_revision_id}
    return None


def _require_parent(
    work_unit_id: str,
    calculation_revision_id: str,
    coordinate: RegistrySnapshotRef | None,
    *,
    work_units: WorkUnitCatalogue,
) -> None:
    """Refuse a revision whose parent WorkUnit is not persisted or whose coordinate differs from its parent's.

    ``None`` stands for a stored coordinate that does not read as one, which
    the revision's own read refuses; only its parent is required here.
    """
    work_unit = work_units.get(work_unit_id)
    named = {"work_unit_id": work_unit_id, "calculation_revision_id": calculation_revision_id}
    if work_unit is None:
        raise CalculationRevisionPersistenceError(
            "calculation revision has no persisted parent WorkUnit",
            translated_message=_CALCULATION_PERSISTENCE_MESSAGE,
            context={"reason": "missing_parent_work_unit", **named},
        )
    expected = RegistrySnapshotRef(
        modelo=work_unit.modelo,
        revision_id=work_unit.revision_id,
        modelo_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
    )
    if coordinate is not None and coordinate != expected:
        raise CalculationRevisionPersistenceError(
            "calculation revision registry coordinate disagrees with its parent WorkUnit",
            translated_message=_CALCULATION_PERSISTENCE_MESSAGE,
            context={"reason": "parent_registry_coordinate_mismatch", **named},
        )


def _copy_base(
    stored_row: _LoadedRow | None, operation: PinnedAuthorityOperation
) -> tuple[_SplitCatalogue, _ValidatedCatalogue] | None:
    """The row a write replaces, split by its known layout, when it was read under ``operation``."""
    if stored_row is None or stored_row.validated.inputs.operation is not operation:
        return None
    layout = stored_row.validated.layout
    if layout is None:
        return None
    return _SplitCatalogue(text=stored_row.payload.decode(), layout=layout), stored_row.validated


def _carried_keys(
    catalogue: CalculationRevisionCatalogue,
    stored_row: _LoadedRow | None,
    base: tuple[_SplitCatalogue, _ValidatedCatalogue] | None,
) -> frozenset[str]:
    """The keys of ``catalogue`` whose revision no one has read, so the write carries its stored bytes over.

    Only a catalogue descending from the very read of the row the write
    replaces has them: its unread revisions are that row's stored revisions.
    Any other catalogue has none, and every revision it holds is validated.
    """
    revisions = catalogue.revisions
    if stored_row is None or base is None or not isinstance(revisions, RevisionsValidatedOnFirstRead):
        return frozenset()
    read = stored_row.validated.catalogue.revisions
    if not isinstance(read, RevisionsValidatedOnFirstRead) or read.origin is not revisions.origin:
        return frozenset()
    spans = base[0].layout.spans
    return frozenset(key for key in revisions if revisions.already_validated(key) is None and key in spans)


def _require_carried_parents(
    carried: Collection[str], split: _SplitCatalogue, *, work_units: WorkUnitCatalogue
) -> None:
    """Check each carried revision's key, identity and parent from its stored JSON, decoding no revision.

    A stored coordinate that does not read as one is left to the revision's own
    read, which refuses it.

    Raises:
        CalculationRevisionPersistenceError: A carried revision is stored under
            a key that is not its id, or its parent WorkUnit is missing or
            disagrees with its coordinate.
    """
    layout = split.layout
    for key in carried:
        if layout.identities.get(key) != key:
            raise _persistence_refusal(
                "calculation-revision catalogue payload is invalid",
                "invalid_payload",
                named={"work_unit_id": layout.work_units[key], "calculation_revision_id": key},
            )
        coordinate_json = layout.coordinates.get(key)
        coordinate: RegistrySnapshotRef | None = None
        if coordinate_json is not None:
            with contextlib.suppress(ValidationError):
                coordinate = RegistrySnapshotRef.model_validate_json(coordinate_json)
        _require_parent(layout.work_units[key], key, coordinate, work_units=work_units)


class CalculationRevisionCatalogueRepository:
    """Repository over encrypted SQL-backed calculation-revision catalogue storage.

    :data:`~adapters.persistence.storage.secure_object_namespaces.MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE`
    is the central namespace, schema-version, sensitivity, and singleton-key
    contract for the encrypted :class:`CalculationRevisionCatalogue` row. The
    write path (``to_secure_object_write_unit`` / ``save`` / ``exists``) composes
    :class:`~adapters.persistence.profile.secure_enveloped_document.ProfileEnvelopedModelSecurePersistence`
    for the shared Envelope-construction mechanic and adds the rendering-snapshot
    rows its revisions refer to; both read doors share
    one decoder here because it translates a classification or schema-version mismatch
    into :class:`CalculationRevisionPersistenceError` via
    :func:`~domain.modelos.errors.raise_catalogue_integrity_error`, and runs the
    post-load ledger-evidence coverage gate
    (:func:`~domain.modelos.calculation_revision.assert_revision_snapshot_evidence_coverage`) the
    shared kernel has no domain knowledge of. The class exposes the concrete
    load/save implementation behind
    :class:`~CalculationRevisionCatalogueRepositoryProtocol`.
    """

    def __init__(
        self,
        *,
        bucket_id: str | None = None,
        objects: SecureObjectRepository | None = None,
        m303_rectificativa_taxpayer_tax_id: SubjectTaxId | None = None,
    ) -> None:
        """Bind the repository to a bucket id and/or an explicit secure-object store."""
        self._bucket_id = bucket_id.strip() if bucket_id is not None else None
        self._m303_rectificativa_taxpayer_tax_id = m303_rectificativa_taxpayer_tax_id
        self._last_validated: _ValidatedCatalogue | None = None
        self._loaded: _LoadedRow | None = None
        if objects is not None:
            self._objects = objects
        else:
            self._bucket_id = resolve_repository_bucket_id(
                bucket_id,
                error_type=CalculationRevisionPersistenceError,
            )
            self._objects = secure_object_repository_for_bucket(self._bucket_id)
        self._storage = ProfileEnvelopedModelSecurePersistence(
            objects=self._objects,
            definition=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE,
            model_type=CalculationRevisionCatalogue,
            empty_document=CalculationRevisionCatalogue,
            serialization_context=_CATALOGUE_SERIALIZATION_CONTEXT,
        )

    @property
    def bucket_id(self) -> str | None:
        """Identifier of the per-profile storage bucket this repository reads and writes.

        A modelo (an AEAT tax form or declaration) carries calculation revisions
        per filing profile, and each profile owns its own encrypted bucket. This
        property exposes the resolved bucket identifier, or ``None`` when the
        repository was constructed against a caller-supplied
        :class:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`
        rather than a resolved bucket.

        Returns:
            The trimmed bucket identifier, or ``None`` when no bucket was resolved.
        """
        return self._bucket_id

    def exists(self) -> bool:
        """Report whether a calculation-revision catalogue has been persisted.

        Checks the encrypted store for an object under this repository's namespace
        and key without decrypting or validating it, so a ``True`` result attests
        to presence only, not integrity.

        Returns:
            ``True`` when a stored catalogue object exists, ``False`` otherwise.
        """
        return self._storage.exists()

    def load(self, *, operation: PinnedAuthorityOperation) -> CalculationRevisionCatalogue:
        """Load and decrypt the persisted calculation-revision catalogue.

        A calculation revision is a dated, computed version of a modelo's casilla
        values (a casilla is a numbered box on an AEAT form); the catalogue is the
        keyed collection of those revisions. The stored record is decrypted, its
        :class:`~adapters.persistence.storage.envelope.contract.Envelope` parsed, and its
        sensitivity classification and schema version checked before the payload
        is returned. When nothing has been persisted yet, an empty
        :class:`CalculationRevisionCatalogue` is returned rather than raising.

        Returns:
            The persisted :class:`CalculationRevisionCatalogue`, or an empty one when no
            record exists.

        Raises:
            :class:`~CalculationRevisionPersistenceError`: If
                the stored record fails the FINANCIAL classification check, or its
                envelope schema version exceeds the version this consumer
                supports, or an integrity error surfaces while decrypting and
                decoding the record.
        """
        catalogue, _revision_id = self._load_revisioned(operation=operation)
        return catalogue

    def load_revision(
        self, calculation_revision_id: str, *, operation: PinnedAuthorityOperation
    ) -> CalculationRevision | None:
        """Return the one stored revision under ``calculation_revision_id``, validating no other.

        The row is read and its envelope validated as :meth:`load` reads and
        validates them; then only this revision is decoded, with every check a
        read of it from :meth:`load` gives, and only the rendering rows it refers
        to are read. A revision this repository, or an earlier operation of the
        same session, validated from the very bytes stored now under the same
        operation and day is returned as validated. A payload this reader cannot
        locate every revision in, or whose envelope refuses, is read as
        :meth:`load` reads it, so it refuses as that read does.

        Raises:
            :class:`~CalculationRevisionPersistenceError`: As :meth:`load`
                refuses the row, or as reading this revision from it refuses.
        """
        record = self._stored_record()
        if record is None:
            return None
        payload_digest = sha256_hex(record.payload)
        engine = self._objects.engine
        held = self._held_validation(engine)
        split = _stored_split(
            record.payload,
            payload_digest,
            held=held,
            written=_SESSION_VALIDATED_CATALOGUES.written(engine, payload_digest),
        )
        if split is None or not split.layout.names_every_work_unit:
            return self.load(operation=operation).get(calculation_revision_id)
        aggregate_context = self._calculation_revision_aggregate_context(
            operation=operation, amended=bool(split.layout.amended)
        )
        try:
            self._validated_catalogue(
                split.without(frozenset(split.keys)), aggregate_context=aggregate_context, authority=operation
            )
        except CalculationRevisionPersistenceError:
            return self.load(operation=operation).get(calculation_revision_id)
        if calculation_revision_id not in split.layout.spans:
            return None
        stored_digest = split.layout.renderings.get(calculation_revision_id)
        referenced = () if stored_digest is None else (stored_digest,)
        current = (
            self._objects.peek_many_revision_ids(MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE.namespace, referenced)
            if referenced
            else {}
        )
        inputs = _ValidationInputs(
            revision_id=record.revision_id,
            payload_digest=payload_digest,
            operation=operation,
            validated_on=today_madrid(),
            aggregate_context=aggregate_context,
            rendering_rows=tuple((digest, current.get(digest)) for digest in referenced),
        )
        reused, renderings, _unchanged = self._reusable_validations(held, inputs=inputs, split=split, current=current)
        carried = reused.get(calculation_revision_id)
        if carried is not None:
            return carried
        return self._validated_stored_revision(
            calculation_revision_id,
            payload=record.payload,
            split=split,
            inputs=inputs,
            renderings=renderings,
            referenced=frozenset(referenced),
            rows=current,
        )

    def _stored_record(self) -> SecureObjectRecord | None:
        """Read the catalogue row, refusing a classification or schema version this reader does not accept."""
        from ..storage.errors import ClassificationError, EnvelopeVersionError

        _catalogue_phase("load_store_begin")
        try:
            record = self._objects.load(
                MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
                MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
                expected_class=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.sensitivity,
                max_supported_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
            )
        except (ClassificationError, EnvelopeVersionError) as exc:
            raise_catalogue_integrity_error(
                exc,
                error_cls=CalculationRevisionPersistenceError,
                label="calculation-revision",
                translated_message=_CALCULATION_PERSISTENCE_MESSAGE,
                logger=_LOGGER,
            )
        _catalogue_phase("load_store_end")
        return record

    def _row_last_read_if_still_stored(self) -> _ReadRow | None:
        """Return the row this repository last read while the store still holds that very revision of it.

        A row's revision id is derived from its payload and ciphertext hashes
        and its predecessor, so an equal id names the bytes already read. The
        store answers from the revision column alone.
        """
        loaded = self._loaded
        if loaded is None:
            return None
        object_key = MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key()
        stored = self._objects.peek_many_revision_ids(
            MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace, (object_key,)
        )
        if stored.get(object_key) != loaded.revision_id:
            return None
        return _ReadRow(
            revision_id=loaded.revision_id,
            payload=loaded.payload,
            payload_digest=loaded.payload_digest,
            split=loaded.split,
        )

    def _load_revisioned(self, *, operation: PinnedAuthorityOperation) -> tuple[CalculationRevisionCatalogue, str]:
        """Validate one fresh record with one captured parent catalogue for either read door.

        The row's stored revision is always asked for and its authorities are
        always captured afresh. A row still at the revision this repository last
        read holds the bytes it read then, so they are not fetched and decrypted
        again; any other row is read whole. Only when every input of the
        validation is the one this repository last validated -- the same row
        revision and bytes, the same pinned operation and governed facts, the
        same day and equal parent authorities -- is that result returned instead
        of decoding the same bytes again.
        """
        record = self._row_last_read_if_still_stored()
        if record is None:
            stored = self._stored_record()
            if stored is None:
                self._loaded = None
                return CalculationRevisionCatalogue(), ABSENT_SECURE_OBJECT_REVISION_ID
            record = _ReadRow(
                revision_id=stored.revision_id, payload=stored.payload, payload_digest=sha256_hex(stored.payload)
            )
        _catalogue_phase("load_validation_begin")
        payload_digest = record.payload_digest
        engine = self._objects.engine
        held = self._held_validation(engine)
        written = _SESSION_VALIDATED_CATALOGUES.written(engine, payload_digest)
        split = record.split
        if split is None:
            split = _stored_split(record.payload, payload_digest, held=held, written=written)
        aggregate_context = self._calculation_revision_aggregate_context(
            operation=operation, amended=split is None or bool(split.layout.amended)
        )
        validated = None
        if split is not None and split.layout.names_every_work_unit:
            validated = self._validated_on_first_read(
                record.payload,
                split,
                inputs=_ValidationInputs(
                    revision_id=record.revision_id,
                    payload_digest=payload_digest,
                    operation=operation,
                    validated_on=today_madrid(),
                    aggregate_context=aggregate_context,
                    rendering_rows=(),
                ),
                held=held,
                written=written,
            )
        if validated is None:
            validated = self._validated_whole(
                record.payload,
                revision_id=record.revision_id,
                payload_digest=payload_digest,
                operation=operation,
                aggregate_context=aggregate_context,
                held=held,
            )
        self._loaded = _LoadedRow(
            revision_id=record.revision_id,
            payload=record.payload,
            payload_digest=payload_digest,
            split=split,
            validated=validated,
        )
        _catalogue_phase("load_validation_end")
        return validated.catalogue, record.revision_id

    def _validated_whole(
        self,
        payload: bytes,
        *,
        revision_id: str,
        payload_digest: str,
        operation: PinnedAuthorityOperation,
        aggregate_context: CalculationRevisionAggregateContext,
        held: _ValidatedCatalogue | None,
    ) -> _ValidatedCatalogue:
        """Validate a payload that does not split into its revisions whole, as soon as it is read."""
        engine = self._objects.engine
        referenced = (
            held.referenced_digests
            if held is not None and held.referenced_digests is not None and held.inputs.payload_digest == payload_digest
            else _referenced_rendering_digests(payload)
        )
        rendering_revisions = (
            self._objects.peek_many_revision_ids(MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE.namespace, referenced)
            if referenced
            else {}
        )
        inputs = _ValidationInputs(
            revision_id=revision_id,
            payload_digest=payload_digest,
            operation=operation,
            validated_on=today_madrid(),
            aggregate_context=aggregate_context,
            rendering_rows=tuple((digest, rendering_revisions.get(digest)) for digest in referenced),
        )
        complete = len(rendering_revisions) == len(referenced)
        if held is not None and held.referenced_digests is not None and held.inputs.matches(inputs) and complete:
            validated = held
        else:
            with _SESSION_VALIDATED_CATALOGUES.validation_turn():
                # A reader that validated while this one waited left its result with the session.
                newest = _SESSION_VALIDATED_CATALOGUES.held(engine) or held
                if (
                    newest is not None
                    and newest.referenced_digests is not None
                    and newest.inputs.matches(inputs)
                    and complete
                ):
                    validated = newest
                    self._last_validated = newest
                else:
                    validated = self._validate_afresh(payload, inputs=inputs, held=newest, referenced=referenced)
        _OVERRIDE_FREE_PAYLOADS.remember(payload, validated.catalogue.values())
        return validated

    def _validate_afresh(
        self,
        payload: bytes,
        *,
        inputs: _ValidationInputs,
        held: _ValidatedCatalogue | None,
        referenced: tuple[str, ...],
    ) -> _ValidatedCatalogue:
        """Validate and hold ``payload`` whole, verifying only the rendering bodies ``held`` cannot vouch for."""
        began = perf_counter()
        reused = {} if held is None else held.reusable_rendering_bodies(inputs)
        rendering_bodies = {
            **reused,
            **self._verified_rendering_bodies(
                tuple(digest for digest in referenced if digest not in reused),
                authority=inputs.operation,
                catalogue_payload=payload,
            ),
        }
        catalogue = self._validated_catalogue(
            payload,
            aggregate_context=inputs.aggregate_context,
            authority=inputs.operation,
            rendering_bodies=rendering_bodies,
        )
        validated = _ValidatedCatalogue(
            inputs=inputs,
            catalogue=catalogue,
            referenced_digests=referenced,
            renderings=_VerifiedRenderings(
                {digest: (rendering_bodies[digest], row) for digest, row in inputs.rendering_rows}
            ),
            layout=None,
            serialized_as_stored=frozenset(),
        )
        self._remember_validation(validated, reused=0, held=held, began=began)
        return validated

    def _validated_on_first_read(
        self,
        payload: bytes,
        split: _SplitCatalogue,
        *,
        inputs: _ValidationInputs,
        held: _ValidatedCatalogue | None,
        written: _WrittenCatalogue | None,
    ) -> _ValidatedCatalogue | None:
        """Hold ``payload`` as a catalogue whose revisions are each validated the first time one is read.

        The envelope around the revisions is validated now; when it refuses,
        nothing is held and ``None`` is returned, so that the whole read gives
        the refusal it gives for those bytes, which may name a revision that
        refuses before the envelope does. A revision ``held``
        validated from the very bytes stored now, under the same operation, day
        and, where it reads it, aggregate context, with its rendering's row
        unchanged, is carried over validated; when that holds of everything
        ``held`` validated and the row and every rendering row are the ones it
        was read from, ``held`` itself is returned.

        No rendering row is read now: only the revision each row has is
        recorded, and a revision's own rows are read when it is first read.
        """
        engine = self._objects.engine
        referenced = tuple(sorted(set(split.layout.renderings.values())))
        current = (
            self._objects.peek_many_revision_ids(MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE.namespace, referenced)
            if referenced
            else {}
        )
        inputs = replace(inputs, rendering_rows=tuple((digest, current.get(digest)) for digest in referenced))
        with _SESSION_VALIDATED_CATALOGUES.validation_turn():
            # A reader that held this row while this one waited left its result with the session.
            newest = _SESSION_VALIDATED_CATALOGUES.held(engine) or held
            began = perf_counter()
            reused, renderings, unchanged = self._reusable_validations(
                newest, inputs=inputs, split=split, current=current
            )
            if newest is not None and newest.referenced_digests is None and newest.inputs.matches(inputs) and unchanged:
                self._last_validated = newest
                return newest
            try:
                self._validated_catalogue(
                    split.without(frozenset(split.keys)),
                    aggregate_context=inputs.aggregate_context,
                    authority=inputs.operation,
                )
            except CalculationRevisionPersistenceError:
                return None
            reads = _RevisionsReadOnDemand(
                partial(
                    self._validated_stored_revision,
                    payload=payload,
                    split=split,
                    inputs=inputs,
                    renderings=renderings,
                    referenced=frozenset(referenced),
                    rows=current,
                ),
                payload=payload,
                stored=len(split.keys),
                validated=reused.values(),
            )
            validated = _ValidatedCatalogue(
                inputs=inputs,
                catalogue=CalculationRevisionCatalogue.validated_on_first_read(
                    RevisionsValidatedOnFirstRead(split.layout.work_units, reads.decode, validated=reused)
                ),
                referenced_digests=None,
                renderings=renderings,
                layout=split.layout,
                serialized_as_stored=(
                    frozenset()
                    if newest is None
                    else _serialized_as_stored(reused, held=newest, written=written, operation=inputs.operation)
                ),
            )
            self._remember_validation(validated, reused=len(reused), held=newest, began=began)
            return validated

    def _reusable_validations(
        self,
        held: _ValidatedCatalogue | None,
        *,
        inputs: _ValidationInputs,
        split: _SplitCatalogue,
        current: Mapping[str, str | None],
    ) -> tuple[dict[str, CalculationRevision], _VerifiedRenderings, bool]:
        """The revisions and rendering bodies ``held`` validated that ``split`` may carry over, decoding none.

        A revision is carried over only from the very bytes stored now, under
        the same operation and day, with the body of its rendering carried
        over, and, where its validation reads the aggregate context, a
        rectificativa, under an equal one; every write of a work unit moves
        that context, and the other revisions validate the same under any. Its
        parent coordinates are checked against the work units read now, as a
        whole read checks them, and a revision they refuse is left to be
        refused when it is read. Reports, last, whether every rendering row
        ``held`` verified still has the revision it was verified at, read as
        ``current`` gives each referenced row's revision now.
        """
        if (
            held is None
            or held.inputs.operation is not inputs.operation
            or held.inputs.validated_on != inputs.validated_on
        ):
            return {}, _VerifiedRenderings(), False
        verified = held.renderings.held()
        bodies = {
            digest: body_at
            for digest, body_at in verified.items()
            if body_at[1] is not None and current.get(digest) == body_at[1]
        }
        same_aggregate = held.inputs.aggregate_context == inputs.aggregate_context
        reusable: dict[str, CalculationRevision] = {}
        held_fingerprints = {} if held.layout is None else held.layout.fingerprints
        for key, fingerprint in split.fingerprints.items():
            revision = held.catalogue.already_validated(key) if held_fingerprints.get(key) == fingerprint else None
            if (
                revision is not None
                and (same_aggregate or not revision_is_validated_against_its_aggregate(revision))
                and _rendering_was_reused(revision, bodies)
                and self._parent_coordinates_hold(revision, work_units=inputs.aggregate_context.work_units)
            ):
                reusable[key] = revision
        return reusable, _VerifiedRenderings(bodies), len(bodies) == len(verified)

    def _parent_coordinates_hold(self, revision: CalculationRevision, *, work_units: WorkUnitCatalogue) -> bool:
        refused = False
        try:
            self._require_parent_coordinates((revision,), work_units=work_units)
        except CalculationRevisionPersistenceError:
            refused = True
        return not refused

    def _remember_validation(
        self, validated: _ValidatedCatalogue, *, reused: int, held: _ValidatedCatalogue | None, began: float
    ) -> None:
        self._last_validated = validated
        _SESSION_VALIDATED_CATALOGUES.remember(self._objects.engine, validated)
        # A write makes the next read decode what it changed; how much it decoded says why a read was slow.
        diagnostic_event(
            _LOGGER,
            "calculation_catalogue_validated",
            fields={
                "revisions": len(validated.catalogue),
                "revisions_reused": reused,
                "validation_held": held is not None,
                "validated_ms": round((perf_counter() - began) * 1000),
            },
            level=logging.INFO,
        )

    def _held_validation(self, engine: Engine) -> _ValidatedCatalogue | None:
        """This repository's last validation, else the one an earlier operation left with the session."""
        if self._last_validated is not None:
            return self._last_validated
        return _SESSION_VALIDATED_CATALOGUES.held(engine)

    def _verified_rendering_bodies(
        self,
        digests: tuple[str, ...],
        *,
        authority: GovernedFactSource,
        catalogue_payload: bytes,
    ) -> dict[str, SavedRenderingBody]:
        """Load and verify the stored body of every referenced rendering digest.

        Raises:
            CalculationRevisionPersistenceError: As
                :meth:`_verified_fetched_bodies` refuses the rows read now.
        """
        return self._verified_fetched_bodies(
            self._fetched_rendering_rows(digests),
            digests,
            authority=authority,
            catalogue_payload=catalogue_payload,
        )

    def _fetched_rendering_rows(self, digests: tuple[str, ...]) -> _FetchedRenderingRows:
        """Read the stored row of every rendering digest in one storage access, decoding none.

        Each row's AEAD and revision lineage are checked by the store. Only
        when that one access refuses is each row read alone, to know which
        cannot be read; when every row then reads alone, or the store returns
        a row no digest asked for, the refusal is not one row's and refuses
        every rendering.
        """
        if not digests:
            return _FetchedRenderingRows(rows=(), unreadable=(), unexplained=False)
        from ..storage.errors import ClassificationError, DecryptionError, EnvelopeVersionError

        definition = MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE

        def refuse_other_version(_keys: tuple[str, ...]) -> None:
            raise _persistence_refusal(
                "saved rendering snapshot row has an unsupported schema version", "rendering_snapshot_unreadable"
            )

        def load_rows(keys: tuple[str, ...]) -> tuple[SecureObjectRecord, ...] | None:
            with contextlib.suppress(ClassificationError, DecryptionError, EnvelopeVersionError):
                return tuple(
                    self._objects.load_many_current(
                        definition.namespace,
                        keys,
                        expected_class=definition.sensitivity,
                        current_version=definition.schema_version,
                        refuse_legacy=refuse_other_version,
                    )
                )
            return None

        records = load_rows(digests)
        unreadable: list[str] = []
        if records is None:
            alone: list[SecureObjectRecord] = []
            for digest in digests:
                read = load_rows((digest,))
                if read is None:
                    unreadable.append(digest)
                else:
                    alone.extend(read)
            if not unreadable:
                return _FetchedRenderingRows(rows=(), unreadable=(), unexplained=True)
            records = tuple(alone)
        digest_by_key = {secure_object_key_digest(digest): digest for digest in digests}
        rows: list[tuple[str, bytes, str]] = []
        for stored in records:
            digest = digest_by_key.get(bytes(stored.object_key))
            if digest is None:
                return _FetchedRenderingRows(rows=(), unreadable=(), unexplained=True)
            rows.append((digest, stored.payload, stored.revision_id))
        return _FetchedRenderingRows(rows=tuple(rows), unreadable=tuple(unreadable), unexplained=False)

    def _verified_fetched_bodies(
        self,
        fetched: _FetchedRenderingRows,
        digests: tuple[str, ...],
        *,
        authority: GovernedFactSource,
        catalogue_payload: bytes,
    ) -> dict[str, SavedRenderingBody]:
        """Verify the body of every rendering digest in ``digests`` from the rows ``fetched`` read.

        Each row's envelope classification and version are checked here, and
        its body must recompute the digest it is stored under. A missing,
        unreadable or mismatched row refuses: a reader never drops a rendering
        or substitutes one.

        Raises:
            CalculationRevisionPersistenceError: Typed by reason
                ``rendering_snapshot_missing``, ``rendering_snapshot_unreadable`` or
                ``rendering_snapshot_digest_mismatch``; a body that no longer
                validates under the current authority refuses as
                ``invalid_payload``, exactly as the same rendering embedded in
                the catalogue does.
        """
        if not digests:
            return {}
        wanted = frozenset(digests)
        unreadable = next((digest for digest in fetched.unreadable if digest in wanted), None)
        if unreadable is not None or fetched.unexplained:
            raise _persistence_refusal(
                "saved rendering snapshot row is unreadable",
                "rendering_snapshot_unreadable",
                named=None if unreadable is None else _named_revisions(catalogue_payload, rendering_digest=unreadable),
            )
        bodies: dict[str, SavedRenderingBody] = {}
        for digest, payload, _row_revision in fetched.rows:
            if digest not in wanted:
                continue
            named = partial(_named_revisions, catalogue_payload, rendering_digest=digest)
            body = self._decoded_rendering_body(payload, object_key=digest, authority=authority, named=named)
            if not body.holds_rendering_digest(digest):
                raise _persistence_refusal(
                    "saved rendering snapshot row does not hold the body of its digest",
                    "rendering_snapshot_digest_mismatch",
                    named=named(),
                )
            bodies[digest] = body
        missing = tuple(digest for digest in digests if digest not in bodies)
        if missing:
            raise _persistence_refusal(
                "saved rendering snapshot row is missing",
                "rendering_snapshot_missing",
                named=_named_revisions(catalogue_payload, rendering_digest=missing[0]),
            )
        return bodies

    @staticmethod
    def _decoded_rendering_body(
        payload: bytes,
        *,
        object_key: str,
        authority: GovernedFactSource,
        named: Callable[[], dict[str, str]],
    ) -> SavedRenderingBody:
        """Decode one stored rendering body and check its envelope's classification and version.

        The body's registry snapshot is handed over cut into its stored members,
        so a member already validated from the same bytes is not parsed again.
        """
        from ..storage.errors import ClassificationError, EnvelopeVersionError

        definition = MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE
        unreadable = False
        invalid = False
        decoded: SavedRenderingBody | None = None
        cut = _cut_rendering_body(payload, authority=authority)
        try:
            decoded = decode_governed_envelope_payload(
                payload if cut is None else cut[0],
                namespace=definition.namespace,
                object_key=object_key,
                expected_classification=definition.sensitivity,
                expected_schema_version=definition.schema_version,
                model_type=SavedRenderingBody,
                authority=authority,
                extra_context=None if cut is None else {SAVED_REGISTRY_MEMBERS_CONTEXT: cut[1]},
            )
        except (ClassificationError, EnvelopeVersionError):
            unreadable = True
        except (ValidationError, RegistryValidationError, TypeError):
            invalid = True
        if unreadable:
            raise _persistence_refusal(
                "saved rendering snapshot envelope does not match its namespace",
                "rendering_snapshot_unreadable",
                named=named(),
            )
        if invalid or decoded is None:
            raise _persistence_refusal("saved rendering snapshot payload is invalid", "invalid_payload", named=named())
        return decoded

    def _validated_catalogue(
        self,
        payload: bytes,
        *,
        aggregate_context: CalculationRevisionAggregateContext,
        authority: GovernedFactSource,
        rendering_bodies: dict[str, SavedRenderingBody] | None = None,
    ) -> CalculationRevisionCatalogue:
        """Decode and validate one stored payload against the authorities it was read with.

        ``rendering_bodies`` supplies the verified body of every rendering the
        payload refers to by digest; embedded renderings need none. The payload
        may hold every stored revision, one of them or none, when only its
        envelope is checked.
        """
        from ..storage.envelope.contract import Envelope
        from ..storage.schema_lineage import (
            inner_envelope_classification_is_expected,
            inner_envelope_version_is_current,
        )

        validation_context = _catalogue_validation_context(
            aggregate_context,
            rendering_bodies or {},
            authority=authority,
        )
        envelope: Envelope[CalculationRevisionCatalogue] | None = None
        failed_key: str | None = None
        validation_failed = False
        try:
            envelope = Envelope[CalculationRevisionCatalogue].model_validate_json(
                payload,
                context=validation_context,
            )
        except ValidationError as error:
            validation_failed = True
            failed_key = _failed_revision_key(error)
        if validation_failed or envelope is None:
            raise _persistence_refusal(
                "calculation-revision catalogue payload is invalid",
                "invalid_payload",
                named=None if failed_key is None else _named_revisions(payload, revision_key=failed_key),
            )
        if not inner_envelope_classification_is_expected(
            envelope.classification, MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.sensitivity
        ):
            _LOGGER.error(
                "calculation-revision catalogue classification mismatch",
                extra={
                    "expected_classification": MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.sensitivity.value,
                    "actual_classification": envelope.classification.value,
                },
            )
            raise CalculationRevisionPersistenceError(
                "calculation-revision catalogue classification mismatch",
                translated_message=_CALCULATION_PERSISTENCE_MESSAGE,
                context={
                    "reason": "classification_mismatch",
                    "expected_classification": MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.sensitivity.value,
                    "actual_classification": envelope.classification.value,
                },
            )
        if not inner_envelope_version_is_current(
            envelope.schema_version, MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version
        ):
            _LOGGER.error(
                "calculation-revision catalogue envelope version unsupported",
                extra={
                    "stored_schema_version": envelope.schema_version,
                    "max_supported_version": MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
                },
            )
            raise CalculationRevisionPersistenceError(
                "calculation-revision catalogue envelope version unsupported",
                translated_message=_CALCULATION_PERSISTENCE_MESSAGE,
                context={
                    "reason": "unsupported_envelope_version",
                    "stored_schema_version": envelope.schema_version,
                    "max_supported_version": MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
                },
            )
        decoded = envelope.payload
        governed_failed = False
        try:
            validate_governed_model(decoded, authority=authority)
        except (ValidationError, CadrumoError, ValueError):
            governed_failed = True
        if governed_failed:
            raise _persistence_refusal(
                "calculation-revision catalogue payload is invalid",
                "invalid_payload",
                named=_governed_failure_named(decoded, authority=authority),
            )
        # Post-roundtrip coverage gate: every loaded revision's bundled
        # ledger evidence must cover the same contributor set as its
        # fingerprint snapshot. A row silently dropped after persistence
        # surfaces here on load rather than shipping an unexplainable casilla.
        for revision in decoded.values():
            assert_revision_snapshot_evidence_coverage(revision)
        self._require_parent_coordinates(decoded.values(), work_units=aggregate_context.work_units)
        return decoded

    def _validated_stored_revision(
        self,
        key: str,
        *,
        payload: bytes,
        split: _SplitCatalogue,
        inputs: _ValidationInputs,
        renderings: _VerifiedRenderings,
        referenced: frozenset[str],
        rows: Mapping[str, str | None],
    ) -> CalculationRevision:
        """Decode and validate the revision stored under ``key`` with every check a whole read gives it.

        The revision is validated as the one revision of the stored envelope,
        so its rendering's storage form, the verified body of its rendering,
        every revision validator, the catalogue key, the governed facts, its
        evidence coverage and its parent coordinates are checked against the
        authorities the row was read with, and refused as a whole read refuses.
        A body no earlier read verified is read now, from its own row only, and
        verified. A rendering row is content addressed and never rewritten, so
        the row read now is the one the catalogue was read with exactly when it
        has the revision ``rows`` recorded for it then; a row with another
        revision, or one that appeared since, refuses this revision. The
        revision must name the work unit it was found stored under.
        """
        alone = split.only(key)
        bodies: dict[str, SavedRenderingBody] = {}
        unverified: list[str] = []
        for digest in _referenced_rendering_digests(alone):
            body = renderings.body(digest)
            if body is None:
                unverified.append(digest)
            else:
                bodies[digest] = body
        if unverified:
            if not referenced.issuperset(unverified):
                # The revision refers to a rendering its stored JSON did not show when the catalogue was read.
                raise _persistence_refusal(
                    "calculation-revision catalogue payload is invalid",
                    "invalid_payload",
                    named=_named_revisions(alone, revision_key=key),
                )
            fetched = self._fetched_rendering_rows(tuple(unverified))
            changed = next((digest for digest, _body, revision in fetched.rows if rows.get(digest) != revision), None)
            if changed is not None:
                raise _persistence_refusal(
                    "saved rendering snapshot row changed since the catalogue was read",
                    "rendering_snapshot_changed",
                    named=_named_revisions(alone, revision_key=key),
                )
            verified = self._verified_fetched_bodies(
                fetched, tuple(unverified), authority=inputs.operation, catalogue_payload=payload
            )
            for digest, body in verified.items():
                renderings.add(digest, body, rows.get(digest))
            bodies.update(verified)
        revision = self._validated_catalogue(
            alone,
            aggregate_context=inputs.aggregate_context,
            authority=inputs.operation,
            rendering_bodies=bodies,
        ).revisions.get(key)
        if revision is None or revision.work_unit_id != split.layout.work_units[key]:
            raise _persistence_refusal(
                "calculation-revision catalogue payload is invalid",
                "invalid_payload",
                named=_named_revisions(alone, revision_key=key),
            )
        return revision

    def stored_catalogue_is_known_override_free(self) -> bool:
        """Report whether the stored row's bytes are already known to hold no relation override.

        Reads only the row's plaintext digest, under the same session freshness and
        bucket checks as every other read, and decrypts nothing. ``False`` means
        unknown, not that an override exists.
        """
        definition = MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE
        digest = self._objects.namespace_payload_hashes(definition.namespace).get(
            secure_object_key_digest(definition.require_default_object_key()),
        )
        return digest is not None and digest in _OVERRIDE_FREE_PAYLOADS

    def stored_relation_override_keys(
        self, catalogue: CalculationRevisionCatalogue
    ) -> Mapping[str, frozenset[str] | None] | None:
        """The relation override keys each revision of ``catalogue`` holds as stored, decoding no revision.

        Known only for the catalogue this repository's last read returned from
        a payload it split into its revisions; ``None`` otherwise. Bytes found
        to hold no override are remembered as such, so a later operation need
        not read them again.
        """
        loaded = self._loaded
        if loaded is None or loaded.validated.catalogue is not catalogue:
            return None
        layout = loaded.validated.layout
        if layout is None:
            return None
        if not layout.relation_override_keys:
            _OVERRIDE_FREE_PAYLOADS.remember_override_free_digest(loaded.payload_digest)
        return layout.relation_override_keys

    def _require_parent_coordinates(
        self,
        revisions: Iterable[CalculationRevision],
        *,
        work_units: WorkUnitCatalogue | None = None,
    ) -> None:
        """Refuse revisions whose stamps differ from their persisted parent WorkUnits."""
        if work_units is None:
            from .modelos_work_units import WorkUnitCatalogueRepository

            work_units = WorkUnitCatalogueRepository(objects=self._objects).load()
        for revision in revisions:
            _require_parent(
                revision.work_unit_id,
                revision.calculation_revision_id,
                revision.registry_snapshot_ref,
                work_units=work_units,
            )

    def _calculation_revision_aggregate_context(
        self,
        *,
        operation: PinnedAuthorityOperation,
        amended: bool,
    ) -> CalculationRevisionAggregateContext:
        """The persisted authorities a read of the stored revisions validates them against.

        Every revision's parent is checked against the work units. Only a
        rectificativa is validated against the filing records, the
        justificantes and the Modelo 303 filing snapshots, and only a revision
        whose stored JSON states an amendment identity can be one; so these are
        read only when ``amended`` says the payload may hold such a revision.
        """
        from .justificante import JustificanteRepository
        from .modelos_filing import ModeloRecordCatalogueRepository
        from .modelos_work_units import WorkUnitCatalogueRepository

        work_units = WorkUnitCatalogueRepository(objects=self._objects).load()
        if not amended:
            return CalculationRevisionAggregateContext(
                work_units=work_units,
                filing_records=ModeloRecordCatalogue(),
                justificantes=(),
                registry_snapshots={},
                expected_taxpayer_tax_id=self._m303_rectificativa_taxpayer_tax_id,
            )
        filing_records = ModeloRecordCatalogueRepository(objects=self._objects).load(operation=operation)
        justificantes = tuple(JustificanteRepository(objects=self._objects).iter_justificantes())
        return CalculationRevisionAggregateContext(
            work_units=work_units,
            filing_records=filing_records,
            justificantes=justificantes,
            registry_snapshots=m303_rectificativa_snapshots(work_units, operation=operation),
            expected_taxpayer_tax_id=self._m303_rectificativa_taxpayer_tax_id,
        )

    def save(
        self,
        catalogue: CalculationRevisionCatalogue,
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Persist the calculation-revision catalogue to encrypted storage.

        Commits the :meth:`to_secure_object_write_unit` of ``catalogue`` in one
        SQL transaction: the catalogue row, stamped with the current schema
        version, write time and ``FINANCIAL`` classification, overwrites any
        existing one, and every rendering it refers to is created or asserted
        present in the same transaction.

        Args:
            catalogue: The :class:`CalculationRevisionCatalogue` to serialise and
                store.
            operation: The pinned operation whose authority validates the write.
        """
        unit = self.to_secure_object_write_unit(catalogue, operation=operation)
        self._objects.apply_batch(unit.writes, assertions=unit.assertions)

    def load_revisioned(
        self,
        *,
        operation: PinnedAuthorityOperation,
    ) -> tuple[CalculationRevisionCatalogue, str]:
        """Return the catalogue and the revision id it was read at.

        The read a guarded co-commit needs. A calculate run composes this
        catalogue with the work-unit catalogue and the creation event in one
        unit of work, so it cannot use a self-committing mutation, and without
        the revision it would write back the whole catalogue and discard a
        revision another run added in between. A dropped calculation revision
        is a dropped tax computation.

        Raises:
            :class:`~CalculationRevisionPersistenceError`: If the stored
                payload fails the catalogue contract, exactly as :meth:`load`
                refuses it, so no raw validation detail reaches the caller.
        """
        _catalogue_phase("revisioned_begin")
        loaded = self._load_revisioned(operation=operation)
        _catalogue_phase("revisioned_end")
        return loaded

    def to_secure_object_write_unit(
        self,
        catalogue: CalculationRevisionCatalogue,
        *,
        expected_revision_id: str | None = None,
        work_unit_update: tuple[WorkUnitCatalogue, str] | None = None,
        operation: PinnedAuthorityOperation,
    ) -> SecureObjectWriteUnit:
        """Return the writes and assertions that persist ``catalogue``, without committing them.

        The unit holds the catalogue row, whose revisions refer to their
        renderings by digest, a create-only write for each referenced
        rendering body not yet stored, and an assertion of the exact stored
        revision of each one that is. A caller co-committing this catalogue
        with other secure objects carries every write and every assertion into
        its one batch, so the catalogue can never commit while a body it
        refers to is missing. A body another writer creates in between turns
        the create-only write into an ordinary revision conflict.

        Pass ``expected_revision_id`` from :meth:`load_revisioned` whenever the
        catalogue was DERIVED from a read; omitting it writes the whole
        singleton row back unconditionally.

        ``work_unit_update`` supplies a parent catalogue to validate and write
        in the same batch, including when a presented revision and its work
        unit first appear together.

        A revision of a catalogue read lazily from the row this write replaces
        that no one has read is carried over as the exact bytes stored for it:
        its own checks ran when it was written, and run again whenever it is
        read. Its key, its identity and its parent work unit are checked here
        from its stored JSON, as for every other revision; the revisions that
        are read, inserted or replaced are validated whole.
        """
        _catalogue_phase("encode_begin")
        loaded = self._loaded
        stored_row = loaded if loaded is not None and loaded.revision_id == expected_revision_id else None
        base = _copy_base(stored_row, operation)
        carried = _carried_keys(catalogue, stored_row, base)
        touched = {key: catalogue.revisions[key] for key in catalogue.revisions if key not in carried}
        work_writes: tuple[SecureObjectWrite, ...] = ()
        from .modelos_work_units import WorkUnitCatalogueRepository

        if work_unit_update is None:
            work_units = WorkUnitCatalogueRepository(objects=self._objects).load()
        else:
            work_units, work_units_revision_id = work_unit_update
            work_writes = (
                WorkUnitCatalogueRepository(objects=self._objects).to_secure_object_write(
                    work_units, expected_revision_id=work_units_revision_id
                ),
            )
        self._require_parent_coordinates(touched.values(), work_units=work_units)
        if base is not None and carried:
            _require_carried_parents(carried, base[0], work_units=work_units)
        validated = (
            loaded.validated
            if loaded is not None
            and loaded.validated.inputs.operation is operation
            and loaded.validated.inputs.validated_on == today_madrid()
            else None
        )
        # A revision this repository just read passed the same governed check under this operation today.
        for key, revision in touched.items():
            if validated is None or validated.catalogue.already_validated(key) is not revision:
                validate_governed_model(revision, authority=operation)
        catalogue_write = self._catalogue_write(
            catalogue,
            expected_revision_id=expected_revision_id,
            operation=operation,
            base=base,
            touched=touched,
        )
        if not carried or (stored_row is not None and sha256_hex(stored_row.payload) in _OVERRIDE_FREE_PAYLOADS):
            _OVERRIDE_FREE_PAYLOADS.remember(catalogue_write.payload, touched.values())
        renderings: dict[str, CalculationRenderingSnapshot] = {}
        for revision in touched.values():
            rendering = revision.rendering_snapshot
            if rendering is not None:
                renderings.setdefault(rendering.rendering_digest, rendering)
        carried_renderings = (
            frozenset()
            if base is None
            else frozenset(base[0].layout.renderings[key] for key in carried if key in base[0].layout.renderings)
            - renderings.keys()
        )
        definition = MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE
        referenced = (*renderings, *carried_renderings)
        stored = self._objects.peek_many_revision_ids(definition.namespace, referenced) if referenced else {}
        body_writes: list[SecureObjectWrite] = []
        assertions: list[SecureObjectRevisionAssertion] = []
        for digest, rendering in sorted(renderings.items()):
            if digest not in stored:
                body_writes.append(self._rendering_body_write(digest, rendering, authority=operation))
                continue
            stored_revision = stored[digest]
            if stored_revision is None:
                raise _persistence_refusal(
                    "saved rendering snapshot row carries no revision", "rendering_snapshot_unreadable"
                )
            assertions.append(
                SecureObjectRevisionAssertion(
                    namespace=definition.namespace,
                    object_key=digest,
                    expected_revision_id=stored_revision,
                )
            )
        # A carried revision whose body is gone or unreadable refuses when it is read, as it did before this write.
        assertions.extend(
            SecureObjectRevisionAssertion(namespace=definition.namespace, object_key=digest, expected_revision_id=row)
            for digest in sorted(carried_renderings)
            if (row := stored.get(digest)) is not None
        )
        _catalogue_phase("encode_end")
        return SecureObjectWriteUnit(writes=(*work_writes, catalogue_write, *body_writes), assertions=tuple(assertions))

    def _catalogue_write(
        self,
        catalogue: CalculationRevisionCatalogue,
        *,
        expected_revision_id: str | None,
        operation: PinnedAuthorityOperation,
        base: tuple[_SplitCatalogue, _ValidatedCatalogue] | None,
        touched: Mapping[str, CalculationRevision],
    ) -> SecureObjectWrite:
        """The catalogue row's write, its payload assembled one revision at a time.

        The envelope is written as the shared mechanic writes it with no
        revision, and each revision's JSON goes where that envelope holds its
        empty catalogue, exactly as the whole envelope would serialize it. A
        revision of ``base``, the row this write replaces, whose stored JSON
        is known to be its serialization under this operation is copied from
        that row instead of being serialized again, and so is every revision
        not in ``touched``, which is carried over as stored. A catalogue key the
        envelope would escape is serialized whole.
        """
        serialization_context = authority_context(operation)
        empty = self._storage.to_secure_object_write(
            CalculationRevisionCatalogue(),
            expected_revision_id=expected_revision_id,
            serialization_context=serialization_context,
        )
        envelope = empty.payload.decode()
        if envelope.count(_EMPTY_CATALOGUE_JSON) != 1 or not all(map(_is_plain_json_key, catalogue.revisions)):
            return self._storage.to_secure_object_write(
                catalogue,
                expected_revision_id=expected_revision_id,
                serialization_context=serialization_context,
            )
        members_start = envelope.index(_EMPTY_CATALOGUE_JSON) + len(_EMPTY_CATALOGUE_JSON) - 2
        revision_context = {**serialization_context, **_CATALOGUE_SERIALIZATION_CONTEXT}
        parts = [envelope[:members_start]]
        offset = members_start
        spans: dict[str, _MemberSpan] = {}
        fingerprints: dict[str, str] = {}
        work_units: dict[str, str] = {}
        renderings: dict[str, str] = {}
        identities: dict[str, str] = {}
        coordinates: dict[str, str] = {}
        amended: set[str] = set()
        relation_override_keys: dict[str, frozenset[str] | None] = {}
        for index, key in enumerate(catalogue.revisions):
            separator = "," if index else ""
            member = f'{separator}"{key}":'
            revision = touched.get(key)
            if revision is None:
                if base is None:
                    raise _persistence_refusal("calculation-revision catalogue payload is invalid", "invalid_payload")
                layout = base[0].layout
                text, fingerprint = base[0].revision_json(key), layout.fingerprints[key]
                work_units[key] = layout.work_units[key]
                for known, held in ((renderings, layout.renderings), (identities, layout.identities)):
                    if key in held:
                        known[key] = held[key]
                if key in layout.coordinates:
                    coordinates[key] = layout.coordinates[key]
                if key in layout.amended:
                    amended.add(key)
                if key in layout.relation_override_keys:
                    relation_override_keys[key] = layout.relation_override_keys[key]
            else:
                text, fingerprint = _revision_json(key, revision, base=base, context=revision_context)
                work_units[key] = revision.work_unit_id
                identities[key] = revision.calculation_revision_id
                coordinates[key] = revision.registry_snapshot_ref.model_dump_json()
                if revision.rendering_snapshot is not None:
                    renderings[key] = revision.rendering_snapshot.rendering_digest
                if revision.amendment_identity is not None:
                    amended.add(key)
                if revision.relation_overrides:
                    relation_override_keys[key] = frozenset(revision.relation_overrides)
            value_start = offset + len(member)
            spans[key] = _MemberSpan(
                member_start=offset + len(separator), value_start=value_start, value_end=value_start + len(text)
            )
            fingerprints[key] = fingerprint
            parts += (member, text)
            offset = value_start + len(text)
        parts.append(envelope[members_start:])
        payload = "".join(parts).encode()
        _SESSION_VALIDATED_CATALOGUES.remember_written(
            self._objects.engine,
            _WrittenCatalogue(
                payload_digest=sha256_hex(payload),
                layout=_RevisionLayout(
                    members_start=members_start,
                    members_end=offset,
                    spans=spans,
                    fingerprints=fingerprints,
                    work_units=work_units,
                    renderings=renderings,
                    identities=identities,
                    coordinates=coordinates,
                    amended=frozenset(amended),
                    relation_override_keys=relation_override_keys,
                ),
                operation=operation,
                serialized_from={key: ref(revision) for key, revision in touched.items()},
            ),
        )
        return empty.model_copy(update={"payload": payload})

    @staticmethod
    def _rendering_body_write(
        digest: str,
        rendering: CalculationRenderingSnapshot,
        *,
        authority: GovernedFactSource,
    ) -> SecureObjectWrite:
        """Prepare the create-only row holding the shareable body of one rendering digest."""
        definition = MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE
        written_at = now()
        payload = encode_governed_envelope_payload(
            rendering.saved_body(),
            classification=definition.sensitivity,
            schema_version=definition.schema_version,
            authority=authority,
            written_at=written_at,
            validate_before_encode=True,
        )
        return SecureObjectWrite(
            namespace=definition.namespace,
            object_key=digest,
            classification=definition.sensitivity,
            schema_version=definition.schema_version,
            written_at=written_at,
            payload=payload,
            expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID,
        )

    def save_with_secure_object_writes(
        self,
        catalogue: CalculationRevisionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        expected_revision_id: str | None = None,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Persist ``catalogue`` plus related secure objects in one unit of work.

        The catalogue's :meth:`to_secure_object_write_unit` and every extra
        write land or fail together in a single SQL transaction, so the
        participation index co-emitted here can never drift from the
        calculation revision it indexes (per the composition-service
        single-writer discipline).

        Args:
            catalogue: The :class:`CalculationRevisionCatalogue` to persist.
            extra_writes: Additional
                :class:`~core.secure_object_write.SecureObjectWrite`
                objects to commit atomically with the catalogue.
            expected_revision_id: The revision :meth:`load_revisioned` reported
                for the catalogue this one was derived from. Atomicity is what
                this method already gave; without the revision it still writes
                the whole singleton row back, so a revision another calculate
                run added between the read and this call is discarded -- and a
                dropped calculation revision is a dropped tax computation. Omit
                only when the catalogue was not derived from a read.
            operation: The pinned operation whose authority validates the write.
        """
        unit = self.to_secure_object_write_unit(
            catalogue,
            expected_revision_id=expected_revision_id,
            operation=operation,
        )
        self._objects.apply_batch((*unit.writes, *extra_writes), assertions=unit.assertions)


__all__ = [
    "CalculationRevisionCatalogueRepository",
]
