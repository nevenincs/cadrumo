"""SQLAlchemy Core table declarations for the primary storage database.

Declares the schema materialised by the storage engine. Intentionally kept
out of the :mod:`adapters.persistence.storage` public API: repositories
bridge between these rows and their typed records. The tables are plain Core
:class:`~sqlalchemy.schema.Table` objects because no repository maps rows onto
objects; every read and write is an explicit statement over a connection.
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

from ..crypto.encrypted_columns import HashedLookup

_HASH_HEX_LENGTH = 64


def _nullable_fixed_length_check(column_name: str, expected_length: int) -> CheckConstraint:
    return CheckConstraint(
        f"{column_name} IS NULL OR length({column_name}) = {expected_length}",
        name=f"ck_secure_objects_{column_name}_len",
    )


metadata = MetaData()
"""Every table the storage engine materialises on first access."""

ledger_transaction_index_table = Table(
    "ledger_transaction_index",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("bucket_id", String(64), nullable=False),
    Column("transaction_id", String(64), nullable=False),
    Column("filing_date", Date(), nullable=False),
    Column("eligible_from", Date(), nullable=False),
    Column("eligible_to", Date(), nullable=False),
    Column("provider_key", HashedLookup(), nullable=False),
    UniqueConstraint(
        "bucket_id",
        "transaction_id",
        name="uq_ledger_transaction_index_identity",
    ),
    Index(
        "ix_ledger_transaction_index_bucket_date",
        "bucket_id",
        "filing_date",
        "transaction_id",
    ),
    Index(
        "ix_ledger_transaction_index_bucket_eligible_span",
        "bucket_id",
        "eligible_from",
        "eligible_to",
    ),
    Index(
        "ix_ledger_transaction_index_bucket_provider",
        "bucket_id",
        "provider_key",
    ),
)
"""One row per ledger transaction a bucket holds: its membership, routing dates and provider-id digest.

The encrypted transaction rows in ``secure_objects`` cannot be searched, so
every ledger write also writes this row in the same SQL transaction (see
:class:`~adapters.persistence.profile.transactions.TransactionCatalogueRepository`).
The table is the bucket's membership: a transaction belongs to the ledger
exactly when it has a row here. Membership, date windows, pages and the
provider-id probe are index reads, so only the rows a caller asks for are
decrypted, whatever the size of the ledger.

A row carries ONLY routing keys: the bucket id, the transaction id, its
filing date (``value_date`` or ``booked_date`` -- the same field every ledger
aggregator already filters on), the inclusive span of every date the row can
file an observation under, and a keyed digest of its provider id. No amount,
counterparty, description, NIF, or other financial content may ever be added
to this table.

Columns:

- ``id``: Surrogate integer primary key.
- ``bucket_id``: Owning profile bucket, so a shared database never mixes two
  buckets' rows.
- ``transaction_id``: The ledger transaction's stable content-derived id.
- ``filing_date``: ``value_date`` or ``booked_date`` (whichever the ledger
  aggregation layer would use) as a plain SQL ``Date``.
- ``eligible_from``: Earliest date this row can file an observation under, per
  :func:`~domain.transactions.dates.transaction_eligible_date_span`.
  Equal to ``filing_date`` unless an IVA criterio-de-caja timing
  override moves the row's devengo or collection dates off it.
- ``eligible_to``: Latest such date, inclusive. A period-scoped partition
  selects on span OVERLAP rather than on ``filing_date``, so a row
  booked in one quarter that carries a prior-quarter cash-accounting
  devengo is never dropped from the candidate set.
- ``provider_key``: HMAC-SHA256 of the bucket-qualified provider id under a
  sub-key of the profile data key. The provider id (which can carry an
  operator's idempotency key or a bank's reference) is never stored in the
  clear, and the digest cannot be reversed or recomputed without the key.
  Equal provider ids give equal digests, which is all the column reveals;
  it lets an add ask "is this provider id stored" as one index probe.
"""

SECURE_OBJECT_ROUTE_LOOKUP_INDEX = "ix_secure_object_route_lookup"
"""The index a lookup's routes are found and paged by.

SQLite ends every index with the row id, which is the route's ``id``, so this
index holds one lookup's routes in id order: a page of the objects one lookup
finds, newest route first, is one search of it with no sort. An object keeps a
route it is written with again, so a page cursor naming a route id stays valid
while others write.
"""

secure_object_route_table = Table(
    "secure_object_route",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("namespace", String(255), nullable=False),
    Column("object_key", HashedLookup(), nullable=False),
    Column("lookup_key", HashedLookup(), nullable=False),
    Column("value", String(128), nullable=False),
    Index(SECURE_OBJECT_ROUTE_LOOKUP_INDEX, "namespace", "lookup_key"),
    Index("ix_secure_object_route_object", "namespace", "object_key"),
)
"""The keyed lookups stored objects are found by.

An encrypted object cannot be searched for what it holds. A writer that needs
an object found by something it holds states that as a route on the write, and
the store keeps it here in the transaction that writes the object:

- ``object_key``: the object's own key digest, as in ``secure_objects``.
- ``lookup_key``: HMAC-SHA256 of the lookup text under the store's lookup key,
  so the table does not reveal what an object is found by.
- ``value``: the identifier handed back to a lookup, stored as given.
"""

invoice_index_table = Table(
    "invoice_index",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("invoice_id", String(64), nullable=False),
    Column("issued_at", Date(), nullable=False),
    UniqueConstraint("invoice_id", name="uq_invoice_index_identity"),
    Index("ix_invoice_index_issued", "issued_at", "invoice_id"),
)
"""Which invoices a profile's store holds, in the order they were added, with their issue dates.

Each invoice is one encrypted row that cannot be searched; this table is the
membership, the id lookup and the date order of those rows, written in the
transaction that adds or removes an invoice and rebuildable from the rows.
"""

ledger_transaction_lineage_table = Table(
    "ledger_transaction_lineage",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("bucket_id", String(64), nullable=False),
    Column("superseded_transaction_id", String(64), nullable=False),
    Column("transaction_id", String(64), nullable=False),
    UniqueConstraint(
        "bucket_id",
        "superseded_transaction_id",
        "transaction_id",
        name="uq_ledger_transaction_lineage_identity",
    ),
    Index("ix_ledger_transaction_lineage_bucket_heir", "bucket_id", "transaction_id"),
)
"""Which stored ledger transaction now carries a superseded transaction id.

An edit that changes an id-affecting fact gives the row a new id and records
the old one in the row's own edit lineage, inside the encrypted row. This
table repeats that fact in the clear so an id written down before the edit
resolves to the row that replaced it by one index probe instead of a read of
every row. It is maintained with ``ledger_transaction_index`` in the same
transaction and can be rebuilt from the rows.

Columns:

- ``id``: Auto-increment primary key.
- ``bucket_id``: Owning profile bucket.
- ``superseded_transaction_id``: An id a stored transaction carried before an
  edit. The one row with the empty string here, and an empty
  ``transaction_id``, records that the bucket's rows written before this
  table existed have been read into it.
- ``transaction_id``: The stored transaction that now carries that content.
"""

ledger_transaction_facet_table = Table(
    "ledger_transaction_facet",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("bucket_id", String(64), nullable=False),
    Column("transaction_id", String(64), nullable=False),
    Column("facet_key", HashedLookup(), nullable=False),
    Column("filing_date", Date(), nullable=False),
    UniqueConstraint(
        "bucket_id",
        "transaction_id",
        "facet_key",
        name="uq_ledger_transaction_facet_identity",
    ),
    Index(
        "ix_ledger_transaction_facet_bucket_key_date",
        "bucket_id",
        "facet_key",
        "filing_date",
        "transaction_id",
    ),
)
"""Which stored ledger transactions carry a fact a listing keeps rows by, in filing-date order.

A listing of one review status, classification, direction, own account or
group cannot search the encrypted rows. Each transaction has one row here per
such fact, holding a keyed digest of the fact's name and value, so the
listing is one range read of this table and decrypts only its page. The
digest is keyed: the table says neither which fact a row records nor its
value. It is maintained with ``ledger_transaction_index`` in the same
transaction and can be rebuilt from the rows.

Columns:

- ``id``: Auto-increment primary key.
- ``bucket_id``: Owning profile bucket.
- ``transaction_id``: The stored transaction. The one row with the empty
  string here records that the bucket's rows written before this table
  existed have been read into it.
- ``facet_key``: Keyed digest of the bucket, the fact's name and its value.
- ``filing_date``: The transaction's ledger filing date, as the index holds it.
"""

ledger_transaction_tally_table = Table(
    "ledger_transaction_tally",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("bucket_id", String(64), nullable=False),
    Column("transaction_id", String(64), nullable=False),
    Column("filing_date", Date(), nullable=False),
    Column("lifecycle_state", String(32), nullable=False),
    Column("review_status", String(32), nullable=False),
    Column("business_classification", String(32), nullable=False),
    Column("direction", String(32), nullable=False),
    UniqueConstraint(
        "bucket_id",
        "transaction_id",
        name="uq_ledger_transaction_tally_identity",
    ),
    Index(
        "ix_ledger_transaction_tally_bucket_date",
        "bucket_id",
        "filing_date",
    ),
)
"""The plain states a ledger count groups stored transactions by, one row per transaction.

Counting rows by lifecycle or review state must not decrypt them, so each
stored transaction has one row here naming its states as their canonical enum
tokens. It holds nothing else: no amount, text, counterparty, account or
identifier beyond the transaction id the index already holds. It is
maintained with ``ledger_transaction_index`` in the same transaction and can
be rebuilt from the rows.

Columns:

- ``id``: Auto-increment primary key.
- ``bucket_id``: Owning profile bucket.
- ``transaction_id``: The stored transaction. The one row with the empty
  string here records that the bucket's rows written before this table
  existed have been read into it.
- ``filing_date``: The transaction's ledger filing date, as the index holds it.
- ``lifecycle_state``: The transaction's lifecycle state token.
- ``review_status``: The transaction's review status token.
- ``business_classification``: The transaction's classification token.
- ``direction``: The transaction's direction token.
"""

ledger_transaction_dated_fact_table = Table(
    "ledger_transaction_dated_fact",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("bucket_id", String(64), nullable=False),
    Column("transaction_id", String(64), nullable=False),
    Column("date_kind", String(16), nullable=False),
    Column("on_date", Date(), nullable=False),
    UniqueConstraint(
        "bucket_id",
        "transaction_id",
        "date_kind",
        name="uq_ledger_transaction_dated_fact_identity",
    ),
    Index(
        "ix_ledger_transaction_dated_fact_bucket_kind_date",
        "bucket_id",
        "date_kind",
        "on_date",
        "transaction_id",
    ),
)
"""The dates of a stored ledger transaction, other than its filing date, that a period read selects rows by.

A reader of one period must not decrypt every row to find the few another
date places in it. ``ledger_transaction_index`` answers for the filing date
and the IVA eligible span; each further date a reader selects by has one row
here, naming which date it is by a closed token. It holds nothing else: a
date, its kind and the transaction id the index already holds. It is
maintained with ``ledger_transaction_index`` in the same transaction and can
be rebuilt from the rows.

Columns:

- ``id``: Auto-increment primary key.
- ``bucket_id``: Owning profile bucket.
- ``transaction_id``: The stored transaction. The one row with the empty
  string here records that the bucket's rows written before this table
  existed have been read into it.
- ``date_kind``: Which of the transaction's dates the row holds.
- ``on_date``: That date.
"""

ledger_readiness_period_table = Table(
    "ledger_readiness_period",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("bucket_id", String(64), nullable=False),
    Column("period", String(16), nullable=False),
    Column("inputs", String(64), nullable=False),
    Column("ledger_generation", Integer, nullable=False),
    Column("checked_count", Integer, nullable=False),
    UniqueConstraint("bucket_id", "period", name="uq_ledger_readiness_period_identity"),
)
"""What one period's stored readiness check was computed from, one row per checked period.

A period's readiness outcome is kept so a summary can count it without
running the check. This row says what it was computed from: ``inputs`` is a
digest naming the authority generation, the invoice and usage-ratio store
revisions, the profile record and the served language; ``ledger_generation``
is the transaction store's change counter at the time. It holds no amount,
text or identifier beyond the period token.

Columns:

- ``id``: Auto-increment primary key.
- ``bucket_id``: Owning profile bucket.
- ``period``: The checked period's token, such as ``2030-1T``.
- ``inputs``: Digest of the non-ledger inputs the check read.
- ``ledger_generation``: The transaction store's change counter the check read at.
- ``checked_count``: How many movements the check inspected.
"""

ledger_readiness_issue_table = Table(
    "ledger_readiness_issue",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("bucket_id", String(64), nullable=False),
    Column("period", String(16), nullable=False),
    Column("ordinal", Integer, nullable=False),
    Column("anchor", String(64), nullable=False),
    Column("reason", String(64), nullable=False),
    Column("invoice_id", String(64), nullable=True),
    UniqueConstraint("bucket_id", "period", "ordinal", name="uq_ledger_readiness_issue_identity"),
    Index("ix_ledger_readiness_issue_bucket_period", "bucket_id", "period"),
)
"""The issues one period's stored readiness check found, as their codes, one row per issue.

Columns:

- ``id``: Auto-increment primary key.
- ``bucket_id``: Owning profile bucket.
- ``period``: The checked period's token.
- ``ordinal``: The issue's place in the check's report.
- ``anchor``: The transaction id the issue is attached to, or the period anchor.
- ``reason``: The issue's reason token.
- ``invoice_id``: The invoice an invoice-side issue is about, if any.
"""

ledger_change_table = Table(
    "ledger_change",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("bucket_id", String(64), nullable=False),
    Column("ledger_generation", Integer, nullable=False),
    Column("increments", Integer, nullable=False),
    Column("months", Text, nullable=True),
    Index("ix_ledger_change_generation", "ledger_generation"),
)
"""Which filing months each write of the transaction store touched, written in the write's own transaction.

A stored readiness outcome stays current through a write that touched none of
its period's months and no invoice-linked movement. Each write records here
the store's change counter after it, how many steps of the counter it took,
and the months it touched, or no months when it may reach any period. A
counter step this table does not account for makes every stored outcome
stale.

Columns:

- ``id``: Auto-increment primary key.
- ``bucket_id``: Owning profile bucket.
- ``ledger_generation``: The transaction store's change counter after the write.
- ``increments``: How many counter steps the write took.
- ``months``: The touched filing months (``yyyy-mm``, comma-separated), or ``NULL`` for every period.
"""

ledger_transaction_day_count_table = Table(
    "ledger_transaction_day_count",
    metadata,
    Column("bucket_id", String(64), primary_key=True),
    Column("filing_date", Date(), primary_key=True),
    Column("row_count", Integer, nullable=False),
)
"""How many ledger transactions a bucket holds on each filing date.

Maintained with ``ledger_transaction_index`` in the same transaction. A
listing reads the total of a date window, and the day a page offset falls
on, from at most one row per calendar day instead of counting or skipping
index rows, so a total and a deep page cost the same at any ledger size.

Columns:

- ``bucket_id``: Owning profile bucket.
- ``filing_date``: The filing date counted.
- ``row_count``: Transactions of the bucket with that filing date.
"""

secure_namespace_generation_table = Table(
    "secure_namespace_generation",
    metadata,
    Column("namespace", String(128), primary_key=True),
    Column("generation", Integer, nullable=False),
)
"""One write counter per secure-object namespace.

The storage write funnel advances a namespace's counter in every transaction
that inserts, updates or deletes one of its rows. A reader that needs to know
whether anything in a row-per-entry namespace changed compares one integer
instead of digesting every row's revision, and a writer asserts it inside its
own transaction. The counter carries no content.

Columns:

- ``namespace``: The secure-object namespace.
- ``generation``: Number of committed transactions that changed the namespace.
"""

operation_run_index_table = Table(
    "operation_run_index",
    metadata,
    Column("bucket_id", String(64), primary_key=True),
    Column("operation_id", String(64), primary_key=True),
    Column("standing", String(16), nullable=False),
    Column("started_at_us", BigInteger, nullable=False),
    Column("definition_id", String(128), nullable=False),
    Column("outcome", String(32), nullable=True),
    Index(
        "ix_operation_run_index_bucket_started",
        "bucket_id",
        "standing",
        "started_at_us",
        "operation_id",
    ),
)
"""One row per operation run the shared journal holds for a bucket, so its history is paged without a journal scan.

The journal is one file per run and belongs to the whole installation. A row
here names a run this bucket's custody admitted, when it started, the
operation it ran and how it settled: the same public facts the journal file
states in the clear. A row routes a history read to the journal record; the
record and the bucket's encrypted admission record still prove the run.

Columns:

- ``bucket_id``: Owning profile bucket.
- ``operation_id``: The run's journal identity.
- ``standing``: ``own`` for a run of this bucket, or ``unverifiable`` or ``unreadable`` for a record a
  journal scan could not account for.
- ``started_at_us``: When the run started, in microseconds since the Unix epoch; zero when unreadable.
- ``definition_id``: The operation the run executed; empty when unreadable.
- ``outcome``: The terminal condition the run settled with, or ``NULL`` while it has not settled.
"""

operation_run_index_state_table = Table(
    "operation_run_index_state",
    metadata,
    Column("bucket_id", String(64), primary_key=True),
    Column("journal_indexed", Integer, nullable=False),
)
"""Whether a bucket's run index accounts for every journal record that predates it.

A bucket whose row is absent has runs the index never saw; its first history
read indexes the journal once and writes the row.
"""

secure_namespace_row_count_table = Table(
    "secure_namespace_row_count",
    metadata,
    Column("namespace", String(128), primary_key=True),
    Column("row_count", Integer, nullable=False),
)
"""How many rows each secure-object namespace stores.

Triggers on ``secure_objects`` keep it, in the transaction of every insert,
delete and change of namespace, whatever path writes the row, so a total is
one keyed read. The triggers and the counts they start from are installed
together when a profile's store is adopted; until then a namespace has no
maintained count. The counter carries no content.
"""

secure_route_row_count_table = Table(
    "secure_route_row_count",
    metadata,
    Column("namespace", String(255), primary_key=True),
    Column("lookup_key", HashedLookup(), primary_key=True),
    Column("row_count", Integer, nullable=False),
)
"""How many objects of a namespace each keyed lookup finds.

Triggers on ``secure_object_route`` keep it in the transaction of every route
insert and delete, so the number of objects a lookup finds is one keyed read.
``lookup_key`` is the same keyed digest the route holds. The triggers and the
counts they start from are installed together when a profile's store is
adopted; until then no lookup has a maintained count.
"""

SECURE_OBJECTS_NAMESPACE_ROW_INDEX = "ix_secure_objects_namespace_id"
"""The index a namespace's rows are paged by, in row order.

A row keeps its id when it is rewritten, so the order is the order the rows
were first stored in, and a page cursor naming a row id stays valid while
others write.
"""

secure_objects_table = Table(
    "secure_objects",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("namespace", String(128), nullable=False),
    Column("object_key", HashedLookup(), nullable=False),
    Column("classification", String(32), nullable=False),
    Column("schema_version", Integer, nullable=False),
    Column("written_at", DateTime(timezone=True), nullable=False),
    Column("revision_id", String(64), nullable=True),
    Column("previous_revision_id", String(64), nullable=True),
    Column("revision_ancestor_ids", Text, nullable=True),
    Column("previous_payload_hash", String(64), nullable=True),
    Column("payload_hash", String(64), nullable=True),
    Column("ciphertext_hash", String(64), nullable=True),
    Column("revision_written_at", DateTime(timezone=True), nullable=True),
    Column("write_provenance", String(255), nullable=True),
    Column("source_event_id", String(128), nullable=True),
    Column("conflict_policy", String(32), nullable=True),
    Column("payload", LargeBinary, nullable=False),
    UniqueConstraint(
        "namespace",
        "object_key",
        name="uq_secure_objects_identity",
    ),
    Index(SECURE_OBJECTS_NAMESPACE_ROW_INDEX, "namespace", "id"),
    CheckConstraint(
        "schema_version >= 1",
        name="ck_secure_objects_schema_version_positive",
    ),
    _nullable_fixed_length_check("revision_id", _HASH_HEX_LENGTH),
    _nullable_fixed_length_check("previous_revision_id", _HASH_HEX_LENGTH),
    _nullable_fixed_length_check("previous_payload_hash", _HASH_HEX_LENGTH),
    _nullable_fixed_length_check("payload_hash", _HASH_HEX_LENGTH),
    _nullable_fixed_length_check("ciphertext_hash", _HASH_HEX_LENGTH),
)
"""Encrypted byte-object rows for sensitive application payloads.

Domain repositories use this table for financial catalogues and workflow
state that must not land as standalone JSON files. The ``payload`` column is
a SQL BLOB holding the AEAD wire bytes; the repository encrypts and decrypts
it explicitly (rather than through a column ``TypeDecorator``) so the row
identity (``namespace`` + ``object_key`` digest + ``schema_version``) can be
bound into the AEAD associated data, making a ciphertext refuse to decrypt
under any other row. The remaining columns are routing, revision-lineage,
and integrity metadata.
"""
