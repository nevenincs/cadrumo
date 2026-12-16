"""The draft review terminal: no confidence, one writer, and a decline that shows.

Three properties, each of which was a ruling rather than a detail:

* The subject carries **no numeric confidence**. A model's self-assessed
  certainty is not evidence, and a number beside a field invites an operator to
  treat one reading as more checked than another when nothing checked either.
* **Apply delegates** to the draft store's single writer. A second path to the
  same record would fork two drafts for one document.
* **Reject writes no draft.** A no-op rewrite would make a decline
  indistinguishable from a re-read that came out the same, and the operator's
  "no" is the only thing the decision produced.

The dispatch structure is asserted too, because the reject branch runs before
any type dispatch and catches every reject: a draft decline added *beside* it
rather than *inside* it would never be reached, and every behavioural test here
would still pass against the version that put it in the wrong place.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from cadrumo.application.ledger.action_ports import LedgerActionPorts
from cadrumo.application.ledger.extraction_draft_repository import extraction_draft_repository
from cadrumo.application.ledger.extraction_draft_store import read_extraction_draft
from cadrumo.application.ledger.invoice_draft_records import InvoiceDraft
from cadrumo.application.ledger.llm_review_workflow import (
    InvoiceDraftDeclineResult,
    LlmReviewDecision,
    LlmReviewInvocationOrigin,
    ReviewedInvoiceDraft,
    execute_reviewed_decision,
)
from cadrumo.core.provenance_stamp import LOCAL_TRANSPORT_LABEL
from cadrumo.domain.transactions.errors import TransactionNotFoundError

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_STAMP = "llm:local-text-extract:qwen2.5:3b:rates-2026A-abc"
_BUCKET_ID = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
def profile(tmp_path: Path) -> Iterator[TestRuntimeProfile]:
    """Provide a real encrypted profile runtime owned by this outer test."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as resolved:
        yield resolved


@pytest.fixture
def ports(profile: TestRuntimeProfile) -> Iterator[LedgerActionPorts]:
    """Compose the ledger action ports the review terminal persists through."""
    with ledger_ports_for_test(bucket_id=profile.bucket_id, objects=profile.repository) as composed:
        yield composed


def _subject(reference: str = "ev-draft-1") -> ReviewedInvoiceDraft:
    return ReviewedInvoiceDraft(
        evidence_reference=reference,
        draft=InvoiceDraft(),
        extractor=_STAMP,
        read_transports=(LOCAL_TRANSPORT_LABEL,),
        provenance=_STAMP,
    )


# ── The confidence prohibition ───────────────────────────────────────────────


def test_the_draft_subject_carries_no_confidence_field_at_all() -> None:
    """Confidence-free by construction, not by leaving a field unset.

    An optional confidence would satisfy any test that merely declined to set
    it, while leaving the field available for the next caller to populate. The
    prohibition is load-bearing, so the absence has to be structural.
    """
    assert "confidence" not in ReviewedInvoiceDraft.model_fields

    with pytest.raises(ValueError, match="confidence"):
        ReviewedInvoiceDraft(
            evidence_reference="ev",
            draft=InvoiceDraft(),
            extractor=_STAMP,
            provenance=_STAMP,
            confidence=Decimal("0.9"),
        )


def test_its_siblings_do_require_confidence_so_the_absence_is_a_choice() -> None:
    """POSITIVE CONTROL: the three transaction-bound subjects still carry it.

    Without this, the assertion above passes equally against a codebase where
    no suggestion has ever had a confidence, and the ruling it encodes would be
    invisible.
    """
    from cadrumo.application.ledger.llm_classification_ports import (
        LLMClassificationSuggestion,
        LLMSaturatedSuggestion,
    )

    assert "confidence" in LLMClassificationSuggestion.model_fields
    assert "confidence" in LLMSaturatedSuggestion.model_fields


# ── Apply delegates, reject does not write ───────────────────────────────────


def test_apply_persists_through_the_draft_store(profile: TestRuntimeProfile, ports: LedgerActionPorts) -> None:
    """The applied draft is readable from the store's own reader."""
    execute_reviewed_decision(
        _subject(),
        origin=LlmReviewInvocationOrigin.CLASSIFY_LLM_APPLY,
        decision=LlmReviewDecision.APPLY,
        bucket_id=profile.bucket_id,
        settings=profile.settings,
        ports=ports,
        operation=pinned_operation_for_tests(),
    )

    stored = read_extraction_draft(
        bucket_id=profile.bucket_id,
        evidence_reference="ev-draft-1",
        settings=profile.settings,
    )
    assert stored is not None
    assert stored.extractor == _STAMP
    assert stored.read_transports == (LOCAL_TRANSPORT_LABEL,)


def test_reject_records_the_decline_and_writes_no_draft(profile: TestRuntimeProfile, ports: LedgerActionPorts) -> None:
    """The decline leaves an event and no stored draft.

    The empty store is the load-bearing half. A decline that wrote the draft
    back unchanged would be indistinguishable from a re-read that came out the
    same -- one stored draft, fresh timestamp -- and the operator's decision
    would be the part not recorded.
    """
    outcome = execute_reviewed_decision(
        _subject(),
        origin=LlmReviewInvocationOrigin.CLASSIFY_LLM_REJECT,
        decision=LlmReviewDecision.REJECT,
        bucket_id=profile.bucket_id,
        reason="the supplier is wrong",
        settings=profile.settings,
        ports=ports,
        operation=pinned_operation_for_tests(),
    )

    assert isinstance(outcome, InvoiceDraftDeclineResult)
    assert outcome.bucket_event_id
    assert outcome.operator_reason == "the supplier is wrong"
    assert extraction_draft_repository(profile.bucket_id, profile.settings).load_all() == ()


def test_a_declined_draft_is_distinguishable_from_one_never_reviewed(
    profile: TestRuntimeProfile,
    ports: LedgerActionPorts,
) -> None:
    """The event is the only trace, so it has to exist and name the evidence.

    Both states leave the draft store empty. If the decline emitted nothing,
    "the operator looked and said no" and "nobody has looked" would be the same
    absence, which is the distinction the whole terminal exists to record.
    """
    outcome = execute_reviewed_decision(
        _subject("ev-declined"),
        origin=LlmReviewInvocationOrigin.CLASSIFY_LLM_REJECT,
        decision=LlmReviewDecision.REJECT,
        bucket_id=profile.bucket_id,
        settings=profile.settings,
        ports=ports,
        operation=pinned_operation_for_tests(),
    )

    assert isinstance(outcome, InvoiceDraftDeclineResult)
    assert outcome.evidence_reference == "ev-declined"
    assert outcome.provenance == _STAMP


def test_a_transaction_bound_reject_still_takes_the_original_path(
    profile: TestRuntimeProfile,
    ports: LedgerActionPorts,
) -> None:
    """POSITIVE CONTROL: the split did not capture every reject.

    A draft branch placed too early would swallow the transaction-bound
    rejections that shared this branch before it, and every draft assertion
    above would still pass.
    """
    from cadrumo.application.ledger.llm_classification_ports import LLMClassificationSuggestion
    from cadrumo.domain.transactions.enums import BusinessClassification

    suggestion = LLMClassificationSuggestion(
        transaction_id="a" * 64,
        provenance=_STAMP,
        classification=BusinessClassification.BUSINESS,
        confidence=Decimal("0.5"),
        reason="a reason",
    )

    with pytest.raises(TransactionNotFoundError) as raised:
        execute_reviewed_decision(
            suggestion,
            origin=LlmReviewInvocationOrigin.CLASSIFY_LLM_REJECT,
            decision=LlmReviewDecision.REJECT,
            bucket_id=profile.bucket_id,
            settings=profile.settings,
            ports=ports,
            operation=pinned_operation_for_tests(),
        )

    # The transaction does not exist in this bucket, so the ORIGINAL primitive
    # refuses. That refusal is the evidence: a draft-shaped branch would have
    # returned a decline result instead of reaching a transaction lookup.
    assert not isinstance(raised.value, TypeError), "the transaction path was not reached at all"


# ── The structural hazard ────────────────────────────────────────────────────


def _assert_only_the_reject_branch_dispatches_the_rejection_helper() -> None:
    tree = ast.parse(textwrap.dedent(inspect.getsource(execute_reviewed_decision)))
    function = tree.body[0]
    assert isinstance(function, ast.FunctionDef)

    reject_branches = [node for node in function.body if isinstance(node, ast.If) and "REJECT" in ast.dump(node.test)]
    assert len(reject_branches) == 1, "the reject terminal should be one branch, not several"

    rejection_calls = [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_execute_rejection"
    ]
    assert len(rejection_calls) == 1
    terminal = reject_branches[0].body
    assert len(terminal) == 1 and isinstance(terminal[0], ast.Return)
    assert terminal[0].value is rejection_calls[0], "only the reject branch may dispatch the rejection helper"


def _assert_the_rejection_helper_splits_draft_from_transaction_subjects() -> None:
    module = inspect.getmodule(execute_reviewed_decision)
    assert module is not None
    helpers = [
        node
        for node in ast.parse(inspect.getsource(module)).body
        if isinstance(node, ast.FunctionDef) and node.name == "_execute_rejection"
    ]
    assert len(helpers) == 1
    helper = helpers[0]
    nested = [
        node for node in helper.body if isinstance(node, ast.If) and "ReviewedInvoiceDraft" in ast.dump(node.test)
    ]
    assert len(nested) == 1, "the rejection helper must split draft subjects from transaction subjects"
    draft_returns = [node for node in ast.walk(nested[0]) if isinstance(node, ast.Return)]
    assert len(draft_returns) == 1
    assert isinstance(draft_returns[0].value, ast.Call)
    assert isinstance(draft_returns[0].value.func, ast.Name)
    assert draft_returns[0].value.func.id == "_decline_invoice_draft"
    assert isinstance(helper.body[-1], ast.Return)
    assert isinstance(helper.body[-1].value, ast.Call)
    assert isinstance(helper.body[-1].value.func, ast.Name)
    assert helper.body[-1].value.func.id == "reject_llm_suggestion"


def test_the_draft_split_is_owned_by_the_reject_dispatch() -> None:
    """The reject branch returns through its helper, which splits draft and transaction subjects."""
    _assert_only_the_reject_branch_dispatches_the_rejection_helper()
    _assert_the_rejection_helper_splits_draft_from_transaction_subjects()
