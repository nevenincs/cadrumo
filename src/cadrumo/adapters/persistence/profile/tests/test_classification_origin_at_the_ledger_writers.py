"""Every ledger writer records whose decision a classification is, and admits the same write under any label.

The ledger actions run over real secure storage. A write recorded under an
automation's session label is an automation's, because an automation's execution can record no
other label. Each action that sets or changes a classification, its share or a
tax figure records who decided it; an action that changes none of them leaves
the recorded origin as it found it, whatever stamp it leaves. The label and
the recorded origin are facts the writers store: no writer refuses a write for
the label it carries or for who decided the row it replaces.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from decimal import Decimal
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.application.ledger.actions_lifecycle import mark_transaction_reviewed_excluded
from cadrumo.application.ledger.actions_manual import link_manual_transaction_invoice
from cadrumo.application.ledger.actions_split_merge import split_transaction, split_transaction_with_classified_children
from cadrumo.application.ledger.llm_classification import apply_llm_classification, derive_operator_iva_substrate
from cadrumo.application.ledger.llm_classification_ports import LLMClassificationSuggestion
from cadrumo.application.ledger.manual_read import ledger_transaction_payload
from cadrumo.application.ledger.manual_update import detach_manual_transaction_attachments
from cadrumo.application.ledger.models import (
    ManualLedgerTransactionPatch,
    SplitChildCommand,
)
from cadrumo.domain.invoices.models import Invoice
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.iva.schema import IvaCategory
from cadrumo.domain.transactions.classification_origin import ClassificationOrigin
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionLifecycleState

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.transactions.ledger_walk import every_transaction
from .classification_origin_support import (
    AUTOMATION,
    BUCKET_ID,
    PERSON,
    Ledger,
    add_row,
    add_row_classified_by_a_rule,
    attach_attachment,
    classify_row,
    composed_ledger,
    store_attachment,
    synthetic_invoice,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

PROPOSED_BY = "llm:local-text:synthetic"
_ACTORS = pytest.mark.parametrize(
    ("actor", "origin"),
    [(PERSON, ClassificationOrigin.PERSON), (AUTOMATION, ClassificationOrigin.AUTOMATION)],
    ids=["person", "automation"],
)


@pytest.fixture
def ledger(tmp_path: Path) -> Generator[Ledger]:
    with composed_ledger(tmp_path) as composed:
        yield composed


def derive(ledger: Ledger, transaction_id: str, *, actor: str, category: str = "domestic_general") -> None:
    derive_operator_iva_substrate(
        bucket_id=BUCKET_ID,
        transaction_id=transaction_id,
        iva_category=IvaCategory(category),
        actor=actor,
        source_command="aeat app ledger classify --iva-category --saturate",
        ports=ledger.ports,
    )


def _exclude(ledger: Ledger, transaction_id: str, *, actor: str) -> None:
    mark_transaction_reviewed_excluded(
        bucket_id=BUCKET_ID,
        transaction_id=transaction_id,
        actor=actor,
        reason="synthetic exclusion",
        transaction_repository=ledger.ports.transaction_repository,
        bucket_event_repository=ledger.ports.bucket_event_repository,
        work_unit_repository=ledger.ports.work_unit_repository,
        calculation_repository=ledger.ports.calculation_repository,
        operation=ledger.ports.operation,
    )


_PARTS = (
    SplitChildCommand(amount=Decimal("100.00"), description="first part"),
    SplitChildCommand(amount=Decimal("21.00"), description="second part"),
)


def _split(ledger: Ledger, transaction_id: str, *, actor: str) -> None:
    split_transaction(
        bucket_id=BUCKET_ID, transaction_id=transaction_id, children=_PARTS, actor=actor, ports=ledger.ports
    )


def _classified_split(ledger: Ledger, transaction_id: str, *, actor: str) -> None:
    split_transaction_with_classified_children(
        bucket_id=BUCKET_ID,
        transaction_id=transaction_id,
        children=_PARTS,
        child_classifications=tuple(
            ManualLedgerTransactionPatch(business_classification=BusinessClassification.BUSINESS) for _ in _PARTS
        ),
        classified_by=PROPOSED_BY,
        actor=actor,
        source_command="aeat app ledger split --llm",
        ports=ledger.ports,
    )


def accept_proposal(ledger: Ledger, transaction_id: str, *, actor: str) -> None:
    apply_llm_classification(
        LLMClassificationSuggestion(
            transaction_id=transaction_id,
            provenance=PROPOSED_BY,
            classification=BusinessClassification.PERSONAL,
            confidence=Decimal("0.9000"),
            reason="synthetic proposal",
        ),
        bucket_id=BUCKET_ID,
        actor=actor,
        source_command="aeat app ledger classify --llm --apply",
        transaction_repository=ledger.ports.transaction_repository,
        bucket_event_repository=ledger.ports.bucket_event_repository,
        operation=ledger.ports.operation,
    )


def _reclassify(ledger: Ledger, transaction_id: str, *, actor: str) -> None:
    classify_row(ledger, transaction_id, actor=actor, to=BusinessClassification.PERSONAL)


@_ACTORS
def test_a_first_classification_records_who_ran_the_write(
    ledger: Ledger, actor: str, origin: ClassificationOrigin
) -> None:
    """Typed at creation, typed later, accepted from a model, or excluded: the party who ran the write decided."""
    at_creation = add_row(
        ledger,
        description="classified at creation",
        actor=actor,
        classification=BusinessClassification.BUSINESS,
        operation=pinned_operation_for_tests(),
    )
    later = add_row(ledger, description="classified later", operation=pinned_operation_for_tests())
    classify_row(ledger, later, actor=actor)
    accepted = add_row(ledger, description="accepted from a model", operation=pinned_operation_for_tests())
    accept_proposal(ledger, accepted, actor=actor)
    excluded = add_row(ledger, description="excluded", operation=pinned_operation_for_tests())
    _exclude(ledger, excluded, actor=actor)
    unprocessed = add_row(ledger, description="left unprocessed", actor=actor, operation=pinned_operation_for_tests())

    for transaction_id in (at_creation, later, accepted, excluded):
        assert ledger.row(transaction_id, operation=pinned_operation_for_tests()).classification_origin is origin, (
            ledger.row(transaction_id, operation=pinned_operation_for_tests()).raw.description
        )
    assert ledger.row(accepted, operation=pinned_operation_for_tests()).classified_by == PROPOSED_BY
    assert ledger.row(unprocessed, operation=pinned_operation_for_tests()).classification_origin is None


@_ACTORS
def test_a_rules_classification_is_nobodys_whoever_ran_the_rules_and_a_derivation_on_it_is_the_runners(
    ledger: Ledger, actor: str, origin: ClassificationOrigin
) -> None:
    by_rule = add_row(ledger, description="classified by a rule", operation=pinned_operation_for_tests())
    classify_row(ledger, by_rule, actor=actor, stamp="rule:synthetic")
    assert (
        ledger.row(by_rule, operation=pinned_operation_for_tests()).classification_origin
        is ClassificationOrigin.AUTOMATIC
    )

    derive(ledger, by_rule, actor=actor)

    derived = ledger.row(by_rule, operation=pinned_operation_for_tests())
    assert derived.classified_by == "derived:iva-category"
    assert (derived.taxable_base, derived.iva_amount) == (Decimal("100.00"), Decimal("21.00"))
    assert derived.classification_origin is origin


@_ACTORS
def test_a_write_that_changes_no_classification_fact_restamps_the_row_and_keeps_whose_decision_it_was(
    ledger: Ledger, actor: str, origin: ClassificationOrigin
) -> None:
    """Attaching rebuilds the row and leaves the hand stamp, on a rule's row as on any other."""
    del origin
    by_rule = add_row_classified_by_a_rule(
        ledger, description="classified by a rule", operation=pinned_operation_for_tests()
    )
    by_hand = add_row(
        ledger,
        description="classified by hand",
        classification=BusinessClassification.BUSINESS,
        operation=pinned_operation_for_tests(),
    )
    by_automation = add_row(
        ledger,
        description="classified by an automation",
        actor=AUTOMATION,
        classification=BusinessClassification.BUSINESS,
        operation=pinned_operation_for_tests(),
    )
    expected = {
        by_rule: ClassificationOrigin.AUTOMATIC,
        by_hand: ClassificationOrigin.PERSON,
        by_automation: ClassificationOrigin.AUTOMATION,
    }

    for index, transaction_id in enumerate(expected):
        attach_attachment(
            ledger,
            transaction_id,
            store_attachment(ledger, str(index).encode("ascii")),
            actor=actor,
            operation=pinned_operation_for_tests(),
        )

    for transaction_id, kept in expected.items():
        rewritten = ledger.row(transaction_id, operation=pinned_operation_for_tests())
        assert rewritten.classified_by == "manual"
        assert rewritten.attachment_ids
        assert rewritten.classification_origin is kept


def test_a_split_child_classified_in_the_split_records_who_ran_it_and_the_parent_keeps_its_own(
    ledger: Ledger,
) -> None:
    parent = add_row_classified_by_a_rule(
        ledger, description="classified by a rule", operation=pinned_operation_for_tests()
    )
    before = set(every_transaction(ledger.transactions, operation=pinned_operation_for_tests()).transactions)

    _classified_split(ledger, parent, actor=AUTOMATION)

    rows = every_transaction(ledger.transactions, operation=pinned_operation_for_tests()).transactions
    children = [row for transaction_id, row in rows.items() if transaction_id not in before]
    assert len(children) == 2
    assert {child.classification_origin for child in children} == {ClassificationOrigin.AUTOMATION}
    assert rows[parent].lifecycle_state is TransactionLifecycleState.SPLIT
    assert rows[parent].classification_origin is ClassificationOrigin.AUTOMATIC


_Write = Callable[..., None]
_WRITES_IN_PLACE: tuple[tuple[str, _Write], ...] = (
    ("derive", derive),
    ("reclassify", _reclassify),
    ("accept-proposal", accept_proposal),
    ("exclude", _exclude),
)
_SPLITS: tuple[tuple[str, _Write], ...] = (("split", _split), ("classified-split", _classified_split))
_DECIDED_BY = pytest.mark.parametrize("decided_by", ["person", "rule", "automation"])


def _row_decided_by(ledger: Ledger, decided_by: str, *, operation: PinnedAuthorityOperation) -> str:
    if decided_by == "rule":
        return add_row_classified_by_a_rule(ledger, description="classified by a rule", operation=operation)
    actor = PERSON if decided_by == "person" else AUTOMATION
    return add_row(
        ledger,
        description=f"classified by the {decided_by}",
        actor=actor,
        classification=BusinessClassification.BUSINESS,
        operation=operation,
    )


@pytest.mark.parametrize("write", [write for _, write in _WRITES_IN_PLACE], ids=[name for name, _ in _WRITES_IN_PLACE])
@_ACTORS
@_DECIDED_BY
def test_a_write_that_replaces_what_a_row_carries_goes_through_under_either_label_and_records_who_ran_it(
    ledger: Ledger, write: _Write, actor: str, origin: ClassificationOrigin, decided_by: str
) -> None:
    """Whoever decided the row before, the write is stored and the row then names the party who ran it."""
    row = _row_decided_by(ledger, decided_by, operation=pinned_operation_for_tests())
    before = ledger.stored(operation=pinned_operation_for_tests())

    write(ledger, row, actor=actor)

    assert ledger.stored(operation=pinned_operation_for_tests()) != before
    assert ledger.row(row, operation=pinned_operation_for_tests()).classification_origin is origin


@pytest.mark.parametrize("write", [write for _, write in _SPLITS], ids=[name for name, _ in _SPLITS])
@_ACTORS
@_DECIDED_BY
def test_a_split_goes_through_under_either_label_and_the_parent_keeps_whose_decision_it_was(
    ledger: Ledger, write: _Write, actor: str, origin: ClassificationOrigin, decided_by: str
) -> None:
    del origin
    row = _row_decided_by(ledger, decided_by, operation=pinned_operation_for_tests())
    decided = ledger.row(row, operation=pinned_operation_for_tests()).classification_origin

    write(ledger, row, actor=actor)

    parent = ledger.row(row, operation=pinned_operation_for_tests())
    assert parent.lifecycle_state is TransactionLifecycleState.SPLIT
    assert parent.classification_origin is decided


@pytest.mark.parametrize("write", [_exclude, _split, _classified_split], ids=["exclude", "split", "classified-split"])
@pytest.mark.parametrize(
    "linked_by", [PERSON, AUTOMATION], ids=["the-persons-attachment", "the-delegated clients-attachment"]
)
@pytest.mark.parametrize("actor", [PERSON, AUTOMATION], ids=["person", "automation"])
def test_setting_aside_a_row_that_carries_a_document_goes_through_whoever_linked_it(
    ledger: Ledger, write: _Write, linked_by: str, actor: str
) -> None:
    row = add_row(ledger, description="unprocessed with a document", operation=pinned_operation_for_tests())
    attach_attachment(
        ledger, row, store_attachment(ledger, b"document"), actor=linked_by, operation=pinned_operation_for_tests()
    )
    before = ledger.stored(operation=pinned_operation_for_tests())

    write(ledger, row, actor=actor)

    assert ledger.stored(operation=pinned_operation_for_tests()) != before
    assert ledger.row(row, operation=pinned_operation_for_tests()).attachment_ids


@pytest.mark.parametrize("actor", [PERSON, AUTOMATION], ids=["person", "automation"])
def test_a_detachment_removes_the_named_attachment_whoever_linked_it(ledger: Ledger, actor: str) -> None:
    row = add_row(ledger, description="unprocessed with two documents", operation=pinned_operation_for_tests())
    the_persons, automation_attachment = store_attachment(ledger, b"person"), store_attachment(ledger, b"automation")
    attach_attachment(ledger, row, the_persons, actor=PERSON, operation=pinned_operation_for_tests())
    attach_attachment(ledger, row, automation_attachment, actor=AUTOMATION, operation=pinned_operation_for_tests())

    detach_manual_transaction_attachments(
        bucket_id=BUCKET_ID,
        transaction_id=row,
        actor=actor,
        attachment_ids=(the_persons,),
        ports=ledger.ports,
        operation=pinned_operation_for_tests(),
    )
    assert ledger.row(row, operation=pinned_operation_for_tests()).attachment_ids == (automation_attachment,)
    detach_manual_transaction_attachments(
        bucket_id=BUCKET_ID,
        transaction_id=row,
        actor=actor,
        attachment_ids=(automation_attachment,),
        ports=ledger.ports,
        operation=pinned_operation_for_tests(),
    )
    assert ledger.row(row, operation=pinned_operation_for_tests()).attachment_ids == ()


@pytest.mark.parametrize("actor", [PERSON, AUTOMATION], ids=["person", "automation"])
@pytest.mark.parametrize(
    "first_linked_by", [PERSON, AUTOMATION], ids=["linked-by-the-person", "linked-by-an-automation"]
)
def test_a_second_link_joins_the_invoice_a_row_already_links_under_either_label(
    ledger: Ledger, actor: str, first_linked_by: str
) -> None:
    """A movement may pay several invoices, whoever made the first link.

    The row keeps naming the first invoice it was linked to, and both invoices
    cite the row, whether the first link was the person's or an automation's.
    """
    first, second = (
        synthetic_invoice("SYNTHETIC-1", operation=ledger.ports.operation),
        synthetic_invoice("SYNTHETIC-2", operation=ledger.ports.operation),
    )
    ledger.invoices.save(build_invoice_catalogue([first, second]), operation=pinned_operation_for_tests())
    row = add_row(ledger, description="unprocessed row to link", operation=pinned_operation_for_tests())

    def link(invoice: Invoice, *, linked_by: str, operation: PinnedAuthorityOperation) -> None:
        link_manual_transaction_invoice(
            bucket_id=BUCKET_ID,
            transaction_id=row,
            invoice_id=invoice.invoice_id,
            actor=linked_by,
            ports=ledger.ports,
            operation=operation,
        )

    link(first, linked_by=first_linked_by, operation=pinned_operation_for_tests())
    assert ledger.row(row, operation=pinned_operation_for_tests()).invoice_id == first.invoice_id

    link(second, linked_by=actor, operation=pinned_operation_for_tests())

    assert ledger.row(row, operation=pinned_operation_for_tests()).invoice_id == first.invoice_id
    stored = ledger.invoices.load(operation=pinned_operation_for_tests()).invoices
    assert stored[first.invoice_id].linked_transaction_ids == (row,)
    assert stored[second.invoice_id].linked_transaction_ids == (row,)


def test_a_derivation_on_a_persons_classification_keeps_the_person_as_its_decider_and_marks_the_figures(
    ledger: Ledger,
) -> None:
    by_hand = add_row(
        ledger,
        description="classified by hand",
        classification=BusinessClassification.BUSINESS,
        operation=pinned_operation_for_tests(),
    )
    before = ledger_transaction_payload(
        ledger.row(by_hand, operation=pinned_operation_for_tests()), authority=pinned_operation_for_tests()
    )
    assert (before.classification_decided_by, before.figures_derived) == ("manual", False)

    derive(ledger, by_hand, actor=PERSON)

    derived = ledger.row(by_hand, operation=pinned_operation_for_tests())
    payload = ledger_transaction_payload(derived, authority=pinned_operation_for_tests())
    assert payload.classified_by == "derived:iva-category"
    assert payload.classification_decided_by == "manual"
    assert payload.figures_derived is True
    assert derived.classification_origin is ClassificationOrigin.PERSON


def test_a_derivation_on_a_rules_classification_becomes_the_runners_decision_and_marks_the_figures(
    ledger: Ledger,
) -> None:
    by_rule = add_row_classified_by_a_rule(
        ledger, description="classified by a rule", operation=pinned_operation_for_tests()
    )
    ruled = ledger_transaction_payload(
        ledger.row(by_rule, operation=pinned_operation_for_tests()), authority=pinned_operation_for_tests()
    )
    assert (ruled.classification_decided_by, ruled.figures_derived) == ("rule:synthetic", False)

    derive(ledger, by_rule, actor=PERSON)

    payload = ledger_transaction_payload(
        ledger.row(by_rule, operation=pinned_operation_for_tests()), authority=pinned_operation_for_tests()
    )
    assert payload.figures_derived is True
    assert payload.classification_decided_by == "manual"


def test_a_derivation_by_an_automation_keeps_the_derivation_stamp_as_the_decider(ledger: Ledger) -> None:
    by_automation = add_row(
        ledger,
        description="classified by an automation",
        actor=AUTOMATION,
        classification=BusinessClassification.BUSINESS,
        operation=pinned_operation_for_tests(),
    )

    derive(ledger, by_automation, actor=AUTOMATION)

    payload = ledger_transaction_payload(
        ledger.row(by_automation, operation=pinned_operation_for_tests()), authority=pinned_operation_for_tests()
    )
    assert payload.figures_derived is True
    assert payload.classification_decided_by == payload.classified_by == "derived:iva-category"


def test_an_unprocessed_row_serves_its_own_stamp_and_no_derived_figures(ledger: Ledger) -> None:
    unprocessed = add_row(ledger, description="not yet processed", operation=pinned_operation_for_tests())

    payload = ledger_transaction_payload(
        ledger.row(unprocessed, operation=pinned_operation_for_tests()), authority=pinned_operation_for_tests()
    )

    assert payload.classification_decided_by == payload.classified_by
    assert payload.figures_derived is False
