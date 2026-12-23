"""The manifests of an invoice's documents are read by key, never by decrypting every manifest.

Real active profile, real SQLite, real AES-GCM. Decryptions are counted at the
row codec, the one place a stored row is opened, while the real decryption runs.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from .....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID
from .....domain.attachments.enums import AttachmentKind, AttachmentSource
from .....domain.attachments.models import Attachment
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...profile.store_upgrade import ProfileStoreNeedsUpgradeError
from ..attachment import AttachmentStore
from ..sql import secure_object_row_codec
from ..sql.secure_objects import SecureObjectRepository
from .secure_sql import isolated_runtime_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_CAPTURED_AT = datetime(filing_year_envelope().horizon, 5, 25, 13, 45, 0, tzinfo=UTC)
_FIRST = "invoice-documents-first"
_SECOND = "invoice-documents-second"
_UNRELATED = "invoice-documents-unrelated"


def _stored_bytes(store: AttachmentStore, number: int, *, bucket_id: str, invoices: tuple[str, ...]) -> Attachment:
    """Store one document's bytes and return the manifest that would describe them, unwritten."""
    data = f"%PDF-1.4\n%invoice-documents-{number}\n".encode() * 4
    digest = store.put_bytes(data)
    return Attachment(
        attachment_id=digest,
        kind=AttachmentKind.INVOICE_PDF,
        source=AttachmentSource.LOCAL_FILE,
        source_reference=f"/synthetic/documento-{number}.pdf",
        sha256=digest,
        mime_type="application/pdf",
        bytes_size=len(data),
        captured_at=_CAPTURED_AT,
        linked_invoice_ids=invoices,
        bucket_id=bucket_id,
    )


def _store_document(store: AttachmentStore, number: int, *, bucket_id: str, invoices: tuple[str, ...]) -> Attachment:
    attachment = _stored_bytes(store, number, bucket_id=bucket_id, invoices=invoices)
    store.write_manifest(attachment)
    return attachment


def _seed(store: AttachmentStore, *, bucket_id: str) -> None:
    """Two documents of the first invoice, one shared with the second, and five that belong to neither."""
    _store_document(store, 1, bucket_id=bucket_id, invoices=(_FIRST,))
    _store_document(store, 2, bucket_id=bucket_id, invoices=(_SECOND, _FIRST))
    _store_document(store, 3, bucket_id=bucket_id, invoices=(_SECOND,))
    for number in range(4, 8):
        _store_document(store, number, bucket_id=bucket_id, invoices=(_UNRELATED,))
    _store_document(store, 8, bucket_id=bucket_id, invoices=())


def _recording_every(store: AttachmentStore, invoice_ids: set[str]) -> tuple[Attachment, ...]:
    """The manifests the full listing records for ``invoice_ids``: the expectation, read the old way."""
    return tuple(manifest for manifest in store.iter_manifests() if invoice_ids & set(manifest.linked_invoice_ids))


@contextmanager
def _counting_decryptions(monkeypatch: pytest.MonkeyPatch) -> Generator[Callable[[], int]]:
    calls = 0
    decrypt = secure_object_row_codec.decrypt_secure_object_payload

    def counting(wire: bytes, *, associated_data: bytes, key: bytes | None = None) -> bytes:
        nonlocal calls
        calls += 1
        return decrypt(wire, associated_data=associated_data, key=key)

    with monkeypatch.context() as patched:
        patched.setattr(secure_object_row_codec, "decrypt_secure_object_payload", counting)
        yield lambda: calls


def test_an_invoice_page_opens_only_the_manifests_of_its_own_invoices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        store = AttachmentStore(objects=profile.repository, bucket_id=profile.bucket_id)
        _seed(store, bucket_id=profile.bucket_id)
        expected = _recording_every(store, {_FIRST})

        with _counting_decryptions(monkeypatch) as decrypted:
            linked = store.manifests_linked_to((_FIRST,))
            opened_by_key = decrypted()
        with _counting_decryptions(monkeypatch) as decrypted:
            tuple(store.iter_manifests())
            opened_by_listing = decrypted()

        assert linked == expected
        assert len(linked) == 2
        assert opened_by_key == 2
        assert opened_by_listing == 8


def test_a_document_of_several_invoices_asked_about_is_served_once_in_attachment_id_order(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        store = AttachmentStore(objects=profile.repository, bucket_id=profile.bucket_id)
        _seed(store, bucket_id=profile.bucket_id)

        linked = store.manifests_linked_to((_FIRST, _SECOND, "invoice-documents-none"))

        assert linked == _recording_every(store, {_FIRST, _SECOND})
        assert [manifest.attachment_id for manifest in linked] == sorted(manifest.attachment_id for manifest in linked)
        assert len(linked) == 3
        assert store.manifests_linked_to(("invoice-documents-none",)) == ()


def test_a_dropped_invoice_anchor_stops_finding_the_document(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        store = AttachmentStore(objects=profile.repository, bucket_id=profile.bucket_id)
        shared = _store_document(store, 1, bucket_id=profile.bucket_id, invoices=(_FIRST, _SECOND))

        write, recorded = store.prepare_invoice_dissociation(shared.attachment_id, _FIRST)
        profile.repository.apply_batch((write,))

        assert recorded
        assert store.manifests_linked_to((_FIRST,)) == ()
        assert [manifest.attachment_id for manifest in store.manifests_linked_to((_SECOND,))] == [shared.attachment_id]


def test_an_empty_store_answers_without_its_lookups_being_recorded(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        store = AttachmentStore(objects=profile.repository, bucket_id=profile.bucket_id)

        assert store.manifests_linked_to((_FIRST,)) == ()


def _without_lookups(objects: SecureObjectRepository, attachment: Attachment) -> None:
    """Store ``attachment`` as a manifest written before manifests carried their invoice lookups."""
    write = AttachmentStore._manifest_write(attachment, ABSENT_SECURE_OBJECT_REVISION_ID)
    objects.apply_batch((write.model_copy(update={"routes": None}),))


def test_manifests_stored_before_their_lookups_are_refused_until_the_store_is_adopted(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = profile.repository
        store = AttachmentStore(objects=objects, bucket_id=profile.bucket_id)
        documents = [
            _stored_bytes(store, number, bucket_id=profile.bucket_id, invoices=invoices)
            for number, invoices in ((1, (_FIRST,)), (2, (_SECOND, _FIRST)), (3, (_UNRELATED,)))
        ]
        for document in documents:
            _without_lookups(objects, document)

        with pytest.raises(ProfileStoreNeedsUpgradeError):
            store.manifests_linked_to((_FIRST,))

        store.adopt_invoice_document_routes()
        store.adopt_invoice_document_routes()

        assert store.manifests_linked_to((_FIRST,)) == _recording_every(store, {_FIRST})
        assert len(store.manifests_linked_to((_FIRST,))) == 2
        # A manifest written after the adoption carries its own lookups.
        later = _store_document(store, 4, bucket_id=profile.bucket_id, invoices=(_UNRELATED,))
        assert store.manifests_linked_to((_UNRELATED,)) == _recording_every(store, {_UNRELATED})
        assert later in store.manifests_linked_to((_UNRELATED,))


def test_a_first_manifest_written_beside_older_manifests_leaves_the_store_awaiting_adoption(tmp_path: Path) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        objects = profile.repository
        store = AttachmentStore(objects=objects, bucket_id=profile.bucket_id)
        _without_lookups(objects, _stored_bytes(store, 1, bucket_id=profile.bucket_id, invoices=(_FIRST,)))
        _store_document(store, 2, bucket_id=profile.bucket_id, invoices=(_FIRST,))

        with pytest.raises(ProfileStoreNeedsUpgradeError):
            store.manifests_linked_to((_FIRST,))
